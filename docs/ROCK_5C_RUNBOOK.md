# ePoster on the ROCK 5C

Use this runbook from the Radxa desktop or an SSH session. The board account
is `rock`, the checkout is `/home/rock/eposter`, and the presenter receiver
uses `/dev/ttyS6`. Update these paths if the board is installed elsewhere.

## Update and start ePoster

From the board:

```bash
cd /home/rock/eposter
git status --short --branch
git pull --ff-only origin main && sudo python3 installer.py
```

The installer preserves `config.json` and downloaded media. It installs and
starts two services. If it reports that UART6 needs activation, run
`sudo reboot` after the installer finishes. The display uses the board's
graphical session.

| Service | Process | Purpose |
| --- | --- | --- |
| `eposter-admin.service` | `config_portal.py` as root | Settings portal and status on port 80 |
| `eposter-display.service` | `RunThis.py` as rock, with an mpv child | Playback, API refresh, and presenter UART |
| `eposter-update.service` | `device_update.py` | Temporary job started by the portal's software update button |

```bash
systemctl list-units 'eposter-*.service' --all
systemctl is-active eposter-admin.service eposter-display.service
sudo systemctl restart eposter-display.service
```

Use the full installer after an update that changes dependencies, systemd
templates, or hardware setup. For a Python or Lua edit on an already installed
board, restart the affected service to load the new code.

## Run in the terminal and save output

Open a terminal in the board's **graphical desktop**. Stop the display service
first to release mpv and the UART. The portal can keep running.

```bash
cd /home/rock/eposter
sudo systemctl stop eposter-display.service
./venv/bin/python -u RunThis.py 2>&1 | tee "$HOME/eposter-run.log"
```

Press **Ctrl+C** to stop the terminal run. Restore the installed display:

```bash
sudo systemctl start eposter-display.service
```

## Access the portal and change settings

```bash
hostname -I
curl -sS -o /dev/null -w 'HTTP %{http_code}\n' http://127.0.0.1/login
```

Open `http://127.0.0.1` on the board, or `http://<board-IP>` on a phone or laptop
on the same network. Use the board's credentials from `config.json`. A response
of `HTTP 200` confirms the login page is reachable on the board.

The portal writes `config.json`. The display rereads it about once a second.
Use **Content API** to set the endpoint, and **Display** to select the screen
number and mode. Use these commands if editing the settings directly:

```bash
cd /home/rock/eposter
nano config.json
./venv/bin/python -m json.tool config.json > /dev/null
```

| Setting | Effect |
| --- | --- |
| `api.poster_api_url` | URL of the poster schedule on this device |
| `api.timezone` | Timezone used for API timestamps that have no offset |
| `display.screen_number` | Screen assignment used for media playback |
| `display.Mode` | `Time` follows the schedule, `Scroll` rotates cached media, `Menu` shows the media library, and `Info` shows the full schedule |
| `display.info_page_seconds` | Info page hold, 11 seconds by default |
| `display.rotation_degree` | One of 0, 90, 180, or 270 degrees |
| `presenter_remote.enabled` and `port` | Set to `true` and `/dev/ttyS6` for this receiver |

The API response is cached in `api_data.json`. Downloaded media goes into
`eposter_cache/`. The portal uses `.playback-status.json` to report player health.

## Debug playback and the API

```bash
cd /home/rock/eposter
git log -1 --oneline
date -Is
timedatectl status
sudo journalctl -u eposter-display.service -b -n 80 --no-pager
sudo journalctl -u eposter-admin.service -b -n 40 --no-pager
sudo journalctl -u eposter-display.service -f
```

Press **Ctrl+C** to stop following the journal. The display continues running.
If the portal's software update reports an error, check its separate log:

```bash
sudo journalctl -u eposter-update.service -n 80 --no-pager
```

Check the current screen's saved schedule without printing credentials or
media URLs:

```bash
./venv/bin/python - <<'PY'
from datetime import datetime
from RunThis import get_device_records, load_config
from helper.schedule import active_record

screen = load_config().get('display', {}).get('screen_number')
records, _ = get_device_records(screen)
now = datetime.now().astimezone()
active = active_record(records, now.timestamp())
print('Board time:', now.isoformat(timespec='seconds'))
print('Screen:', screen, 'scheduled rows:', len(records))
print('Rows with a poster or video URL:', sum(bool(r.get('eposter_file') or r.get('file')) for r in records))
print('Active paper:', active.get('paper_id', 'unknown') if active else 'none')
for row in records[:10]:
    print(row['start_dt'].astimezone().isoformat(timespec='minutes'),
          'to', row['end_dt'].astimezone().isoformat(timespec='minutes'),
          'media URL:', 'yes' if row.get('eposter_file') or row.get('file') else 'missing')
PY
```

Common outcomes:

- **Screensaver in Time mode** means the screen has no playable scheduled
  media at the current time. Check the board clock, screen number, slot, and
  download logs. Use Info mode to see the saved schedule across all screens.
- **Four records but zero media URLs** means the feed contains schedule rows
  with no poster or video attached. Upload the presentation media in the API's
  source system so the feed supplies an `eposter_file` URL.
- **Repeated decoder errors during a real slot** warrant checking the file and
  the available codecs. Use `mpv --vd=help | grep -i h264` to list H.264 decoders.

## Verify the presenter remote

The ROCK 5C physical pins are **19 TX → receiver RX**, **21 RX ← receiver TX**,
and **20 GND → receiver GND**. UART6-M1 uses 3.3 V logic at 115200 8N1.

```bash
cd /home/rock/eposter
ls -l /dev/ttyS6
id rock
sudo journalctl -u eposter-display.service -b --no-pager | grep -Ei 'presenter remote|presenter UART|remote button pressed' | tail -n 25
```

If the port is missing, run the UART setup step separately and reboot when it
reports activation is needed:

```bash
sudo bash tools/setup_uart6.sh
sudo cat /var/log/eposter/uart6-setup.log
```

With `RunThis.py` running, **`Remote button pressed: OK`** confirms receipt of
the press. For a visual test, select **Time** mode and play an active video.
Press **OK** twice to pause and resume. While paused, the small pause indicator
appears and the countdown continues. Hold **AIM** and move the remote to see
the red pointer. AIM can also be tested over the screensaver in Time mode.

For a UART-only diagnostic, exit any foreground `RunThis.py` first. Then:

```bash
sudo systemctl stop eposter-display.service
./venv/bin/python radxa/remote start --port /dev/ttyS6
```

Press a few buttons. Look for `{"type":"button","key":"OK"}` and an increasing
`accepted` count. **Ctrl+C** exits the diagnostic. Keep a single process in
charge of `/dev/ttyS6`. Start the display service again when finished:

```bash
sudo systemctl start eposter-display.service
```

If changing the ID or channel on a **JSON v1** remote, leave ePoster running
as the UART owner. Run this as `rock` from the checkout, replacing the IDs
with the intended current and new IDs:

```bash
./venv/bin/python radxa/remote set-config remote-001 --device-id remote-012 --channel 6
```

Supply either setting or both. A matching `config_result` with `status: "ok"`
reports confirmation from the receiver. For legacy firmware, the staff tool
is `./venv/bin/python radxa/configure.py`.

## Record the separate UART terminal to Exampledata

This script lives outside the ePoster checkout. Exit any foreground UART
diagnostic first. Stop the display service while this script owns the port:

```bash
sudo systemctl stop eposter-display.service
(
  cd /home/rock/Prashant/uart_example &&
  python3 -u uart_terminal.py 2>&1 | tee Exampledata
)
```

The command displays live output and writes both output streams to
`/home/rock/Prashant/uart_example/Exampledata`. Press **Ctrl+C** to finish. Use
`tee -a Exampledata` to append on a later run. Then restore ePoster:

```bash
sudo systemctl start eposter-display.service
```

## Run automated checks and the touchpad test

```bash
cd /home/rock/eposter
./venv/bin/python -m unittest discover -s tests
./venv/bin/python tools/playback_smoke.py --quick
./venv/bin/python tools/playback_smoke.py --integration
./venv/bin/python radxa/tests/station_pty.py
```

The mpv smoke test intentionally tries an invalid file to check recovery.
Judge it by its final result and exit status. The pseudo-terminal test
simulates the receiver and is useful without the physical ESPs.

For touchpad testing, start a foreground display on a laptop with the repo
and venv installed. On the ROCK 5C, stop the installed display first if you
want to use this command with a mouse and keyboard on its desktop instead:

```bash
EPOSTER_TOUCHPAD_AIM=1 ./venv/bin/python RunThis.py
```

In **Time** mode, focus the player and hold **A** while moving the touchpad.
Each press starts the red dot in the center of the playback area. **Space**
tests pause and resume during an active video.

## What to save for a future chat

Keep the Git commit, the failing command, the relevant journal lines, the
screen number and mode, and any button output from `Exampledata`. Remove
passwords and token-bearing API or media URLs before sharing logs. Link this
file in the new session so the device setup is easy to recover.
