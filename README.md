# ePoster Display System

ePoster is a Linux digital signage player for Radxa ROCK boards and compatible
Debian-based devices. It fetches a schedule from a poster API, caches media for
one screen, and displays images, GIFs, and videos in a persistent fullscreen
mpv window. Staff manage the station through a local browser portal. An
optional ESP presenter remote provides an on-screen pointer and video controls.

- [Installation and upgrade](#installation-and-upgrade)
- [System architecture](#system-architecture)
- [API and media cache](#api-and-media-cache)
- [Playback modes and timing](#playback-modes-and-timing)
- [Configuration reference](#configuration-reference)
- [Device portal and updates](#device-portal-and-updates)
- [Presenter remote](#presenter-remote)
- [Local development and validation](#local-development-and-validation)
- [Troubleshooting](#troubleshooting)
- [Repository and runtime files](#repository-and-runtime-files)

## Installation and upgrade

Use Debian 12 or a compatible Debian-based board OS with systemd, Python 3.10
or later, NetworkManager, and a working **X11 desktop on `:0`** for the
display account. The installer sets up mpv with Lua/OpenGL support, FFmpeg,
fonts, and the Python packages in [requirements.txt](requirements.txt).
Wayland-only systems need a service and session configuration suited to their
desktop.

1. Put the checkout in a directory owned by the display user and sign in to the
   board's graphical desktop. On a ROCK 5C, the usual checkout is
   `/home/rock/eposter`. [ROCK 5C runbook](docs/ROCK_5C_RUNBOOK.md)
2. On a new device, copy [config.example.json](config.example.json) to
   `config.json` if the file is absent. Set your admin username and password,
   the poster API URL and token if required, and the screen number. Set
   `hardware_id` to the device's inventory identifier.
3. From the checkout, run the full installer.

   ```bash
   sudo python3 installer.py
   ```

   The installer uses the invoking sudo user, then the checkout owner, with
   `rock` as a fallback for a root-owned checkout. To select an account
   explicitly, run `sudo EPOSTER_USER=rock python3 installer.py`. The generated
   service units use the actual checkout path.
4. Open `http://<board-IP>/` on the same network and sign in. Verify the screen
   number, playback mode, and display heartbeat. Time mode shows the
   screensaver outside a scheduled slot. If the installer reports that UART6
   needs activation on a ROCK 5C, reboot after installation.

For upgrades involving playback, dependencies, or hardware setup, run the full
installer after pulling the new code, or use **Device & updates → Update
software** in the portal. The full installer preserves existing settings and
cached media. It stages and smoke-tests a versioned Python environment in
`.venvs/`, switches the `venv` link during a short service interruption, then
checks for a fresh display heartbeat. The first migration creates
`config.json.before-player-update` with restricted permissions. If activation
fails, the installer restores the previous Python environment and configuration
when available. Git source changes and OS package updates stay at their new
versions. Use `sudo python3 installer.py --services-only` to validate the
existing environment, regenerate the units, and restart the services.

## System architecture

```mermaid
flowchart LR
    browser["Staff browser"] --> portal["Admin portal"]
    portal -->|Saves settings| config["config.json"]
    config -->|Read at startup and during playback| controller["Display controller"]
    controller -->|Requests refresh| refresh["Background refresh worker"]
    api["Poster API and media host"] -->|Schedule and media| refresh
    refresh --> feed["api_data.json"]
    refresh --> cache["eposter_cache/"]
    feed --> controller
    cache --> controller
    remote["Optional presenter receiver"] -->|UART| controller
    controller --> display["Display worker"]
    display -->|Private Unix socket and JSON IPC| mpv["mpv and Lua overlays"]
    mpv --> screen["Fullscreen X11 output"]
    controller -->|Writes| health[".playback-status.json"]
    health -->|Read for device status| portal
```

| Service | Entry point | Responsibility |
| --- | --- | --- |
| `eposter-display.service` | [RunThis.py](RunThis.py) | Runs as the desktop user. Starts the controller and mpv, loads saved state, refreshes content, selects playback, and handles presenter input. |
| `eposter-admin.service` | [config_portal.py](config_portal.py) | Runs as root. Flask and Waitress serve settings, device status, and update controls on port 80. |
| `eposter-update.service` | [device_update.py](device_update.py) | Runs on demand. Pulls `origin main` and runs the installer independently of the portal process. |

At startup, `RunThis.py` migrates legacy config keys and reads the saved
schedule for the assigned screen. The controller starts one mpv process and
requests a background refresh. The refresh worker handles network and cache
operations while the controller continues to select slots and read input.
A separate display worker prepares stills and loads media into mpv. The Lua
script draws the footer, countdown, directory, and AIM pointer in the player
window and forwards local input. If mpv exits unexpectedly, the controller
exits and systemd restarts the installed display service.

## API and media cache

### Feed format

The player sends an HTTP GET to `api.poster_api_url`. A configured
`api.poster_token` is sent in the `key` query parameter. The response must be a
JSON object with at least one list named `screens`, `booking_slot`, or
`data`. An explicit JSON `"status": false` indicates failure.

```json
{
  "status": true,
  "data": [
    {
      "PosterId": 6,
      "screen_number": 1,
      "paper_id": "P-006",
      "poster_title": "My Poster",
      "eposter_file": "https://example.com/media/poster.jpg",
      "start_date_time": "2026-09-16T10:00:00+05:30",
      "end_date_time": "2026-09-16T10:05:00+05:30"
    }
  ]
}
```

- `screens` groups rows under each screen object's `records` list.
  `booking_slot` also has a `records` list and can match on the group or row.
  Playback combines matching rows from these two lists and uses the flat
  `data` list if neither produces any valid records.
- The matcher compares the configured `display.screen_number` with the feed's
  `screen_number`, or with `hardware_ID`, `screen_id`, `device_id`,
  `screen`, or `display_id` if the feed row or group lacks `screen_number`.
  The aliases belong to the API contract.
- Each slot needs a parseable start and an end strictly after it. The player
  normalizes timestamps to UTC. Explicit offsets take precedence. Set
  `api.timezone` to an IANA zone such as `Asia/Kolkata` for timestamps without
  an offset. An empty timezone uses the board's system timezone. Malformed rows
  are skipped and duplicate slots are collapsed.
- Use `eposter_file` or the legacy `file` field for a media URL. A valid slot
  can arrive before its media URL is assigned. The slot still appears in the
  directory and can become active in Time mode.

### Refresh and download flow

```mermaid
flowchart TD
    tick["Startup, refresh interval, or feed assignment change"] --> network["Check API reachability and try configured Wi-Fi if needed"]
    network --> fetch["Attempt poster API fetch if network check permits"]
    fetch --> valid{"Successful response with a schedule list?"}
    valid -->|Yes| change["Atomically save changed feed content"]
    valid -->|No| saved["Keep the previous saved feed"]
    change --> select["Read saved feed and select rows for this screen"]
    saved --> select
    select --> publish["Publish schedule to display controller"]
    publish --> urls{"Any media URLs for this screen?"}
    urls -->|No| retain["Keep existing cached files"]
    urls -->|Yes| sync["Deduplicate URLs, remove stale cache entries, and download missing files"]
    sync --> ready["Publish again so new files appear in playback and the library"]
    retain --> ready
```

The worker reuses a connection that can already reach the API. Otherwise it
tries the configured primary and fallback networks in order. With both SSIDs
empty, the station uses its existing network configuration. The refresh interval
defaults to 60 seconds, with a minimum of 30 seconds. Changes to the screen
assignment, API URL, token, or timezone request an immediate refresh. The
controller ignores refresh results for an older assignment or API configuration
after the new settings take effect.

A valid empty feed clears the schedule when it replaces the saved feed. If
fetching fails or the response is invalid, a station with a saved feed can
continue playing its cached media within the original slot times. With no saved
feed, there are no slots to play.

The cache is keyed by a hash of the full media URL. Multiple slots can share one
file while keeping their own schedule. A completed cache entry is reused while
the URL stays the same. Publish replacement media at a new URL to trigger a new
download. The worker streams downloads to `.part` files, enforces
`api.max_media_size_mb`, verifies recognized still images, and atomically
promotes completed files into the cache. It removes obsolete cache entries when
a nonempty URL set is available. [Feed handling](helper/api_handler.py) · [Cache implementation](helper/cache_handler.py)

## Playback modes and timing

| Mode | Selection rule | Countdown |
| --- | --- | --- |
| **Time** | Play the active slot on the assigned screen. Show the screensaver above the same footer between slots and while waiting for the active slot's media. | Uses the active slot's API end time, including while waiting for media. |
| **Scroll** | Cycle through cached items for the assigned screen. Use `display.Auto_Scroll` as the dwell in seconds, or the active row's `duration_seconds` when supplied. An active deadline can shorten the dwell. | Appears when the selected item has an active API slot. |
| **Menu** | Browse and preview the assigned screen's cache using the mouse, touch, or keyboard. **Start Schedule** switches the device to Time mode. | Appears only for an active preview slot. A timed preview returns to the library when its slot ends. |
| **Info** | Display **Today's Screens**, a paginated directory of the full saved feed across all screens. | Shows the device's local time and GMT. |

The Scroll and Menu library contains available files keyed by media URL and
paper ID. In Menu, click or press Enter to preview and click or press Escape to
return. Use arrow keys, the wheel, Page Up/Down, or drag to browse.

```mermaid
flowchart TD
    clock["Read board clock and current screen schedule"] --> active{"Active slot with start at or before now and end after now?"}
    active -->|No| idle["Show screensaver"]
    active -->|Yes| cached{"Is the slot media cached?"}
    cached -->|No| idle
    cached -->|Yes| play["Play media and show slot countdown"]
    idle --> clock
    play --> clock
```

A slot is active over the half-open interval `start <= now < end`. If slots
overlap, the earliest start wins, with the string form of `id` breaking ties
when available. The countdown is `max(0, API end time - current time)`. A
mid-slot restart shows the actual time remaining. Short videos and GIFs loop
within the slot, and long clips yield to the next slot at the deadline.
Pausing a video or GIF leaves the countdown running. An adjacent slot starts unpaused
even when it uses the same file.

Time mode uses a white footer with three inline label and value pairs. Paper ID
is on the left, Time left is centered, and `Screen NO :` is on the right. The
local portal address appears in the upper-right corner, including on the
screensaver. The screensaver uses the same footer, showing the active slot's Paper
ID and countdown while waiting for media, or `--` for both when no slot is active.
The countdown background is white at 2:30 and above, pale orange
at 1:00–2:29, and light red below 1:00. During video playback, the pause symbol
appears at the bottom left. Playback sound is on by default, with no mute control or icon.
Paused GIFs show the same pause symbol.
[Time mode preview](docs/time-mode-preview.html)

Info mode groups sessions by screen and orders sessions by start time. Pages
contain as many papers as fit, splitting a screen's sessions across pages
when needed and repeating its screen number on the next page. The directory shows
the title, author, paper ID, and local time range. The header date and session
times follow the device's system timezone, including daylight saving time.
The local clock shows the timezone's city when available, or its abbreviation.
Every session shows its date, and contact details stay private.
Pages advance every
11 seconds by default. If the saved feed becomes unreadable, the directory
keeps its last valid entries and shows a notice. The directory and portal
timestamps reflect the last saved feed change.

Info also accepts the `display-paper` feed: `conference.name`,
`screens[].screen_id`, and `screens[].papers[]` with `paper_id`, `paper_title`,
`start_time`, `end_time`, and `qr_code`. It shows every screen and session,
including future dates. This layout keeps the navy banner and gold screen
groups, adds a QR column, and wraps titles. Row heights follow the title and QR
content, so the paper count can vary between pages. Remaining vertical space is
distributed across the visible rows to fill the area above the footer. The conference name
appears in the banner. Dates are taken from the feed, never shifted to an event
day automatically. There is no author column when the feed supplies no authors.

To use this branch for the event, select **Info** in the configuration portal
and set the Poster API URL to
`https://myeposter.com/api/v1/fzez5pjren/display-paper`. Leave the token empty
unless the API requires one. Set the device timezone to the event's timezone;
`api.timezone` can separately specify how to interpret the feed's offset-free
timestamps. The response inspected on 9 December 2026 contains sessions dated
9 December 2026; check that the API has the intended event schedule before use.
This directory feed has no poster media URLs and is intended for Info mode.

QR images download in the background to `eposter_cache/qr/` and remain available
offline after their first successful download. The API's black-and-white,
module-grid SVG format is rendered with a four-module white quiet zone and
integer-sized modules. Missing, invalid, or unsupported QR images display
“QR unavailable” and retry on the next cache refresh. Session details remain
visible during downloads and failures. QR images are cached by URL, so a
replacement image should use a new URL (or its cached file must be removed).

### Rendering and transitions

Stills stretch to fit the media area above the footer. Videos and animated GIFs
keep their aspect ratio. Time mode reserves about 5.5% of the shorter
display edge. The other playback layouts use a compact footer, and Info renders
its directory in the same mpv window. Rotation applies to the media, overlays,
and pointer. Set the desktop output to 3840×2160 for native UHD. The player
uses the current output dimensions and keeps HDMI display modes stable across
items.

The display worker keeps up to three prepared still images in temporary
storage. mpv decodes videos and GIFs directly from their cached files. During a
transition, the outgoing frame can cover the media area until the incoming
first frame is ready, leaving live footer overlays visible. If capture is
unavailable, the player falls back to mpv's keep-open behavior. Transition
quality and hardware decoding depend on the board, graphics stack, and codec.
Typical ARM playback uses mpv's `gpu` renderer. Other default playback tries
`gpu-next` and falls back to `gpu`. Check the actual renderer and decoder in
`.playback-status.json`. [Playback validation](docs/PLAYBACK_VALIDATION.md)

## Configuration reference

[config.example.json](config.example.json) is the complete starting template.
The shipped settings below apply to a fresh copy.

| Key | Shipped value | Purpose |
| --- | --- | --- |
| `hardware_id` | `1` | Device identifier reported in status. |
| `username`, `password` | `admin`, `change-me` | Portal login. Set device-specific credentials during installation. |
| `wifi.ssid1`, `wifi.password1` | Empty | Primary Wi-Fi credentials. |
| `wifi.ssid2`, `wifi.password2` | Empty | Fallback Wi-Fi credentials. |
| `wifi.connect_timeout` | `20` | Wi-Fi connection wait in seconds. |
| `api.poster_api_url`, `api.poster_token` | Empty | Feed URL and optional API key. |
| `api.timezone` | Empty | Interpretation of timestamps without an explicit offset. |
| `api.request_timeout`, `api.max_media_size_mb` | `15`, `512` | HTTP timeout in seconds and per-download size limit in MiB. |
| `display.screen_number` | `1` | Screen assignment used for API filtering and displayed in the footer. |
| `display.cache_refresh` | `60` | Background refresh interval in seconds. |
| `display.Mode`, `display.Auto_Scroll` | `Time`, `5` | Playback mode and default Scroll dwell in seconds. |
| `display.rotation_degree` | `0` | Clockwise rotation of `0`, `90`, `180`, or `270`. |
| `display.info_page_seconds` | `11` | Info page hold in seconds, from 3 to 60. |
| `display.video_hwdec` | `auto` | mpv decoder preference. Use `no` to test software decoding. Select `rkmpp` on a compatible Rockchip mpv/FFmpeg stack. |
| `display.video_profile`, `display.video_audio` | `default`, `true` | Player startup settings. The optional `radxa-zero3` profile maps `auto` decoding to `rkmpp`. |
| `display.play_pause_enabled` | `true` | Enable OK/Space pause and resume in Time mode. Disabling it resumes paused media. |
| `display.seek_enabled` | `true` | Enable Left/Right five-second video seeking and its brief -5/+5 feedback. |
| `presenter_remote.enabled`, `presenter_remote.port` | `true`, `/dev/ttyS6` | Integrated remote and station UART. Disable it on stations without a receiver. |
| `presenter_remote.queue_size`, `presenter_remote.pointer_speed` | `64`, `1.0` | Button queue capacity and AIM movement multiplier. |

The controller checks `config.json` about once a second and retains its current
settings if a reload is invalid or unreadable. Video profile and audio are read
when mpv starts. Restart the display after changing either. Wi-Fi credentials
are used on the next connection attempt. Legacy event API keys are preserved;
the poster feed supplies the playback schedule.

Migration moves top-level `ID` to `hardware_id` when the current key is absent.
It fills a missing `display.screen_number` from the first available legacy
key in this order: `display.hardware_ID`, `display.hardware_id`,
`display.device_id`. Existing canonical values, including zero, win. The
migration removes the old keys and preserves unrelated settings.

## Device portal and updates

The portal operates on trusted LAN HTTP. Its **Display**, **Content API**,
**Network**, and **Device & updates** tabs provide configuration, playback
status, device metrics, and updates. It uses local assets and pauses status
polling while the tab is hidden. Playback status comes from the heartbeat,
which also works when the display runs in a terminal.

Saves use field validation, current-password confirmation, and conflict checks
to protect changes from another tab or the controller. Blank secret fields keep
the saved value. Use the corresponding clear checkbox to remove an optional
saved secret. The portal atomically writes `config.json`. [Portal operations](docs/PORTAL.md)

```mermaid
flowchart TD
    staff["Staff starts update and confirms admin password"] --> job["Launch separate systemd update job"]
    job --> check{"On main with no tracked edits?"}
    check -->|Yes| pull["Pull origin main with fast-forward only"]
    check -->|No| failed["Record failure in .update-status.json"]
    pull -->|Success| install["Run full installer and verify playback heartbeat"]
    pull -->|Failure| failed
    install -->|Success| complete["Record completion and reload portal"]
    install -->|Failure| failed
```

Resolve pending portal edits before starting an update. Git access to the remote
must work without prompts for the checkout owner. Updates use
`git pull --ff-only origin main`. The job stores progress on disk so it survives
the portal restart. For an older device without the update button, pull the new
release and run the full installer from the checkout once.

## Presenter remote

```mermaid
flowchart LR
    handheld["ESP handheld buttons and AIM"] -->|ESP-NOW| receiver["Paired ESP receiver"]
    receiver -->|JSON v1 or legacy EV over UART| worker["Reconnecting UART worker"]
    worker -->|ACK accepted inputs| receiver
    worker -->|Ordered button queue and coalesced AIM| controller["Display controller"]
    controller -->|Pause or resume active video| mpv["mpv window"]
    controller -->|Draw AIM pointer| mpv
```

On the ROCK 5C, use physical pins **19 TX → receiver RX**, **21 RX ← receiver
TX**, and **20 GND → receiver GND**. UART6-M1 uses `/dev/ttyS6`, 115200 8N1,
and 3.3 V logic. The installer adds the display user to `dialout` when that
group exists and runs the board-specific setup. To repeat just the UART step,
run `sudo bash tools/setup_uart6.sh` and reboot when it reports that activation
is needed. [UART integration](docs/REMOTE_INTEGRATION.md)

The UART worker reconnects after disconnects. It acknowledges accepted events
and suppresses repeated JSON input IDs. AIM motion is combined so delayed
pointer movements do not accumulate. In Time mode, hold **AIM** to point inside
the playback area. **OK** pauses or resumes the visible scheduled video or GIF.
**Right/Left** seek the visible video forward/backward by 5 seconds, wrapping
within the same clip. Seeking preserves pause and leaves scheduled
deadlines unchanged. It is ignored in non-video views and during media changes.
Each accepted seek briefly shows a fading **-5** badge on the left or **+5** on
the right. The pause symbol can remain visible while seeking a paused video.
In the portal's **Display → Playback controls**, play/pause and seeking have
independent On/Off settings, both On by default. Turning play/pause off resumes
paused media. These settings apply on the next configuration refresh without
restarting playback. Sound is on by default; Mode and U no longer toggle mute.
Back and Home can return from staff-selected playback to Time mode. Library
navigation is a local keyboard, touch, or mouse action. Info mode ignores
presenter input.

With a JSON v1 receiver, run the settings command as the display user while
the display owns the UART. Use the current remote ID as the target and pass a
new ID, channel, or both.

```bash
./venv/bin/python radxa/remote set-config remote-001 --device-id remote-012 --channel 6
```

A matching `config_result` confirms the new values. For the bundled legacy
firmware, use `python3 radxa/configure.py` with the staff receiver tooling.
Stop the display before launching any diagnostic that opens the UART directly
and start it again afterward. Keep one UART owner at a time. [Firmware programming and staff configuration](docs/RADXA_REMOTE.md) · [UART protocol](UART_AND_INTEGRATION.txt)

## Local development and validation

The local test API reads its source on every request and serves sample media.
After installing the dependencies, create a development feed from the checkout.

```bash
mkdir -p local_test/media
cp tools/local_api_data.example.json local_test/api_data.json
cp /path/to/poster.png local_test/media/poster.png
cp /path/to/video.mov local_test/media/video.mov
./venv/bin/python tools/local_api.py
```

Use your own image and video for the two source paths. Point the display at
`http://127.0.0.1:8080/api/posters` with screen number `1` for the example.
Editing `local_test/api_data.json` resets the generated schedule cycle. Edit
`duration_seconds` to control test slot length. For a display on a different
device, run the server with `--host 0.0.0.0` on the test LAN and use the
server's LAN address as the API host.

For foreground playback, use a terminal in the graphical desktop. Stop the
installed display first so the terminal process can own mpv and the UART.

```bash
sudo systemctl stop eposter-display.service
./venv/bin/python -u RunThis.py
```

Press **q** in the player or **Ctrl+C** in the terminal to quit, then run
`sudo systemctl start eposter-display.service` to restore the service. In Time
mode, **Space** pauses or resumes a scheduled video or GIF.
For a touchpad test, prefix the command with `EPOSTER_TOUCHPAD_AIM=1`,
then focus the player and hold **A** while moving the pointer.

```bash
./venv/bin/python -m unittest discover -s tests -v
./venv/bin/python tools/playback_smoke.py --integration
./venv/bin/python tools/playback_smoke.py --visual  # Requires Xvfb
./venv/bin/python radxa/tests/station_pty.py
```

Playback smoke tests use temporary sample media. The pseudo-terminal test
simulates the presenter receiver without the physical ESPs. [Playback test and board acceptance criteria](docs/PLAYBACK_VALIDATION.md) · [Firmware validation record](VALIDATION.md)

## Troubleshooting

Start with the service journals and the board clock. Run the update journal
command when troubleshooting a portal-driven installation.

```bash
systemctl is-active eposter-admin.service eposter-display.service
sudo journalctl -u eposter-display.service -b -n 80 --no-pager
sudo journalctl -u eposter-admin.service -b -n 40 --no-pager
sudo journalctl -u eposter-update.service -n 80 --no-pager
timedatectl status
```

| Symptom | What to check |
| --- | --- |
| Time mode shows the screensaver | Check the board clock, `api.timezone`, and `display.screen_number`. Use Info to check the schedule. If a slot is active, look for a missing media URL or download errors in the display journal. |
| Playback retries or drops frames | Inspect `.playback-status.json` for readiness, display size, decoder, renderer, and dropped frames. Check that the desktop X11 session is available. |
| Wi-Fi or API refresh fails | Check `nmcli device status`, the configured network and API URL, and the display journal. The saved feed timestamp updates when content changes. |
| Portal save fails | Check the field errors or conflict message. After a timed-out save, check the saved values before retrying. |
| Remote input is missing | Check `/dev/ttyS6`, crossed TX/RX, common ground, the display user's `dialout` membership, and the display journal for `Remote button pressed: OK`. |
| Update fails | Check the update journal for Git access, tracked changes, or installer errors. Once the issue is fixed, retry the update. If the pull already succeeded, you can rerun the full installer from the device checkout. |

The board runbook includes commands to inspect active slots, capture UART
output, and test the remote. [ROCK 5C runbook](docs/ROCK_5C_RUNBOOK.md)

## Repository and runtime files

| Source | Role |
| --- | --- |
| [RunThis.py](RunThis.py), [helper/media_controller.py](helper/media_controller.py) | Entry point, record filtering, refresh worker, and mode selection. |
| [helper/api_handler.py](helper/api_handler.py), [helper/cache_handler.py](helper/cache_handler.py), [helper/schedule.py](helper/schedule.py) | Feed persistence, media downloads, and API time parsing. |
| [helper/display_handler.py](helper/display_handler.py), [helper/mpv_player.py](helper/mpv_player.py), [helper/player.lua](helper/player.lua) | Media preparation, mpv process and IPC, and the on-screen interface. |
| [helper/information_board.py](helper/information_board.py), [helper/remote_input.py](helper/remote_input.py) | Schedule directory and integrated UART input. |
| [config_portal.py](config_portal.py), [templates/](templates/), [static/](static/) | Portal backend, templates, and browser assets. |
| [installer.py](installer.py), [device_update.py](device_update.py), [service_files/](service_files/) | Deployment, software updates, and systemd templates. |
| [firmware/](firmware/), [radxa/](radxa/) | ESP sender/receiver firmware, UART protocol, diagnostics, and staff configuration. |
| [tests/](tests/), [tools/](tools/) | Regression tests, local API, playback smoke checks, and UART setup. |

| Device-local path | Contents |
| --- | --- |
| `config.json`, `config.json.before-player-update` | Active settings and the initial migration backup. These can contain credentials. |
| `api_data.json`, `eposter_cache/` | Last saved poster feed and completed media downloads. |
| `.playback-status.json` | Playback heartbeat and player diagnostics. |
| `.portal_secret`, `.update-status.json` | Portal session secret and persistent software update progress. |
| `.venvs/`, `venv` | Versioned Python environments and the link to the active environment. |
| `local_test/` | Development feed and sample media. |

The paths in the device-local table are ignored by Git. Prepared images,
transition captures, and mpv IPC files live in temporary storage.
