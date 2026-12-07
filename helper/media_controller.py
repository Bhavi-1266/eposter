"""Time, Scroll, Menu and Info modes using one persistent display backend."""
import logging
import math
import signal
import threading
import time
from pathlib import Path

from helper import cache_handler
from helper.display_handler import (Display, get_local_ip, is_video_file, is_animated_gif, logical_point,
                                    logical_size, menu_geometry, menu_scale, footer_height)
from helper.information_board import DEFAULT_INFO_PAGE_SECONDS, InformationBoard
from helper.schedule import active_record, record_deadline
from helper.json_utils import atomic_write_json
from helper.mpv_player import playback_settings

LOG = logging.getLogger(__name__)


def media_url(record):
    return (record or {}).get("eposter_file") or (record or {}).get("file")


def positive_seconds(value, fallback, minimum=1):
    try:
        return max(minimum, int(value))
    except (TypeError, ValueError):
        return fallback


def refresh_key(config):
    display, api = config.get("display", {}), config.get("api", {})
    return (str(display.get("screen_number", "")), api.get("poster_token"), api.get("poster_api_url"), api.get("timezone"))


class RefreshWorker:
    """One worker calls the existing cache routine; no overlapping cache cleanup."""
    def __init__(self, refresh):
        self.refresh = refresh
        self.wake = threading.Event()
        self.lock = threading.Lock()
        self.pending = None
        self.snapshot = None
        self.version = 0
        self.stopping = False
        self.thread = threading.Thread(target=self._run, name="cache-refresh", daemon=True)
        self.thread.start()

    def request(self, key):
        with self.lock:
            self.pending = key
        self.wake.set()

    def read(self):
        with self.lock:
            return self.snapshot, self.version

    def _publish(self, key, records, duration):
        with self.lock:
            self.snapshot = key, records, duration
            self.version += 1

    def _run(self):
        while not self.stopping:
            self.wake.wait(0.2)
            self.wake.clear()
            with self.lock:
                key, self.pending = self.pending, None
            if key is None:
                continue
            try:
                records, duration = self.refresh(key[1], key[0], lambda r, d: self._publish(key, r, d))
                self._publish(key, records, duration)
            except Exception:
                LOG.exception("Background refresh failed; retaining the saved schedule")

    def close(self):
        self.stopping = True
        self.wake.set()
        # Network calls retain their existing timeouts; don't block display exit.
        self.thread.join(timeout=0.2)


class Controller:
    def __init__(self, root, load_config, read_records, refresh, set_mode, display=None):
        self.root = Path(root)
        self.load_config = load_config
        self.read_records = read_records
        self.refresh_fn = refresh
        self.set_mode = set_mode
        self.display = display
        self.config = load_config()
        self.records, self.default_duration = read_records(self.config.get("display", {}).get("screen_number"))
        self.items = []
        self.mode = None
        self.rotation = 0
        self.offset = 0
        self.selected = 0
        self.preview = None
        self.preview_deadline = None
        self.scroll_path = None
        self.scroll_until = 0
        self.scroll_index = 0
        self.ip = "127.0.0.1"
        self.running = True
        self.revision = 0
        self.last_prefetch = None
        self.worker = None
        self.remote = None
        self.remote_key = None
        self.information = InformationBoard(self.root / "api_data.json")
        self.info_state = None
        self.slot_identity = None
        self.applied_hwdec = None
        self.pointer_x = None
        self.pointer_y = None
        self.pointer_visible_until = 0.0
        self.idle = self.root / "ScreenSaver.gif"
        if not self.idle.exists():
            self.idle = self.root / "ScreenSaver.png"

    def rebuild_items(self):
        by_paper = {}
        for record in self.records:
            url = media_url(record)
            key = (url, record.get("paper_id"))
            if url and key not in by_paper:
                path = cache_handler.get_media_path(url)
                if path:
                    by_paper[key] = {"path": path, "url": url, "paper_id": record.get("paper_id")}
        self.items = list(by_paper.values())
        self.selected = min(self.selected, max(0, len(self.items)-1))
        self.offset = min(self.offset, max(0, len(self.items)-1))
        self.revision += 1

    def record_for_url(self, url, now):
        return active_record([r for r in self.records if media_url(r) == url], now)

    def record_for_item(self, item, now):
        return active_record([r for r in self.records
                              if media_url(r) == item["url"]
                              and r.get("paper_id") == item.get("paper_id")], now)

    def apply_config(self, config):
        old_key = refresh_key(self.config)
        self.config = config
        settings = config.get("display", {})
        mode = settings.get("Mode", "Time")
        if mode not in ("Time", "Scroll", "Menu", "Info"):
            mode = "Time"
        try:
            rotation = int(settings.get("rotation_degree", 0)) % 360
        except (TypeError, ValueError):
            rotation = 0
        if rotation not in (0, 90, 180, 270):
            rotation = 0
        if self.mode != mode or old_key != refresh_key(config):
            self.preview = None
            self.preview_deadline = None
            self.scroll_until = 0
            self.scroll_path = None
            self.offset = self.selected = self.scroll_index = 0
            self.pointer_visible_until = 0.0
        self.mode, self.rotation = mode, rotation
        hwdec = playback_settings(settings)["hwdec"]
        if hwdec != self.applied_hwdec and self.display:
            self.display.player.command("set_property", "hwdec", hwdec)
            self.applied_hwdec = hwdec
        if self.display:
            if not settings.get("mute_enabled", True):
                self.display.mute()
            if not settings.get("play_pause_enabled", True):
                self.display.reset_pause()

    def change_mode(self, mode):
        try:
            self.set_mode(mode)
        except (OSError, ValueError):
            LOG.exception("Could not save mode; retaining the current settings")
            return
        config = dict(self.config, display=dict(self.config.get("display", {}), Mode=mode))
        self.apply_config(config)

    def input(self, event, now):
        key = event[0]
        if key == "TOUCHPAD_AIM_START":
            if self.mode != "Info":
                self.move_pointer(0, 0, now, recenter=True)
            return
        if key == "TOUCHPAD_AIM":
            self.remote_input({"type": "motion", "dx": float(event[1]), "dy": float(event[2])}, now)
            return
        if key == "SPACE" and self.mode == "Time":
            # Laptop testing follows the exact presenter OK action and guards.
            self.remote_input({"type": "button", "key": "OK"}, now)
            return
        if key == "MUTE":
            self.remote_input({"type": "button", "key": "MODE"}, now)
            return
        if key == "q":
            self.running = False
            return
        if key in ("m", "M"):
            if self.mode != "Menu":
                self.change_mode("Menu")
            else:
                self.preview = None
                self.preview_deadline = None
            return
        if self.mode != "Menu":
            return
        if self.preview:
            self.preview = None
            self.preview_deadline = None
            return
        if key == "ESC":
            self.change_mode("Time")
            return
        size = logical_size(self.display.size, self.rotation)
        top, row, count = menu_geometry(size)
        if key in ("DOWN", "WHEEL_DOWN", "PGDWN"):
            step = count if key == "PGDWN" else 1
            self.selected = min(max(0, len(self.items)-1), self.selected+step)
        elif key in ("UP", "WHEEL_UP", "PGUP"):
            step = count if key == "PGUP" else 1
            self.selected = max(0, self.selected-step)
        elif key == "DRAG":
            dx, dy = float(event[1]), float(event[2])
            delta = {0: dy, 90: -dx, 180: -dy, 270: dx}[self.rotation]
            self.selected = max(0, min(len(self.items)-1, self.selected-int(delta/row or (1 if delta > 0 else -1))))
        elif key in ("ENTER", "SPACE") and self.items:
            self.preview = self.items[self.selected]
        elif key in ("CLICK", "AIM_CLICK"):
            if key == "AIM_CLICK":
                x, y = float(event[1]), float(event[2])
            else:
                x, y = logical_point(float(event[1]), float(event[2]), self.display.size, self.rotation)
            scale = menu_scale(size)
            if 20*scale <= x <= min(size[0]-20*scale, 270*scale) and 15*scale <= y <= top-15*scale:
                self.change_mode("Time")
                return
            local = y-top-10*scale
            index = self.offset + int(local//row)
            if 20*scale <= x < size[0]-20*scale and local >= 0 and local % row < row-18*scale and index < min(len(self.items), self.offset+count):
                self.selected = index
                self.preview = self.items[index]
        if self.preview:
            self.preview_deadline = record_deadline(self.record_for_item(self.preview, now))
        self.offset = min(self.offset, self.selected)
        if self.selected >= self.offset+count:
            self.offset = self.selected-count+1

    def _remote_settings(self):
        settings = self.config.get("presenter_remote", {})
        enabled = settings.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("presenter_remote.enabled must be true or false")
        port = str(settings.get("port", "/dev/ttyS6")).strip()
        queue_size = int(settings.get("queue_size", 64))
        pointer_speed = float(settings.get("pointer_speed", 1.0))
        if not port or not 1 <= queue_size <= 256:
            raise ValueError("presenter_remote requires a port and queue_size from 1 to 256")
        if not math.isfinite(pointer_speed) or not 0.1 <= pointer_speed <= 10:
            raise ValueError("presenter_remote.pointer_speed must be from 0.1 to 10")
        return enabled, port, queue_size, pointer_speed

    def sync_remote(self):
        """Start or replace the UART owner after a relevant config change."""
        try:
            key = self._remote_settings()
        except (TypeError, ValueError):
            LOG.exception("Invalid presenter remote settings; disabling the remote")
            key = (False, "/dev/ttyS6", 64, 1.0)
        if key == self.remote_key:
            return
        if self.remote:
            self.remote.close()
            self.remote = None
        self.remote_key = key
        if key[0]:
            from helper.remote_input import RemoteInput
            self.remote = RemoteInput(port=key[1], queue_size=key[2])

    def move_pointer(self, dx, dy, now, *, recenter=False):
        width, height = logical_size(self.display.size, self.rotation)
        content_height = max(1, height - footer_height(self.display.size, self.mode == "Time"))
        if recenter or self.pointer_x is None or self.pointer_y is None:
            self.pointer_x, self.pointer_y = width / 2, content_height / 2
        # The receiver reports physical right/down motion. Store logical
        # coordinates so the Lua overlay and menu hit-testing share rotation.
        dx, dy = {0: (dx, dy), 90: (dy, -dx), 180: (-dx, -dy), 270: (-dy, dx)}[self.rotation]
        speed = self.remote_key[3] if self.remote_key else 1.0
        self.pointer_x = max(0, min(width - 1, self.pointer_x + dx * speed))
        self.pointer_y = max(0, min(content_height - 1, self.pointer_y + dy * speed))
        self.pointer_visible_until = now + 1.0

    def remote_input(self, event, now):
        if self.mode == "Info":
            return
        kind = event.get("type")
        if kind == "motion":
            self.move_pointer(event.get("dx", 0), event.get("dy", 0), now)
            return
        if kind != "button":
            return
        key = event.get("key")
        settings = self.config.get("display", {})
        if key == "BACK":
            if self.preview:
                self.preview = None
                self.preview_deadline = None
            if self.mode == "Menu":
                self.change_mode("Time")
            return
        if key == "HOME":
            self.preview = None
            self.preview_deadline = None
            if self.mode != "Time":
                self.change_mode("Time")
            return
        if key in ("LEFT", "RIGHT"):
            if not settings.get("seek_enabled", True):
                return
            path, _, _, _, menu = self.choose(now)
            if not menu and path and path != self.idle and is_video_file(path):
                self.display.seek_video(path, 5 if key == "RIGHT" else -5)
            return
        if key in ("OK", "MODE"):
            if self.mode != "Time":
                # The existing library is screen-wide, not author-scoped. Do
                # not let a presenter remote open or act on another paper.
                return
            if key == "OK" and not settings.get("play_pause_enabled", True):
                return
            if key == "MODE" and not settings.get("mute_enabled", True):
                return
            path, _, _, _, menu = self.choose(now)
            if not menu and path and path != self.idle:
                if key == "OK" and (is_video_file(path) or is_animated_gif(path)):
                    self.display.toggle_pause(path)
                elif key == "MODE" and is_video_file(path):
                    self.display.toggle_mute(path)
            return
        # Directional navigation/zoom needs an author-scoped content model.
        # Until then it is deliberately not mapped to the screen-wide library.

    def pointer_state(self, now):
        if now >= self.pointer_visible_until or self.pointer_x is None:
            return None
        return {"x": round(self.pointer_x, 2), "y": round(self.pointer_y, 2)}

    def choose(self, now):
        """Return path, API deadline, paper ID, status, menu specification."""
        if self.mode == "Info":
            return None, None, None, "", {"key": ("information",), "kind": "information"}
        if self.mode == "Time":
            record = active_record(self.records, now)
            if record:
                path = cache_handler.get_media_path(media_url(record))
                return path or self.idle, record_deadline(record), record.get("paper_id"), "", None
            return self.idle, None, None, "", None
        if self.mode == "Menu":
            if self.preview_deadline is not None and now >= self.preview_deadline:
                self.preview = None
                self.preview_deadline = None
            if self.preview:
                record = self.record_for_item(self.preview, now)
                if self.preview_deadline is not None and record is None:
                    self.preview = None
                    self.preview_deadline = None
                    return self.choose(now)
                self.preview_deadline = record_deadline(record)
                return self.preview["path"], self.preview_deadline, self.preview.get("paper_id"), "", None
            menu = {"key": (self.revision, self.offset, self.selected), "items": self.items,
                    "offset": self.offset, "selected": self.selected}
            return None, None, None, "", menu
        if not self.items:
            return self.idle, None, None, "", None
        identities = {(item["url"], item.get("paper_id")) for item in self.items}
        if (now >= self.scroll_until or not self.scroll_path
                or (self.scroll_path["url"], self.scroll_path.get("paper_id")) not in identities):
            self.scroll_index %= len(self.items)
            self.scroll_path = self.items[self.scroll_index]
            self.scroll_index = (self.scroll_index+1) % len(self.items)
            record = self.record_for_item(self.scroll_path, now)
            duration = positive_seconds((record or {}).get("duration_seconds"), positive_seconds(self.config.get("display", {}).get("Auto_Scroll"), 5))
            self.scroll_until = now+duration
            if record:
                self.scroll_until = min(self.scroll_until, record_deadline(record))
        record = self.record_for_item(self.scroll_path, now)
        return self.scroll_path["path"], record_deadline(record), self.scroll_path.get("paper_id"), "", None

    def tick(self, now):
        record = active_record(self.records, now) if self.mode == "Time" else None
        identity = (record.get("id"), record.get("paper_id"), media_url(record), record["start_dt"]) if record else None
        if identity != self.slot_identity:
            self.display.reset_pause()
            self.slot_identity = identity
        for event in self.display.inputs():
            self.input(event, now)
        if self.remote:
            for event in self.remote.read():
                if event["type"] == "button":
                    LOG.info("Remote button pressed: %s", event["key"])
                self.remote_input(event, now)
        path, deadline, paper, status, menu = self.choose(now)
        self.info_state = None
        if self.mode == "Info":
            mono = time.monotonic()
            self.information.read(mono, self.config.get("api", {}).get("timezone"))
            hold = min(60, positive_seconds(self.config.get("display", {}).get("info_page_seconds"),
                                            DEFAULT_INFO_PAGE_SECONDS, 3))
            self.info_state = self.information.page(now, mono, logical_size(self.display.size, self.rotation), hold)
        time_mode = self.mode == "Time"
        screensaver = time_mode and path == self.idle
        if self.display.error and not screensaver:
            status = "Media unavailable; retrying"
        self.display.show(path, self.rotation, menu, time_mode=time_mode, screensaver=screensaver)
        self.display.overlay(deadline=deadline, paper_id=paper, ip=self.ip, status=status,
                             rotation=self.rotation, menu=self.mode == "Menu",
                             pointer=self.pointer_state(now) if self.mode != "Info" else None,
                             screen_number=self.config.get("display", {}).get("screen_number"),
                             information=self.info_state, time_mode=time_mode, screensaver=screensaver)
        upcoming = None
        if self.mode == "Time":
            future = [r for r in self.records if r["start_dt"].timestamp() > now]
            if future:
                upcoming = cache_handler.get_media_path(media_url(min(future, key=lambda r: r["start_dt"])))
        elif self.mode == "Scroll" and self.items:
            upcoming = self.items[self.scroll_index % len(self.items)]["path"]
        prefetch_key = (str(upcoming), self.rotation, self.display.size, self.revision, time_mode)
        if upcoming and prefetch_key != self.last_prefetch:
            self.display.prefetch(upcoming, self.rotation, time_mode=time_mode)
            self.last_prefetch = prefetch_key

    def run(self):
        self.display = self.display or Display(**playback_settings(self.config.get("display", {})))
        self.worker = RefreshWorker(self.refresh_fn)
        previous_handlers = {}
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous_handlers[signum] = signal.signal(signum, lambda *_: setattr(self, "running", False))
        try:
            self.apply_config(self.config)
            self.sync_remote()
            self.rebuild_items()
            next_config = next_refresh = next_ip = next_health = 0
            version = 0
            while self.running:
                mono, now = time.monotonic(), time.time()
                if not self.display.player.alive:
                    raise RuntimeError("Player exited; the display service will restart it")
                if mono >= next_config:
                    try:
                        config = self.load_config()
                        changed = refresh_key(config) != refresh_key(self.config)
                        self.apply_config(config)
                        self.sync_remote()
                        if changed:
                            self.records = []
                            self.rebuild_items()
                            next_refresh = 0
                    except (OSError, ValueError):
                        LOG.exception("Could not reload configuration; retaining the current settings")
                    next_config = mono+1
                if mono >= next_refresh:
                    self.worker.request(refresh_key(self.config))
                    next_refresh = mono+positive_seconds(self.config.get("display", {}).get("cache_refresh"), 60, 30)
                snapshot, new_version = self.worker.read()
                if snapshot and version != new_version and snapshot[0] == refresh_key(self.config):
                    self.records, self.default_duration = snapshot[1:]
                    self.rebuild_items()
                    version = new_version
                if mono >= next_ip:
                    self.ip = get_local_ip()
                    next_ip = mono+60
                self.tick(now)
                if mono >= next_health:
                    try:
                        atomic_write_json(self.root / ".playback-status.json", {
                            "checked_at": now, "hardware_id": self.config.get("hardware_id"),
                            "screen_number": self.config.get("display", {}).get("screen_number"),
                            "player": "mpv", "pid": self.display.player.proc.pid, "mode": self.mode,
                            "hardware_decoder": self.display.player.properties.get("hwdec-current"),
                            "video_renderer": self.display.player.properties.get("current-vo"),
                            "dropped_frames": self.display.player.properties.get("frame-drop-count"),
                            "decoder_dropped_frames": self.display.player.properties.get("decoder-frame-drop-count"),
                            "display_size": list(self.display.size),
                            "error": self.display.error, "ready": self.display.player.ready > 0,
                        })
                    except OSError:
                        LOG.warning("Could not write playback status")
                    next_health = mono+(30 if self.display.player.ready > 0 else 1)
                time.sleep(0.05)
        finally:
            if self.remote:
                self.remote.close()
            self.worker.close()
            self.display.close()
            for signum, handler in previous_handlers.items():
                signal.signal(signum, handler)
