"""Portal regression checks use temporary state and mocked device commands."""
import copy
import errno
import fcntl
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import config_portal as portal


class PortalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = copy.deepcopy(portal.DEFAULTS)
        self.config.update(username="admin", password="test-admin-private")
        self.config["api"].update(poster_api_url="http://127.0.0.1:8080/api/posters", poster_token="api-private-token")
        self.config["wifi"]["password1"] = "wifi-private-password"
        self.config["custom_setting"] = {"keep": True}
        self.path = self.root / "config.json"
        self.path.write_text(json.dumps(self.config), encoding="utf-8")
        self.path.chmod(0o640)
        self.app = portal.create_app(self.root)
        self.app.testing = True
        self.client = self.app.test_client()

    def token(self):
        with self.client.session_transaction() as sess:
            return sess["csrf_token"]

    def login(self):
        self.assertEqual(self.client.get("/login").status_code, 200)
        response = self.client.post("/login", data={
            "username": "admin", "password": "test-admin-private", "csrf_token": self.token()
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get("/").status_code, 200)

    def form(self):
        return dict(
            csrf_token=self.token(), revision=portal.read_config(self.root)[1],
            admin_password="test-admin-private", device_id="1", mode="Scroll",
            rotation="90", auto_scroll="15", cache_refresh="60", request_timeout="15",
            max_media_size_mb="512", connect_timeout="20",
            poster_api_url="http://192.168.1.4:8080/api/posters",
            ssid1="Conference", ssid2="", pass1="", pass2="", poster_token="",
        )

    def test_screen_number_save_and_status(self):
        self.config['hardware_id'] = 55
        self.path.write_text(json.dumps(self.config))
        self.login()
        form = self.form()
        form.pop("device_id")
        form["screen_number"] = "42"
        result = self.client.post("/save", data=form)
        self.assertEqual(result.status_code, 200, result.json)
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved["display"]["screen_number"], 42)
        self.assertNotIn("device_id", saved["display"])
        self.assertNotIn("hardware_ID", saved["display"])
        self.assertEqual(saved['hardware_id'], 55)
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn('name="screen_number"', page)
        self.assertIn("Screen 42", page)
        self.assertIn('Hardware ID 55', page)
        with patch("config_portal.device_snapshot", return_value={"warnings": []}):
            device = self.client.get("/api/status").json["device"]
            self.assertEqual(device['screen_number'], 42)
            self.assertEqual(device['hardware_id'], 55)

    def test_info_mode_duration_saves_and_legacy_form_preserves_it(self):
        self.login()
        form = self.form() | {'mode': 'Info', 'info_page_seconds': '9'}
        self.assertEqual(self.client.post('/save', data=form).status_code, 200)
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved['display']['Mode'], 'Info')
        self.assertEqual(saved['display']['info_page_seconds'], 9)
        self.assertEqual(self.client.post('/save', data=self.form()).status_code, 200)
        self.assertEqual(json.loads(self.path.read_text())['display']['info_page_seconds'], 9)
        for value in ('0', '61', 'invalid'):
            response = self.client.post('/save', data=self.form() | {'info_page_seconds': value})
            self.assertEqual(response.status_code, 422)
            self.assertIn('info_page_seconds', response.json['fields'])

    def test_foreground_heartbeat_and_stale_status(self):
        health = self.root / '.playback-status.json'
        with patch('config_portal.shutil.which', return_value=None):
            health.write_text(json.dumps(dict(checked_at=time.time(), ready=True, error=None)))
            result = portal.device_snapshot(self.root)
            self.assertEqual(result['playback_state'], 'Running')
            health.write_text(json.dumps(dict(checked_at=time.time()-100, ready=True)))
            self.assertEqual(portal.device_snapshot(self.root)['playback_state'], 'Unknown')
            health.write_text('[]')
            self.assertEqual(portal.device_snapshot(self.root)['playback_state'], 'Unknown')

    def test_playback_controls_default_on_and_appear_in_portal(self):
        keys = ('play_pause_enabled', 'seek_enabled')
        for key in keys:
            self.config['display'].pop(key)
        self.path.write_text(json.dumps(self.config))
        self.login()
        settings, _ = portal.read_config(self.root)
        page = self.client.get('/').get_data(as_text=True)
        for key in keys:
            self.assertIs(settings['display'][key], True)
            self.assertIn(f'name="{key}"', page)

    def test_playback_controls_save_independently_and_legacy_forms_preserve_them(self):
        self.login()
        for key in ('play_pause_enabled', 'seek_enabled'):
            with self.subTest(key=key):
                form = self.form() | {key: '0'}
                self.assertEqual(self.client.post('/save', data=form).status_code, 200)
                saved = json.loads(self.path.read_text())['display']
                self.assertIs(saved[key], False)
                self.assertEqual(self.client.post('/save', data=self.form()).status_code, 200)
                self.assertEqual(json.loads(self.path.read_text())['display'], saved)
                self.assertEqual(self.client.post('/save', data=self.form() | {key: '1'}).status_code, 200)
                self.assertIs(json.loads(self.path.read_text())['display'][key], True)
                for other in ('play_pause_enabled', 'seek_enabled'):
                    if other != key:
                        self.assertIs(saved[other], True)

    def test_invalid_playback_controls_do_not_write_settings(self):
        self.login()
        before = self.path.read_bytes()
        for key in ('play_pause_enabled', 'seek_enabled'):
            response = self.client.post('/save', data=self.form() | {key: 'false'})
            self.assertEqual(response.status_code, 422)
            self.assertIn(key, response.json['fields'])
            self.assertEqual(self.path.read_bytes(), before)

    def test_retired_mute_setting_is_not_displayed_or_saved(self):
        self.config['display'].update(mute_enabled=False, video_audio=True)
        self.path.write_text(json.dumps(self.config))
        self.login()
        page = self.client.get('/').get_data(as_text=True)
        self.assertNotIn('name="mute_enabled"', page)
        response = self.client.post('/save', data=self.form() | {'mute_enabled': '1'})
        self.assertEqual(response.status_code, 200)
        saved = json.loads(self.path.read_text())['display']
        self.assertNotIn('mute_enabled', saved)
        self.assertIs(saved['video_audio'], True)

    def test_previous_portal_field_still_updates_only_screen_number(self):
        self.config['hardware_id'] = 55
        self.path.write_text(json.dumps(self.config))
        self.login()
        form = self.form()
        form.pop('device_id')
        form['hardware_ID'] = '8'
        self.assertEqual(self.client.post('/save', data=form).status_code, 200)
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved['display']['screen_number'], 8)
        self.assertEqual(saved['hardware_id'], 55)

    def test_legacy_identity_is_migrated_before_defaults(self):
        self.config["display"].pop("screen_number", None)
        self.config["display"]["device_id"] = 93
        self.path.write_text(json.dumps(self.config))
        loaded, _ = portal.read_config(self.root)
        self.assertEqual(loaded["display"]["screen_number"], 93)
        self.login()
        self.assertIn("Screen 93", self.client.get("/").get_data(as_text=True))

    def test_update_requires_login_csrf_and_password(self):
        self.assertEqual(self.client.get("/api/update").status_code, 401)
        self.assertEqual(self.client.post("/api/update").status_code, 401)
        self.login()
        self.assertEqual(self.client.post("/api/update", json={}).status_code, 403)
        with patch("config_portal.subprocess.run") as run:
            response = self.client.post("/api/update", json={"admin_password": "wrong"},
                                        headers={"X-CSRF-Token": self.token()})
        self.assertEqual(response.status_code, 403)
        run.assert_not_called()

    def test_update_launch_and_duplicate(self):
        self.login()
        headers = {"X-CSRF-Token": self.token()}
        with patch("config_portal.os.geteuid", return_value=0), patch("config_portal.shutil.which", return_value="/usr/bin/systemd-run"), patch("config_portal.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, stdout="inactive\n")
            response = self.client.post("/api/update", json={"admin_password": self.config["password"]}, headers=headers)
            self.assertEqual(response.status_code, 202)
            command = run.call_args.args[0]
            self.assertEqual(command[0], "systemd-run")
            self.assertIn("--unit=eposter-update.service", command)
            run.reset_mock()
            run.return_value = subprocess.CompletedProcess([], 0, stdout="active\n")
            response = self.client.post("/api/update", json={"admin_password": self.config["password"]}, headers=headers)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(run.call_count, 1)

    def test_update_detects_interrupted_job(self):
        self.login()
        portal.write_status(self.root, "running", "Installing")
        with patch("config_portal.subprocess.run", return_value=subprocess.CompletedProcess([], 3, stdout="inactive\n")):
            response = self.client.get("/api/update")
        self.assertEqual(response.json["update"]["state"], "failed")

    def test_authentication_and_csrf_are_required(self):
        self.assertEqual(self.client.get("/api/status").status_code, 401)
        self.client.get("/login")
        self.assertEqual(self.client.post("/login", data={"username": "admin", "password": "test-admin-private"}).status_code, 403)
        self.login()
        form = self.form()
        form.pop("csrf_token")
        self.assertEqual(self.client.post("/save", data=form).status_code, 403)

    def test_page_hides_saved_secrets_and_serves_local_assets(self):
        self.login()
        response = self.client.get("/")
        for secret in ("test-admin-private", "api-private-token", "wifi-private-password"):
            self.assertNotIn(secret, response.get_data(as_text=True))
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn("script-src 'self'", response.headers["Content-Security-Policy"])
        for path in ("/static/portal.css", "/static/portal.js"):
            with self.client.get(path) as asset:
                self.assertEqual(asset.status_code, 200)

    def test_save_preserves_secrets_unknown_fields_and_file_permissions(self):
        self.login()
        response = self.client.post("/save", data=self.form())
        self.assertEqual(response.status_code, 200, response.json)
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved["display"]["Mode"], "Scroll")
        self.assertEqual(saved["wifi"]["password1"], "wifi-private-password")
        self.assertEqual(saved["api"]["poster_token"], "api-private-token")
        self.assertEqual(saved["custom_setting"], {"keep": True})
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)
        self.assertEqual(response.json["revision"], portal.read_config(self.root)[1])

    def test_invalid_fields_never_write_config(self):
        self.login()
        before = self.path.read_bytes()
        form = self.form()
        form.update(rotation="45", auto_scroll="0", poster_api_url="file:///etc/passwd")
        response = self.client.post("/save", data=form)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(set(response.json["fields"]), {"rotation", "auto_scroll", "poster_api_url"})
        self.assertEqual(self.path.read_bytes(), before)

    def test_stale_tab_cannot_overwrite_display_mode_change(self):
        self.login()
        form = self.form()
        updated = copy.deepcopy(self.config)
        updated["display"]["Mode"] = "Time"
        self.path.write_text(json.dumps(updated))
        response = self.client.post("/save", data=form)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(json.loads(self.path.read_text())["display"]["Mode"], "Time")

    def test_clearing_secret_requires_explicit_flag(self):
        self.login()
        form = self.form()
        form["clear_poster_token"] = "1"
        response = self.client.post("/save", data=form)
        self.assertEqual(response.status_code, 200)
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved["api"]["poster_token"], "")
        self.assertEqual(saved["wifi"]["password1"], "wifi-private-password")

    def test_bad_config_never_falls_back_to_default_admin(self):
        self.path.write_text("{invalid")
        response = self.client.get("/login")
        self.assertEqual(response.status_code, 503)
        self.assertIn("invalid JSON", response.get_data(as_text=True))
        self.assertEqual(self.path.read_text(), "{invalid")

    def test_permission_failure_is_visible(self):
        with patch("config_portal.Path.open", side_effect=PermissionError):
            with self.assertRaises(portal.PortalError) as context:
                portal.read_config(self.root)
        self.assertEqual(context.exception.status, 503)
        self.assertIn("permissions", str(context.exception))

    def test_full_storage_returns_actionable_error(self):
        self.login()
        before = self.path.read_bytes()
        with patch("config_portal.atomic_write_json", side_effect=OSError(errno.ENOSPC, "full")):
            response = self.client.post("/save", data=self.form())
        self.assertEqual(response.status_code, 503)
        self.assertIn("Storage is full", response.json["message"])
        self.assertEqual(self.path.read_bytes(), before)

    def test_lock_contention_is_bounded(self):
        self.login()
        with (self.root / ".config.json.lock").open("w") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            start = time.monotonic()
            response = self.client.post("/save", data=self.form())
            elapsed = time.monotonic() - start
        self.assertEqual(response.status_code, 503)
        self.assertLess(elapsed, 3.5)
        self.assertIn("busy", response.json["message"])

    def test_status_is_cached_and_does_not_report_unknown_as_healthy(self):
        self.login()
        with patch("config_portal.device_snapshot", return_value={"display_service": "unknown", "warnings": []}) as snapshot:
            first = self.client.get("/api/status")
            second = self.client.get("/api/status")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.json["device"]["display_service"], "unknown")
        snapshot.assert_called_once()

    def test_password_change_invalidates_old_session(self):
        self.login()
        self.config["password"] = "changed-on-board"
        self.path.write_text(json.dumps(self.config))
        self.assertEqual(self.client.get("/api/status").status_code, 401)

    def test_wrong_save_password_and_large_requests_are_rejected(self):
        self.login()
        form = self.form()
        form["admin_password"] = "wrong"
        self.assertEqual(self.client.post("/save", data=form).status_code, 403)
        response = self.client.post("/save", data="x" * 20000, headers={"X-CSRF-Token": self.token()}, content_type="application/x-www-form-urlencoded")
        self.assertEqual(response.status_code, 413)

    def test_nmcli_timeout_does_not_hang_or_report_off(self):
        with patch("config_portal.shutil.which", return_value="/usr/bin/nmcli"), patch(
            "config_portal.subprocess.run", side_effect=subprocess.TimeoutExpired("nmcli", 4)
        ):
            with self.assertRaises(portal.PortalError) as context:
                portal.wifi_power()
        self.assertEqual(context.exception.status, 504)

    def test_power_update_does_not_reconnect_wifi(self):
        replies = [
            subprocess.CompletedProcess([], 0, stdout="profile-uuid:802-11-wireless", stderr=""),
            subprocess.CompletedProcess([], 0, stdout="", stderr=""),
        ]
        with patch("config_portal.shutil.which", return_value="/usr/bin/nmcli"), patch(
            "config_portal.subprocess.run", side_effect=replies
        ) as run:
            self.assertEqual(portal.wifi_power(False), "OFF")
        self.assertEqual(run.call_args_list[1].args[0], [
            "/usr/bin/nmcli", "connection", "modify", "uuid", "profile-uuid",
            "802-11-wireless.powersave", "2",
        ])
        self.assertTrue(all(call.kwargs["timeout"] == 4 for call in run.call_args_list))

    def test_power_change_requires_password_and_boolean(self):
        self.login()
        headers = {"X-CSRF-Token": self.token()}
        self.assertEqual(self.client.post("/toggle_powersave", headers=headers, json={"enable": "false"}).status_code, 422)
        self.assertEqual(self.client.post("/toggle_powersave", headers=headers, json={"enable": False}).status_code, 403)

    def test_signin_attempts_are_limited_without_sleep(self):
        self.client.get("/login")
        data = {"username": "admin", "password": "wrong", "csrf_token": self.token()}
        for _ in range(10):
            self.assertEqual(self.client.post("/login", data=data).status_code, 401)
        self.assertEqual(self.client.post("/login", data=data).status_code, 429)


if __name__ == "__main__":
    unittest.main()
