import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import call, patch

from collectors import police_photos as photos


def key(number, source="POLICE", sequence="1"):
    return {"atc_id": number, "source": source, "found_sequence": sequence}


def item(number, filename, **kwargs):
    return {**key(number, **kwargs), "item_name": "검정 지갑", "has_real_image": True,
            "image_url": "https://minwon24.police.go.kr/items/" + filename + ".jpg"}


class PhotoWatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "source.json"
        self.output = Path(tmp.name) / "with_photos" / "police_items.json"
        self.selection = Path(tmp.name) / "selected.json"
        self.rows = [item("A", "1"), item("B", "2"), item("A", "3", source="PORTAL_INSTITUTION")]
        self.download = self.mock("_download", return_value=b"jpeg")
        self.mock("normalize", side_effect=lambda value: value)
        self.today = self.mock("_today", return_value=date(2026, 12, 29))
        self.watch = self.make_watch()

    def mock(self, name, **options):
        mocked = patch.object(photos, name, **options)
        self.addCleanup(mocked.stop)
        return mocked.start()

    def make_watch(self, limit=30):
        return photos.PhotoWatch(self.source, self.output, self.selection, max_downloads=limit)

    def publish(self, rows=None):
        self.source.write_text(json.dumps(self.rows if rows is None else rows))
        self.watch.tick()

    def select(self, *keys):
        self.selection.write_text(json.dumps(keys))
        now = time.time_ns()
        os.utime(self.selection, ns=(now, now))

    def digests(self):
        return [r["image_sha256"] for r in json.loads(self.output.read_text())]

    def test_custody_filter_suppresses_new_requests_preserving_contents(self):
        ended = self.source.parent / "ended.json"
        self.watch = photos.PhotoWatch(self.source, self.output, self.selection, custody_ended=ended)
        self.publish()
        self.select(key("A"), key("B"), key("A", "PORTAL_INSTITUTION"))
        with redirect_stderr(io.StringIO()):
            self.watch.tick()
        self.download.assert_not_called()
        ended.write_text(json.dumps({"custody_ended": [key("A")]}))
        self.watch.tick()
        self.assertEqual(self.download.call_args_list, [call(row["image_url"]) for row in self.rows[1:]])
        before = self.output.read_bytes()
        ended.write_text(json.dumps({"custody_ended": [key("A"), key("B"), key("A", "PORTAL_INSTITUTION")]}))
        photos.collect(self.source, self.output, custody_ended=ended, refresh=True)
        self.assertEqual(self.download.call_count, 2)
        self.assertEqual(self.output.read_bytes(), before)

    def test_custody_change_halts_next_request_and_invalid_file_keeps_text(self):
        ended = self.source.parent / "ended.json"
        self.watch = photos.PhotoWatch(self.source, self.output, self.selection, custody_ended=ended)
        ended.write_text("bad")
        self.publish()
        self.select(key("A"), key("B"))
        with redirect_stderr(io.StringIO()):
            self.watch.tick()
        self.download.assert_not_called()
        self.assertEqual(len(self.digests()), 3)
        ended.write_text('{"custody_ended":[]}')

        def replace(_):
            ended.write_text(json.dumps({"custody_ended": [key("B")]}))
            return b"jpeg"

        self.download.side_effect = replace
        self.watch.tick()
        self.watch.tick()
        self.watch.tick()
        self.download.assert_called_once_with(self.rows[0]["image_url"])

    def test_only_downloadable_photos_count_toward_be_selection(self):
        self.rows[0]["image_url"] = "https://example.org/blocked.jpg"
        self.publish()
        self.assertTrue(json.loads(self.source.read_text())[0]["has_real_image"])
        self.assertEqual([r["has_real_image"] for r in json.loads(self.output.read_text())],
                         [False, True, True])
        self.select(key("A"), key("B"))
        self.watch.tick()
        self.download.assert_called_once_with(self.rows[1]["image_url"])

    def test_bootstrap_waits_for_new_selection_and_updates_text_without_photos(self):
        self.assertIsNone(self.watch.tick())
        self.select(key("A"))
        self.publish()
        self.assertEqual(self.digests(), [None] * 3)
        self.watch.tick()
        self.download.assert_not_called()
        self.select(key("A", "PORTAL_INSTITUTION"))
        self.watch.tick()
        self.download.assert_called_once_with(self.rows[2]["image_url"])
        self.assertEqual(list(map(bool, self.digests())), [False, False, True])
        self.rows[2]["image_url"] = item("A", "updated")["image_url"]
        self.rows[2]["item_name"] = "카드지갑"
        self.publish()
        self.assertEqual(self.digests(), [None] * 3)
        self.assertEqual(json.loads(self.output.read_text())[2]["item_name"], "카드지갑")
        self.assertEqual(self.download.call_count, 1)

    def test_watch_never_falls_back_to_full_download(self):
        self.publish()
        unchanged = self.output.stat().st_ino
        with redirect_stderr(io.StringIO()):
            for content in ("[]", "bad", "null", "[{}]", json.dumps([self.rows[0]]),
                            json.dumps([key("A"), key("A")]), json.dumps([key("UNKNOWN")])):
                self.selection.write_text(content)
                self.watch.tick()
        self.select(key("A"))
        old = time.time() - 181
        os.utime(self.selection, (old, old))
        self.watch.tick()
        self.download.assert_not_called()
        self.assertEqual(self.output.stat().st_ino, unchanged)

    def test_identical_source_republished_still_accepts_new_selection(self):
        self.publish()
        original = self.output.stat().st_ino
        self.publish()
        self.assertEqual(self.output.stat().st_ino, original)
        self.select(key("A"))
        self.watch.tick()
        self.download.assert_called_once_with(self.rows[0]["image_url"])

    def test_stale_even_if_newer_than_input_and_output(self):
        self.publish()
        self.select(key("A"))
        now = time.time()
        for i, path in enumerate((self.source, self.output, self.selection)):
            os.utime(path, (now - 200 + i, now - 200 + i))
        watch = self.make_watch()
        watch.tick()
        watch.tick()
        self.download.assert_not_called()

    def test_day_rollover_mid_batch_stops_until_next_cycle(self):
        self.publish()
        self.select(key("A"), key("B"))

        def midnight(_):
            self.today.return_value += timedelta(days=1)
            return b"jpeg"

        self.download.side_effect = midnight
        self.watch.tick()
        self.assertEqual(self.download.call_count, 1)
        self.assertEqual(list(map(bool, self.digests())), [True, False, False])

    def test_selection_order_reuse_and_no_republication_on_heartbeat(self):
        self.rows += [item("C", "2"), item("D", "no_img")]
        self.publish()
        keys = [key("B", sequence="01"), key("A"), key("C"), key("D")]
        self.select(*keys)
        self.watch.tick()
        self.assertEqual(self.download.call_args_list, [call(self.rows[i]["image_url"]) for i in (1, 0)])
        self.assertEqual(list(map(bool, self.digests())), [True, True, False, True, False])
        before = self.output.stat().st_ino
        self.select(*keys)
        self.watch.tick()
        self.select()
        self.watch.tick()
        self.selection.unlink()
        self.make_watch().tick()
        self.assertEqual(self.output.stat().st_ino, before)
        self.assertEqual(self.download.call_count, 2)

    def test_kst_daily_limit_survives_restarts_and_failure_cannot_starve_others(self):
        self.publish()
        self.select(key("B"), key("A"))
        self.download.side_effect = [TimeoutError("SECRET"), b"jpeg"]
        first = self.make_watch(limit=1)
        first.tick()
        self.download.assert_not_called()
        first.tick()
        self.assertEqual(self.download.call_count, 1)
        self.select(key("B"), key("A"))
        restarted = self.make_watch(limit=1)
        restarted.tick()
        restarted.tick()
        self.assertEqual(self.download.call_count, 1)
        self.today.return_value += timedelta(days=1)
        restarted.tick()
        self.assertEqual(self.download.call_args_list, [call(self.rows[i]["image_url"]) for i in (1, 0)])
        self.assertEqual(list(map(bool, self.digests())), [True, False, False])

    def test_reserves_before_request_and_does_not_repeat_on_selection_change(self):
        self.publish()
        self.select(key("A"))
        self.download.side_effect = [KeyboardInterrupt, b"jpeg"]
        with self.assertRaises(KeyboardInterrupt):
            self.watch.tick()
        self.select(key("A"), key("B"))
        restarted = self.make_watch()
        restarted.tick()
        restarted.tick()
        self.assertEqual(self.download.call_args_list, [call(self.rows[i]["image_url"]) for i in (0, 1)])

    def test_replacement_while_downloading_stops_further_requests(self):
        self.publish()
        self.select(key("A"), key("B"))

        def replace_selection(_):
            self.select()
            return b"received"

        self.download.side_effect = replace_selection
        self.watch.tick()
        self.assertEqual(self.download.call_count, 1)
        self.assertEqual(list(map(bool, self.digests())), [True, False, False])

    def test_replaced_source_cannot_publish_mixed_snapshot(self):
        self.publish()
        self.select(key("A"), key("B"))
        old = self.output.read_bytes()

        def replace_source(_):
            self.source.write_text(json.dumps([item("X", "updated")]))
            return b"received"

        self.download.side_effect = replace_source
        self.watch.tick()
        self.assertEqual(self.download.call_count, 1)
        self.assertEqual(self.output.read_bytes(), old)
        self.watch.tick()
        self.assertEqual(self.digests(), [None])

    def test_corrupt_budget_fails_closed_and_no_private_values_are_logged(self):
        self.publish()
        self.select(key("A"))
        self.watch.tick()
        state = self.output.parent / "photo-attempts.json"
        self.assertNotIn("https", state.read_text())
        state.write_text("SECRET")
        self.select(key("B"))
        restarted = self.make_watch()
        restarted.tick()
        with self.assertRaises((ValueError, photos.StateError)):
            restarted.tick()
        self.assertEqual(self.download.call_count, 1)

    def test_watch_requires_dedicated_selection_and_rejects_refresh(self):
        for args in ([], ["--selection", str(self.selection), "--refresh"]):
            with patch("sys.argv", ["photos", "--watch", *args]), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    photos.main()
        for selection in (self.source, self.output):
            with self.assertRaises(ValueError):
                photos.PhotoWatch(self.source, self.output, selection).tick()
        self.download.assert_not_called()

    def test_cli_zero_budget_watch_works_without_pillow(self):
        self.source.write_text(json.dumps(self.rows))
        self.select(key("A"))
        argv = ["photos", "--watch", "--input", str(self.source), "--selection", str(self.selection),
                "--output", str(self.output), "--max-downloads", "0"]
        with (patch("sys.argv", argv), patch("time.sleep", side_effect=KeyboardInterrupt),
              patch.object(photos, "find_spec", return_value=None),
              redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO())):
            self.assertEqual(photos.main(), 130)
        self.assertEqual(self.digests(), [None] * 3)
        self.download.assert_not_called()
