"""Lossless SVG modules, bounded downloads and offline QR reuse."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import json

import RunThis

from helper.qr_cache import MAX_QR_BYTES, cached_qr, qr_path, svg_qr, sync_qr_cache

FIXTURE = Path(__file__).parent / "fixtures/display-paper-qr.svg"


class QrCacheTests(unittest.TestCase):
    def test_refresh_caches_qr_for_every_screen_in_info_mode(self):
        paper = {"paper_id": "1", "start_time": "2026-12-11 10:00:00",
                 "end_time": "2026-12-11 10:10:00", "qr_code": "https://example.test/qr.svg"}
        feed = {"screens": [{"screen_id": screen, "papers": [paper]} for screen in (1, 2)]}
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"api_data.json"
            path.write_text(json.dumps(feed))
            config = {"display": {"Mode": "Info"}, "api": {"timezone": "UTC", "request_timeout": 5}}
            with patch.object(RunThis, "API_DATA_JSON", path), \
                    patch.object(RunThis, "load_config", return_value=config), \
                    patch.object(RunThis.wifi_connect, "ensure_wifi_connection", return_value=False), \
                    patch.object(RunThis.cache_handler, "sync_cache"), \
                    patch.object(RunThis, "sync_qr_cache") as sync:
                # The directory still caches every screen with no playback screen assigned.
                self.assertEqual(RunThis.refresh_data_and_cache(None, None), ([], 5))
                self.assertEqual([row["screen"] for row in sync.call_args.args[0]], ["1", "2"])
                self.assertEqual(sync.call_args.args[1:], (Path(root)/"eposter_cache/qr", 5))
                sync.reset_mock()
                config["display"]["Mode"] = "Time"
                RunThis.refresh_data_and_cache(None, None)
                sync.assert_not_called()

    def test_real_api_svg_finder_patterns_and_holes(self):
        qr = svg_qr(FIXTURE.read_bytes())
        self.assertEqual(qr["size"], 29)
        modules = [[False]*29 for _ in range(29)]
        for x, y, width in qr["runs"]:
            modules[y][x:x+width] = [True]*width
        for left, top in ((0, 0), (22, 0), (0, 22)):
            for y in range(7):
                for x in range(7):
                    expected = x in (0, 6) or y in (0, 6) or (2 <= x <= 4 and 2 <= y <= 4)
                    self.assertEqual(modules[top+y][left+x], expected)

    def test_unsupported_or_unsafe_svg_is_not_a_qr(self):
        original = FIXTURE.read_bytes()
        for data in (b'<!DOCTYPE svg><svg/>', b'x'*(MAX_QR_BYTES+1),
                     original.replace(b'translate(0,0)', b'translate(1,1)'),
                     original.replace(b'M8 0L8 4', b'M8 0L9 4'),
                     original.replace(b'fill-rule="evenodd"', b'fill-rule="nonzero"')):
            with self.subTest(data=data[:30]), self.assertRaises(ValueError):
                svg_qr(data)

    def test_cache_reuse_partial_failure_retry_and_corruption(self):
        good, bad = "https://example.test/good.svg", "https://example.test/retry.svg"
        records = [{"qr_url": good}, {"qr_url": bad}, {"qr_url": good}]
        with tempfile.TemporaryDirectory() as root, patch('helper.qr_cache.requests.Session') as session:
            client = session.return_value.__enter__.return_value
            def response(data):
                context = MagicMock()
                context.__enter__.return_value.iter_content.return_value = [data]
                return context
            client.get.side_effect = [response(FIXTURE.read_bytes()), response(b'<svg/>')]
            sync_qr_cache(records, root)
            self.assertEqual(client.get.call_count, 2)
            self.assertIsNotNone(cached_qr(root, good))
            self.assertIsNone(cached_qr(root, bad))
            client.get.reset_mock()
            client.get.side_effect = [response(FIXTURE.read_bytes())]
            sync_qr_cache(records, root)
            self.assertEqual(client.get.call_count, 1)
            self.assertEqual(client.get.call_args.args, (bad,))
            client.get.reset_mock()
            sync_qr_cache(records, root)
            client.get.assert_not_called()
            qr_path(root, good).write_text('{"size":29,"runs":[[28,0,2]]}')
            self.assertIsNone(cached_qr(root, good))
