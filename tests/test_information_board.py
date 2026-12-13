"""Directory data, timing, circular pages and retained cache behavior."""
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from helper.information_board import InformationBoard, directory_records, board_geometry


def slot(paper, start=900, end=2000, **extra):
    return dict(paper_id=paper, corresponding_author="Test Author", paper_title="Test Paper",
                start_date_time=datetime.fromtimestamp(start, timezone.utc).isoformat(),
                end_date_time=datetime.fromtimestamp(end, timezone.utc).isoformat(), **extra)


class DirectoryTests(unittest.TestCase):
    def use_system_timezone(self, name):
        settings = patch.dict(os.environ, TZ=name)
        settings.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(settings.stop)

    def test_all_screens_and_legacy_records_are_public_and_deduplicated(self):
        item = slot("0031", email="secret@example.org", mobile="private", eposter_file="private-url")
        rows = directory_records(dict(
            screens=[dict(screen_number=1, hardware_ID=99, records=[item]), dict(screen_number=2, records=[item])],
            booking_slot=[dict(screen_id=1, records=[item]), dict(records=[slot("P2", device_id=3)])],
            data=[slot("P3", screen_number=4)]))
        self.assertEqual([r["screen"] for r in rows], ["1", "2", "3", "4"])
        self.assertEqual(rows[0]["paper"], "0031")
        self.assertNotIn("secret", json.dumps(rows))
        self.assertNotIn("private", json.dumps(rows))

    def test_bad_rows_do_not_hide_valid_rows(self):
        rows = directory_records(dict(screens=42, booking_slot=None,
            data=[None, slot("invalid", end=800, screen_number=1), slot("valid", screen_number=2)]))
        self.assertEqual([r["paper"] for r in rows], ["valid"])

    def test_display_paper_feed_dates_conference_qr_and_all_screens(self):
        self.use_system_timezone("Asia/Kolkata")
        paper = {"paper_id": "0031", "paper_title": "Sensor research", "start_time": "2026-12-11 10:00:00",
                 "end_time": "2026-12-11 10:05:00", "qr_code": "https://example.test/qr.svg"}
        data = {"status": True, "conference": {"id": 14, "name": "IEEE SENSORS@25"},
                "screens": [{"screen_id": i, "papers": [paper]} for i in range(1, 14)]}
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "api_data.json"
            path.write_text(json.dumps(data))
            board = InformationBoard(path)
            board.read(0, "Asia/Kolkata")
            seen = set()
            for step in range(8):
                page = board.page(datetime(2026, 12, 11, tzinfo=timezone.utc).timestamp(), step*11, (1920, 1080))
                self.assertEqual(page["conference"], "IEEE SENSORS@25")
                self.assertTrue(page["with_qr"])
                for row in page["rows"]:
                    seen.add(row["screen"])
                    self.assertEqual(row["session_date"], "11 Dec 2026")
                    self.assertEqual(row["session"], "10:00 AM–10:05 AM")
                    self.assertEqual(row["author"], "")
                    self.assertIsNone(row["qr"])
            self.assertEqual(seen, {str(i) for i in range(1, 14)})
            from helper.qr_cache import svg_qr, qr_path
            from helper.json_utils import atomic_write_json
            qr = svg_qr((Path(__file__).parent / "fixtures/display-paper-qr.svg").read_bytes())
            atomic_write_json(qr_path(Path(root)/"eposter_cache/qr", paper["qr_code"]), qr)
            board.read(1, "Asia/Kolkata")
            self.assertEqual(board.page(0, 1, (1920, 1080))["rows"][0]["qr"], qr)
            path.write_text('{"status":false}')
            board.read(2)
            self.assertEqual(board.conference, "IEEE SENSORS@25")
            self.assertEqual(board.page(0, 2, (1080, 1920))["rows"][0]["qr"], qr)

    def test_full_schedule_groups_each_screen_and_displays_system_time(self):
        self.use_system_timezone("Africa/Cairo")
        board = InformationBoard("/unused")
        board.read(0)
        board.records = directory_records(dict(data=[
            slot("tomorrow", start=87400, end=87800, screen_number=2),
            slot("running", screen_number=10),
            slot("later", start=1301, screen_number=1),
            slot("ended", end=1000, screen_number=2)]), "UTC")
        page = board.page(1000, 0, (1920,1080))
        rows = page["rows"]
        self.assertEqual([(row["screen"], row["paper"], row["screen_span"]) for row in rows],
                         [("1", "later", 1), ("2", "ended", 2), ("2", "tomorrow", 0), ("10", "running", 1)])
        self.assertEqual(rows[1]["session"], "2:15 AM–2:16 AM")
        self.assertEqual(rows[1]["session_date"], "01 Jan 1970")
        self.assertEqual(rows[2]["session_date"], "02 Jan 1970")
        self.assertEqual(page["date"], "01 Jan 1970")
        self.assertEqual(page["timezone_label"], "Cairo")
        self.assertEqual(page["utc_offset"], 7200)
        self.assertEqual(board.page(5000, 1, (1920,1080))["rows"], rows)

    def test_api_timezone_applies_before_display_conversion_across_midnight(self):
        self.use_system_timezone("Africa/Cairo")
        board = InformationBoard("/unused")
        record = slot("night", screen_number=1) | {
            "start_date_time": "2026-11-25 21:30:00", "end_date_time": "2026-11-25 23:00:00"}
        board.records = directory_records({"data": [record]}, "UTC")
        page = board.page(datetime(2026, 11, 25, 22, 30, tzinfo=timezone.utc).timestamp(), 0, (1920, 1080))
        row, = page["rows"]
        self.assertEqual(page["date"], "26 Nov 2026")
        self.assertEqual(row["session"], "11:30 PM–1:00 AM")
        self.assertEqual(row["session_date"], "25 Nov–26 Nov 2026")

    def test_system_timezone_changes_and_daylight_saving(self):
        self.use_system_timezone("Africa/Cairo")
        now = datetime(2026, 7, 1, 22, tzinfo=timezone.utc).timestamp()
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "api_data.json"
            path.write_text(json.dumps({"data": [slot("summer", now, now + 1800, screen_number=1)]}))
            board = InformationBoard(path)
            board.read(0)
            page = board.page(now, 0, (1920, 1080))
            self.assertEqual((page["date"], page["utc_offset"]), ("02 Jul 2026", 10800))
            self.assertEqual(page["rows"][0]["session"], "1:00 AM–1:30 AM")

            with patch.dict(os.environ, TZ="Asia/Kolkata"):
                board.read(2)
                page = board.page(now, 2, (1920, 1080))
                self.assertEqual((page["timezone_label"], page["utc_offset"]), ("Kolkata", 19800))
                self.assertEqual(page["rows"][0]["session"], "3:30 AM–4:00 AM")

    def test_pages_wrap_fill_and_single_page_never_duplicates(self):
        board = InformationBoard("/unused")
        geometry = dict(capacity=10, top=100, headings=40, meta=40, row_height=80)
        with patch("helper.information_board.board_geometry", return_value=geometry):
            for count in (0, 5, 10, 25):
                board.records = directory_records(dict(data=[slot(str(i), screen_number=i) for i in range(count)]))
                pages = [board.page(1000, t, (1920,1080)) for t in (0,11,22,33)]
                for page in pages:
                    self.assertEqual(len(page["rows"]), min(10,count))
                    self.assertEqual(len({r["paper"] for r in page["rows"]}), len(page["rows"]))
                if count<=10:
                    self.assertEqual(pages[0]["rows"], pages[-1]["rows"])
                    self.assertFalse(pages[-1]["animate"])
                else:
                    self.assertEqual([int(r["paper"]) for r in pages[2]["rows"]], list(range(20,25))+list(range(5)))
                    self.assertEqual([int(r["paper"]) for r in pages[3]["rows"]], list(range(5,15)))
                    self.assertTrue(pages[2]["animate"])

    def test_page_hold_and_screen_groups_split_to_fill_every_row(self):
        board = InformationBoard("/unused")
        geometry = dict(capacity=5, top=100, headings=40, meta=40, row_height=80)
        board.records = directory_records({"data": [
            slot(f"{screen}-{i}", screen_number=screen)
            for screen, count in ((1, 2), (2, 3), (3, 7), (4, 2)) for i in range(count)]})
        with patch("helper.information_board.board_geometry", return_value=geometry):
            first = board.page(1000, 0, (1920,1080))
            self.assertEqual(board.page(1000, 10.99, (1920,1080))["rows"], first["rows"])
            self.assertEqual([r["screen_span"] for r in first["rows"]], [2, 0, 3, 0, 0])
            second = board.page(1000, 11, (1920,1080))
            self.assertTrue(second["animate"])
            self.assertEqual([r["screen_span"] for r in second["rows"]], [5, 0, 0, 0, 0])
            third = board.page(1000, 22, (1920,1080))
            self.assertEqual([r["paper"] for r in third["rows"]], ["3-5", "3-6", "4-0", "4-1", "1-0"])
            self.assertEqual([r["screen_span"] for r in third["rows"]], [2, 0, 2, 0, 1])
            self.assertEqual(third["label"], "Showing 11–14 + 1–1 of 14")
            fourth = board.page(1000, 33, (1920,1080))
            self.assertEqual(fourth["rows"][0]["paper"], "1-1")
            self.assertEqual(fourth["rows"][0]["screen_span"], 1)

    def test_portrait_fills_content_area_and_repeats_split_screen_badge(self):
        board = InformationBoard("/unused")
        board.with_qr = True
        board.records = directory_records({"data": [
            slot(f"{screen}-{i}", screen_number=screen)
            for screen in range(1, 9) for i in range(2)]})
        first = board.page(1000, 0, (1080,1920))
        second = board.page(1000, 11, (1080,1920))
        count = len(first["rows"])
        self.assertGreater(count, 7)
        self.assertEqual([r["screen_span"] for r in first["rows"]], [2,0]*(count//2)+[1])
        self.assertEqual(first["rows"][-1]["paper"], f"{count//2+1}-0")
        self.assertEqual(second["rows"][0]["paper"], f"{count//2+1}-1")
        self.assertEqual(second["rows"][0]["screen_span"], 1)
        self.assertEqual(len(second["rows"]), count)
        self.assertEqual(len({r["paper"] for r in second["rows"]}), count)
        for page in (first, second):
            self.assertEqual(sum(row["height"] for row in page["rows"]), page["geometry"]["content_height"])

    def test_page_count_adapts_to_content_and_never_duplicates_small_feeds(self):
        board = InformationBoard("/unused")
        board.with_qr = True
        def records(title, count=20):
            return directory_records({"data": [slot(str(i), screen_number=1) | {"paper_title": title}
                                               for i in range(count)]})
        board.records = records("Short title")
        short = board.page(1000, 0, (1080,1920))
        board.records = records("Long scientific research title with detailed methodology " * 5)
        long = board.page(1000, 1, (1080,1920))
        self.assertLess(len(long["rows"]), len(short["rows"]))
        self.assertTrue(board.page(1000, 12, (1080,1920))["animate"])
        for page in (short, long):
            self.assertEqual(sum(row["height"] for row in page["rows"]), page["geometry"]["content_height"])
            for row in page["rows"]:
                self.assertLessEqual(len(row["title_lines"])*row["title_font"]*1.3,
                                     row["height"]-2*page["geometry"]["unit"])
        board.records = records("Only two papers", 2)
        small = board.page(1000, 13, (1080,1920))
        self.assertEqual(len(small["rows"]), 2)
        self.assertEqual(sum(row["height"] for row in small["rows"]), small["geometry"]["content_height"])
        self.assertFalse(board.page(1000, 24, (1080,1920))["animate"])

    def test_mixed_title_lengths_have_different_row_heights_and_fit_footer(self):
        board = InformationBoard("/unused")
        board.with_qr = True
        board.records = directory_records({"data": [
            slot(str(i), screen_number=i//2) | {"paper_title": "short" if i%2 else "Research title "*17}
            for i in range(24)]})
        seen = set()
        for step in range(8):
            page = board.page(1000, step*11, (1080,1920))
            rows = page["rows"]
            seen.update(row["paper"] for row in rows)
            self.assertGreater(len({row["height"] for row in rows}), 1)
            self.assertEqual(sum(row["height"] for row in rows), page["geometry"]["content_height"])
            self.assertEqual(sum(row["screen_height"] for row in rows), page["geometry"]["content_height"])
        self.assertEqual(len(seen), 24)

    def test_refresh_and_resize_keep_first_visible_paper_when_possible(self):
        board = InformationBoard("/unused")
        board.with_qr = True
        data = {"data": [slot(str(i), screen_number=1) for i in range(20)]}
        board.records = directory_records(data)
        board.page(1000, 0, (1080,1920))
        before = board.page(1000, 11, (1080,1920))
        board.records = directory_records(data)
        refreshed = board.page(1000, 12, (1080,1920))
        resized = board.page(1000, 13, (1920,1080))
        self.assertEqual(refreshed["rows"][0]["paper"], before["rows"][0]["paper"])
        self.assertEqual(resized["rows"][0]["paper"], before["rows"][0]["paper"])

    def test_geometry_fits_and_does_not_depend_on_list_length(self):
        for size in ((1920,1080),(1080,1920),(3840,2160),(960,540)):
            for with_qr in (False, True):
                g = board_geometry(size, with_qr)
                footer=round(48*max(.75,min(size)/1080))
                used = g["top"]+g["headings"]+g["row_height"]*g["capacity"]+g["meta"]+footer
                self.assertLessEqual(used,size[1]-20)
                self.assertLess(size[1]-20-used,g["row_height"])
                self.assertEqual(g["top"]+g["headings"]+g["content_height"]+g["meta"]+footer,
                                 size[1]-20)

    def test_invalid_cache_retains_last_good_entries_but_valid_empty_clears(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"api_data.json"
            path.write_text(json.dumps(dict(data=[slot("saved", screen_number=1)])))
            board=InformationBoard(path)
            board.read(0)
            path.write_text("{")
            board.read(2)
            self.assertEqual(board.page(1000,2,(1920,1080))["rows"][0]["paper"],"saved")
            self.assertIn("saved entries",board.notice)
            self.assertEqual(board.page(2000,3,(1920,1080))["rows"][0]["paper"],"saved")
            path.write_text('{"data":[]}')
            board.read(4)
            self.assertEqual(board.records,[])
            self.assertEqual(board.page(2001,4,(1920,1080))["rows"],[])
