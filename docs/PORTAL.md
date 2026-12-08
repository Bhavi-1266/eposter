# Device portal

The management page runs independently of the mpv display controller. Templates live in
templates/ and local browser assets in static/. No CDN, web font download,
frontend framework, or build command is needed.

The overview shows the display service state, available storage, memory usage,
uptime, cached media count, video player availability, and board time. These are
basic diagnostics: an active service is not proof that playback is progressing.
The feed timestamp is when saved API content changed, not its last network check.
The portal validates API URL format; it does not fetch or test the remote feed.

## Updating the board

After pulling these files into /home/rock/eposter, run:

    sudo python3 installer.py

Use the full installer for this update to install mpv, fonts, and the Python
dependencies, including Waitress. The services-only option does not install
system packages or new Python dependencies. The service
entrypoint remains config_portal.py on port 80.

Open the board's IP in a browser and sign in again. Old sessions are intentionally
invalidated because they lack the new credential/session token fields.

## Editing settings

All editable settings are grouped under Display, Content API, and Network.
Blank password/token fields retain the saved value. Clearing a saved secret
requires its separate checkbox. Saved secrets are never rendered in the page.
Existing plaintext credentials in config.json remain compatible.

Changes remain on the page after validation, network, or server errors. A timed
out save may have reached the board; check/reload before retrying. Reloading
discards unsaved edits. The portal never automatically retries a write request.
Concurrent edits from another tab or the display controller produce a conflict,
rather than overwriting the newer configuration.

Saving writes config.json atomically with its existing permissions. A held
configuration lock times out after two seconds. Missing, malformed, or unreadable
configuration produces an explicit error; default admin credentials are not
substituted. Detailed unexpected errors are logged to eposter-admin's journal.

The controller reloads display settings every second, including during videos.
Hardware ID and content API changes trigger a background refresh. Downloads can
take longer; the portal does not restart the display. Wi-Fi credentials apply on
the next connection attempt.

## Resource limits

The compact interface groups controls into Display, Content API, Network, and
Device & updates tabs. Display includes Information directory mode and its
3–60 second page hold (11 seconds by default). The directory groups the full API
schedule by screen number and shows the device's local time alongside GMT.
The Display status uses the existing `.playback-status.json` heartbeat, considering
it current for 90 seconds; this also supports foreground RunThis.py processes.
Service state alone is not evidence that video is playing.

- Four Waitress request threads and 32 open connections.
- 16 KB request body and header limits; 256 KB configuration read limit.
- Status is cached in memory for 30 seconds, shared across browser tabs.
- Polling pauses in hidden tabs and backs off to 120 seconds on failures.
- Cache inventory scans at most 2,048 entries; no media decoding or thumbnail generation.
- No scheduled API downloads, subprocesses, or disk writes from the portal when idle.
- NetworkManager actions are on demand, serialized, and limited to four seconds per command.

Wi-Fi power settings use the active profile UUID, not an assumed profile name.
They apply at the next reconnection. The portal does not reconnect Wi-Fi and risk
disconnecting its own management session.

## Diagnostics

    sudo journalctl -u eposter-admin.service -n 50 --no-pager
    sudo journalctl -u eposter-display.service -n 50 --no-pager

The portal provides session authentication, CSRF checks, a short sign-in attempt
limit, and local-only assets. Deployment remains a trusted LAN HTTP service.

The regression checks use temporary configuration and mocked system commands:

    python3 -m unittest discover -s tests -p test_portal.py

Waitress tuning follows https://docs.pylonsproject.org/projects/waitress/en/stable/arguments.html.

## Software updates

The authenticated, CSRF-protected `POST /api/update` also requires the current
admin password. It launches a separate systemd service, so restarting the portal
does not interrupt installation. `GET /api/update` reports persistent progress
and detects an interrupted job. Concurrent starts are rejected.

The worker runs Git as the checkout owner, requires `main` with no tracked edits,
pulls `origin main` using `--ff-only`, then runs `/usr/bin/python3 installer.py`
as root. Remote access must work without prompts. Pull failures skip installation;
installer failures attempt to start both services again. Detailed installer output
is in `journalctl -u eposter-update.service`; state is in ignored
`.update-status.json`. A failed install may leave updated code or dependencies;
the installer restores the previous Python environment and configuration after
activation failure, but Git changes and system packages are not rolled back.

Device configuration (`config.json`), its backups, portal session secret, feeds,
cache, generated output, environments, logs, and local agent settings are ignored.
Keep `config.example.json` and example API data tracked for fresh installations.
