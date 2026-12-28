import io
import json
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from collectors import daily_police_items as daily
from collectors import police_items


class DailyPoliceItemTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.snapshot = self.directory / "police_items.json"
        self.state = self.directory / "police_items.last-success.json"
        self.now = datetime(2026, 9, 1, 23, 59, 58, tzinfo=timezone(timedelta(hours=9)))
        self.output = io.StringIO()
        row = ET.fromstring(
            "<item><atcId>P1</atcId><fdSn>1</fdSn><fdPrdtNm>지갑</fdPrdtNm></item>"
        )
        self.page = ([row], 1)
        self.fetch = self.start_patch(patch.object(police_items, "fetch_page", return_value=self.page))
        self.sleep = self.start_patch(patch("time.sleep", side_effect=KeyboardInterrupt))
        self.start_patch(patch("urllib.request.urlopen", side_effect=AssertionError("offline only")))
        self.start_patch(patch.object(police_items, "_today", side_effect=lambda: self.now.date()))
        self.start_patch(patch.object(daily, "_now", side_effect=lambda: self.now))
        self.start_patch(patch.object(daily, "ENV_PATH", self.directory / ".env"))

    def start_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def run_daily(self, *args, key="TEST_ONLY_KEY"):
        with (
            patch.dict(os.environ, {"DATA_GO_KR_PORTAL_KEY": key}),
            patch("sys.argv", ["daily", "--output-dir", str(self.directory), *args]),
            redirect_stdout(self.output),
            redirect_stderr(self.output),
        ):
            return daily.main()

    def test_completed_days_only_restart_and_overlap(self):
        self.assertEqual(self.run_daily("--once"), 0)
        self.fetch.assert_called_once_with("TEST_ONLY_KEY", "20260802", "20260831", 1, 100)
        self.assertEqual(json.loads(self.snapshot.read_text())[0]["source_id"], "P1-1")
        state = json.loads(self.state.read_text())
        self.assertEqual(state["completed_at"], self.now.isoformat())
        self.assertEqual(state["end"], "2026-08-31")
        self.assertEqual(self.run_daily("--once"), 0)
        self.assertEqual(self.fetch.call_count, 1)
        self.now += timedelta(days=1)
        self.assertEqual(self.run_daily("--once", "--days", "3", "--rows", "50"), 0)
        self.fetch.assert_called_with("TEST_ONLY_KEY", "20260830", "20260901", 1, 50)
        self.assertNotIn("TEST_ONLY_KEY", self.state.read_text() + self.output.getvalue())

    def test_resume_after_long_outage_includes_every_missing_day(self):
        self.assertEqual(self.run_daily("--once"), 0)
        self.now += timedelta(days=42)
        self.assertEqual(self.run_daily("--once"), 0)
        self.fetch.assert_called_with("TEST_ONLY_KEY", "20260901", "20261012", 1, 100)
        self.snapshot.unlink()
        self.assertEqual(self.run_daily("--once"), 0)
        self.fetch.assert_called_with("TEST_ONLY_KEY", "20260901", "20261012", 1, 100)

    def test_expanding_range_after_short_test_is_not_silently_skipped(self):
        self.assertEqual(self.run_daily("--once", "--days", "1"), 0)
        self.assertEqual(self.run_daily("--once"), 0)
        self.fetch.assert_called_with("TEST_ONLY_KEY", "20260802", "20260831", 1, 100)

    def test_removing_snapshot_recreates_it_even_on_same_day(self):
        self.assertEqual(self.run_daily("--once"), 0)
        self.snapshot.unlink()
        self.assertEqual(self.run_daily("--once"), 0)
        self.assertTrue(self.snapshot.is_file())
        self.assertEqual(self.fetch.call_count, 2)

    def test_manually_replaced_snapshot_does_not_reuse_previous_success(self):
        self.assertEqual(self.run_daily("--once"), 0)
        self.snapshot.write_text("[]", encoding="utf-8")
        self.assertEqual(self.run_daily("--once"), 0)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(json.loads(self.snapshot.read_text())[0]["atc_id"], "P1")

    def test_interrupt_once_reports_cancellation_without_publishing(self):
        self.fetch.side_effect = KeyboardInterrupt
        self.assertEqual(self.run_daily("--once"), 130)
        self.assertFalse(self.state.exists())
        self.assertFalse(self.snapshot.exists())
        self.sleep.assert_not_called()

    def test_interrupted_fetch_leaves_previous_files_and_can_restart(self):
        self.assertEqual(self.run_daily("--once"), 0)
        previous = self.state.read_bytes(), self.snapshot.read_bytes()
        self.now += timedelta(days=1)
        self.fetch.side_effect = KeyboardInterrupt
        self.assertEqual(self.run_daily(), 130)
        self.assertEqual((self.state.read_bytes(), self.snapshot.read_bytes()), previous)
        self.fetch.side_effect = None
        self.assertEqual(self.run_daily("--once"), 0)
        self.assertEqual(json.loads(self.state.read_text())["end"], "2026-09-01")

    def test_state_write_failure_keeps_previous_success_and_allows_retry(self):
        self.assertEqual(self.run_daily("--once"), 0)
        previous = self.state.read_bytes()
        self.now += timedelta(days=1)
        replace = Path.replace

        def deny_state(source, target):
            if target == self.state:
                raise PermissionError("PRIVATE_PATH")
            return replace(source, target)

        with patch.object(Path, "replace", deny_state):
            self.assertEqual(self.run_daily("--once"), 1)
        self.assertNotIn("PRIVATE_PATH", self.output.getvalue())
        self.assertEqual(self.state.read_bytes(), previous)
        self.assertEqual(self.run_daily("--once"), 0)
        self.assertEqual(self.fetch.call_count, 3)

    def test_unwritable_directory_does_not_fetch(self):
        with patch.object(Path, "mkdir", side_effect=PermissionError("PRIVATE_PATH")):
            self.assertEqual(self.run_daily("--once"), 1)
        self.assertNotIn("PRIVATE_PATH", self.output.getvalue())
        self.fetch.assert_not_called()

    def test_keep_success_and_snapshot_on_failure_then_retry_missing_days(self):
        self.assertEqual(self.run_daily("--once"), 0)
        previous = self.state.read_bytes(), self.snapshot.read_bytes()
        self.now += timedelta(days=1)
        self.fetch.side_effect = police_items.CollectionError("수신 실패")
        self.assertEqual(self.run_daily("--once"), 1)
        self.assertEqual((self.state.read_bytes(), self.snapshot.read_bytes()), previous)
        self.fetch.side_effect = None
        self.now += timedelta(days=1)
        self.assertEqual(self.run_daily("--once", "--days", "1"), 0)
        self.fetch.assert_called_with("TEST_ONLY_KEY", "20260901", "20260902", 1, 100)

    def test_new_korean_day_starts_next_run_and_interrupt_releases_lock(self):
        def advance(seconds):
            if self.sleep.call_count > 1:
                raise KeyboardInterrupt
            self.assertEqual(seconds, 2)
            self.now += timedelta(seconds=seconds)

        self.sleep.side_effect = advance
        self.assertEqual(self.run_daily(), 130)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(json.loads(self.state.read_text())["end"], "2026-09-01")
        self.assertEqual(self.run_daily("--once"), 0)
        self.assertEqual(self.fetch.call_count, 2)

    def test_retry_is_bounded_and_never_advances_failed_range(self):
        self.now -= timedelta(hours=1)
        self.fetch.side_effect = police_items.CollectionError("수신 실패")
        self.sleep.side_effect = None
        self.assertEqual(self.run_daily(), 1)
        self.assertEqual(self.fetch.call_count, 2)
        self.sleep.assert_called_once_with(900)
        self.assertFalse(self.state.exists())

    def test_missing_key_or_duplicate_process_does_not_fetch(self):
        self.assertEqual(self.run_daily("--once", key=""), 2)
        with daily.exclusive_run(self.directory):
            self.assertEqual(self.run_daily("--once"), 1)
        self.fetch.assert_not_called()
        self.assertFalse(self.state.exists())

    def test_corrupt_success_record_is_not_silently_reset(self):
        self.state.write_text("not-json")
        self.assertEqual(self.run_daily(), 1)
        self.fetch.assert_not_called()
        self.sleep.assert_not_called()
        self.assertEqual(self.state.read_text(), "not-json")


if __name__ == "__main__":
    unittest.main()
