"""Public schedule directory and circular pages of grouped screens."""
from datetime import datetime
from itertools import groupby
import math
import os
from pathlib import Path
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from helper.json_utils import load_json_file
from helper.schedule import parse_datetime
from helper.qr_cache import cached_qr

DEFAULT_INFO_PAGE_SECONDS = 11


def system_timezone():
    configured = os.environ.get("TZ")
    source = configured.lstrip(":") if configured is not None else str(Path("/etc/localtime").resolve())
    _, _, zone = source.partition("/zoneinfo/")
    if configured is not None and not source.startswith("/"):
        zone = source
    if zone:
        try:
            return ZoneInfo(zone)
        except (ValueError, ZoneInfoNotFoundError):
            pass
    # Fall back to the system clock's timezone rules when there is no named zone.
    time.tzset()
    return None


def format_time(value):
    hour = value.hour % 12 or 12
    suffix = "AM" if value.hour < 12 else "PM"
    return f"{hour}:{value.minute:02d} {suffix}"


def screen_number(row):
    if "screen_number" in row:
        return row["screen_number"]
    return next((row[k] for k in ("hardware_ID", "screen_id", "device_id", "screen", "display_id")
                 if row.get(k) is not None), None)


def public_text(value, fallback="Not supplied"):
    if isinstance(value, (str, int, float)) and str(value).strip():
        return " ".join(str(value).split())[:240]
    return fallback


def directory_records(data, api_timezone=None):
    """Public directory fields, including the explicitly supplied poster QR image."""
    if (not isinstance(data, dict) or data.get("status") is False
            or not any(isinstance(data.get(k), list) for k in ("screens", "booking_slot", "data"))):
        raise ValueError("No valid schedule in saved API data")
    records, seen = [], set()
    def append(record, parent_screen=None):
        if not isinstance(record, dict):
            return
        screen = screen_number(record)
        screen = parent_screen if screen is None else screen
        if screen is None or str(screen).strip() == "":
            return
        start = parse_datetime(record.get("start_date_time") or record.get("start_time"), api_timezone)
        end = parse_datetime(record.get("end_date_time") or record.get("end_time"), api_timezone)
        if not start or not end or end <= start:
            return
        paper = public_text(record.get("paper_id"), "Unavailable")
        author = public_text(record.get("corresponding_author"), "")
        title = public_text(record.get("paper_title"))
        qr_url = record.get("qr_code") if isinstance(record.get("qr_code"), str) else ""
        identity = (str(screen), paper, start.timestamp(), end.timestamp(), author, title, qr_url)
        if identity in seen:
            return
        seen.add(identity)
        records.append(dict(identity=identity, screen=str(screen), paper=paper, author=author,
                            title=title, start=start.timestamp(), end=end.timestamp(), qr_url=qr_url))

    for key in ("screens", "booking_slot"):
        groups = data.get(key)
        for group in groups if isinstance(groups, list) else []:
            if not isinstance(group, dict):
                continue
            for child_key in ("records", "papers"):
                children = group.get(child_key)
                if isinstance(children, list):
                    for record in children:
                        append(record, screen_number(group))
    flat = data.get("data")
    for record in flat if isinstance(flat, list) else []:
        append(record)
    return records


def board_geometry(size, with_qr=False):
    """Logical pixel layout for the approved landscape and portrait frames."""
    # Match the info-only 10px inset in player.lua, including the footer.
    width, height = (value - 20 for value in size)
    portrait = height > width
    unit = min(width, height * 16 / 9) / 100
    footer = round(48 * max(.75, min(size) / 1080))
    banner = round(unit * (15 if portrait else 8.75))
    top = banner + round(unit * (2 if portrait else 1))
    if with_qr:
        banner = round(banner * .9)
        top = banner
    headings = round(unit * (8 if portrait else 3.2))
    meta = round(unit * (5.8 if portrait else 3.3))
    available = max(1, height - footer - top - headings - meta)
    row_min = unit * (11.5 if portrait else 4.7)
    capacity = max(1, int(available / row_min))
    row_height = available // capacity
    geometry = dict(unit=unit, banner=banner, top=top, headings=headings, meta=meta,
                    capacity=capacity, row_height=row_height, content_height=available)
    if with_qr:
        padding = unit * (1 if portrait else .8)
        qr_max_side = min(width * (.17 if portrait else .14) - 2*padding,
                          unit * (14 if portrait else 6))
        # Size each row from its wrapped title and QR, rather than a page count.
        geometry.update(title_width=width * (.45 if portrait else .50) - 2*padding,
                        title_font=unit * (2.4 if portrait else 1.2) * .8075,
                        author_font=unit * (1.95 if portrait else 1), qr_max_side=max(1, qr_max_side),
                        time_height=unit * (4.5 + ((1.9 + 1.65) if portrait else (1.15 + 1)) / 2),
                        badge_height=unit * (6 if portrait else 3.5))
    return geometry


def title_lines(value, width, font):
    """Wrap with the same conservative character width used by the Lua renderer."""
    limit = max(1, math.floor(width / (font * .66)))
    lines, line = [], ""
    for word in value.split():
        if line and len(line) + 1 + len(word) > limit:
            lines.append(line)
            line = ""
        while len(word) > limit:
            lines.append(word[:limit])
            word = word[limit:]
        if word:
            line = f"{line} {word}" if line else word
    if line:
        lines.append(line)
    return lines


def content_row(entry, geometry):
    u = geometry["unit"]
    font = geometry["title_font"]
    lines = title_lines(entry["title"], geometry["title_width"], font)
    author_height = geometry["author_font"] * 1.5 if entry["author"] else 0
    modules = (entry.get("qr") or {}).get("size", 29) + 8
    qr_side = max(1, int(geometry["qr_max_side"] / modules)) * modules
    content_height = max(len(lines)*font*1.3 + author_height, qr_side,
                         geometry["time_height"], geometry["badge_height"])
    return dict(title_lines=lines, title_font=font, qr_side=qr_side,
                height=min(geometry["content_height"], math.ceil(content_height + 2*u)))


def page_entries(entries, offset, geometry, with_qr):
    """Pack complete rows in order; spread spare height across visible rows."""
    visible = []
    used = 0
    for step in range(len(entries)):
        entry = dict(entries[(offset + step) % len(entries)])
        if with_qr:
            entry.update(content_row(entry, geometry))
            if visible and used + entry["height"] > geometry["content_height"]:
                break
            used += entry["height"]
        else:
            if len(visible) == geometry["capacity"]:
                break
            entry["height"] = geometry["row_height"]
        visible.append(entry)
    if with_qr and visible:
        extra, remainder = divmod(geometry["content_height"] - used, len(visible))
        for index, entry in enumerate(visible):
            entry["height"] += extra + (index < remainder)
    return visible


class InformationBoard:
    def __init__(self, path):
        self.path = Path(path)
        self.records = []
        self.stamp = None
        self.next_read = 0
        self.notice = "Waiting for schedule"
        self.timezone = system_timezone()
        self.order_source = None
        self.entries = []
        self.offset = 0
        self.next_offset = 0
        self.next_page = 0
        self.layout = None
        self.generation = 0
        self.conference = ""
        self.with_qr = False
        self.qr_generation = 0
        self.has_more = False

    def read(self, mono, api_timezone=None):
        if mono < self.next_read:
            return
        self.next_read = mono + 1
        try:
            self.timezone = system_timezone()
            stat = self.path.stat()
            input_timezone = api_timezone or (self.timezone.key if self.timezone else None)
            stamp = stat.st_mtime_ns, stat.st_size, input_timezone
            if input_timezone is None:
                stamp += (os.environ.get("TZ"), time.tzname, time.timezone, time.altzone)
            if stamp != self.stamp:
                data = load_json_file(self.path)
                records = directory_records(data, input_timezone)
                conference = data.get("conference")
                self.conference = public_text(conference.get("name"), "") if isinstance(conference, dict) else ""
                screens = data.get("screens")
                self.with_qr = any(isinstance(group, dict) and isinstance(group.get("papers"), list)
                                   for group in screens) if isinstance(screens, list) else False
                self.with_qr = self.with_qr or any(row["qr_url"] for row in records)
                self.records, self.stamp = records, stamp
            updated = datetime.fromtimestamp(stat.st_mtime, self.timezone)
            self.notice = f"Saved schedule updated {updated:%d %b %H:%M}"
        except (OSError, ValueError, TypeError, ZoneInfoNotFoundError):
            self.notice = "Schedule unavailable · showing saved entries" if self.records else "Waiting for schedule"
        # Downloads run in the refresh worker, never in the display loop.
        for entry in self.records:
            if entry["qr_url"] and not entry.get("qr"):
                qr = cached_qr(self.path.parent / "eposter_cache" / "qr", entry["qr_url"])
                if qr:
                    entry["qr"] = qr
                    self.qr_generation += 1

    def rebuild_entries(self):
        anchor = self.entries[self.offset]["identity"] if self.entries else None
        if self.order_source is not self.records:
            self.entries = sorted(self.records, key=lambda row: (row["screen"].zfill(12), row["screen"],
                                                                 row["start"], row["end"], row["paper"]))
            self.order_source = self.records

        offset = next((index for index, row in enumerate(self.entries) if row["identity"] == anchor), 0)
        self.offset = offset

    def page(self, now, mono, size, hold=DEFAULT_INFO_PAGE_SECONDS):
        geometry = board_geometry(size, self.with_qr)
        layout = size, hold, self.with_qr, self.qr_generation
        total = len(self.records)
        animate = False
        if self.order_source is not self.records or layout != self.layout:
            self.rebuild_entries()
            self.layout = layout
            self.next_page = mono + hold
            self.generation += 1
        elif self.has_more and mono >= self.next_page:
            self.offset = self.next_offset
            self.next_page = mono + hold
            self.generation += 1
            animate = True

        local_now = datetime.fromtimestamp(now, self.timezone)
        if self.timezone is None:
            local_now = local_now.astimezone()
        today = local_now.date()
        rows = []
        # Fill the page first, then merge screen badges within its visible rows.
        # A screen may continue on the next page with a fresh badge.
        visible = page_entries(self.entries, self.offset, geometry, self.with_qr)
        self.has_more = len(visible) < total
        if not self.has_more and self.offset:
            self.offset = 0
            visible = page_entries(self.entries, 0, geometry, self.with_qr)
        for _, entries in groupby(visible, key=lambda row: row["screen"]):
            group = list(entries)
            for index, entry in enumerate(group):
                row = {key: entry[key] for key in ("screen", "paper", "author", "title")}
                start = datetime.fromtimestamp(entry["start"], self.timezone)
                end = datetime.fromtimestamp(entry["end"], self.timezone)
                start_day, end_day = start.date(), end.date()
                if start_day == end_day:
                    row["session_date"] = f"{start_day:%d %b %Y}"
                elif start_day.year == end_day.year:
                    row["session_date"] = f"{start_day:%d %b}–{end_day:%d %b %Y}"
                else:
                    row["session_date"] = f"{start_day:%d %b %Y}–{end_day:%d %b %Y}"
                row["session"] = f"{format_time(start)}–{format_time(end)}"
                row["date_lines"] = ([f"{start_day:%d %b %Y}"] if start_day == end_day else
                                     [f"{start_day:%d %b %Y}", f"– {end_day:%d %b %Y}"])
                row["start_time"], row["end_time"] = format_time(start), format_time(end)
                row["qr"] = entry.get("qr")
                row["height"] = entry["height"]
                if self.with_qr:
                    row.update({key: entry[key] for key in ("title_lines", "title_font", "qr_side")})
                row["screen_span"] = len(group) if index == 0 else 0
                row["screen_height"] = sum(item["height"] for item in group) if index == 0 else 0
                rows.append(row)

        self.next_offset = (self.offset + len(rows)) % total if total else 0
        label = "0 sessions"
        if rows:
            first = self.offset + 1
            end = first + len(rows) - 1
            label = (f"Showing {first}–{end} of {total}" if end <= total
                     else f"Showing {first}–{total} + 1–{end - total} of {total}")
        return dict(rows=rows, date=f"{today:%d %b %Y}", label=label, notice=self.notice, geometry=geometry,
                    conference=self.conference, with_qr=self.with_qr,
                    timezone_label=(self.timezone.key.rsplit("/", 1)[-1].replace("_", " ")
                                    if self.timezone else local_now.tzname() or "Local"),
                    utc_offset=int(local_now.utcoffset().total_seconds()),
                    generation=self.generation, animate=animate)
