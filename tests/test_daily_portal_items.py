import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from collectors import daily_police_items as daily
from collectors import police_items


def item(code="A", sequence="1", name="지갑", extra=""):
    return (
        f"<item><atcId>{code}</atcId><fdSn>{sequence}</fdSn>"
        f"<fdPrdtNm>{name}</fdPrdtNm>{extra}</item>"
    )


def page(total, *items):
    return (
        "<response><header><resultCode>00</resultCode></header>"
        f"<body><items>{''.join(items)}</items><totalCount>{total}</totalCount>"
        "</body></response>"
    ).encode()


class DailyPortalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.snapshot = self.directory / "police_items.json"
        self.state = self.directory / "police_items.last-success.json"
        self.now = datetime(2026, 9, 1, 10, tzinfo=daily.KST)
        self.output = io.StringIO()

    def run_daily(self, responses, include=True):
        args = ["daily", "--once", "--output-dir", str(self.directory), "--days", "3", "--rows", "2"]
        if include:
            args.append("--include-portal")
        with (
            patch.dict(os.environ, {"DATA_GO_KR_PORTAL_KEY": "TEST%2BKEY"}),
            patch("sys.argv", args),
            patch.object(daily, "ENV_PATH", self.directory / ".env"),
            patch.object(daily, "_now", side_effect=lambda: self.now),
            patch.object(police_items, "_today", side_effect=lambda: self.now.date()),
            patch("urllib.request.urlopen") as self.urlopen,
            patch("time.sleep"),
            redirect_stdout(self.output),
            redirect_stderr(self.output),
        ):
            self.urlopen.side_effect = [
                io.BytesIO(response) if isinstance(response, bytes) else response for response in responses
            ]
            return daily.main()

    def test_both_sources_all_pages_and_masks_keep_distinct_identifiers(self):
        responses = [
            page(3, item("A"), item("B")),
            page(3, item("C")),
            page(5, item("A", "001"), item("D", extra="<fdYmd>20260229</fdYmd>")),
            page(5, item("E", "0"), item("F", extra="<source>PORTAL_INSTITUTION</source>")),
            page(5, item("A", name="카드 010-1234-5678", extra="<fdSbjt>번호 1234567</fdSbjt>")),
        ]
        self.assertEqual(self.run_daily(responses), 0)
        self.assertEqual(self.urlopen.call_count, 5)
        paths = ["getLosfundInfoAccToClAreaPd"] * 2 + ["getPtLosfundInfoAccToClAreaPd"] * 3
        for call, path, number in zip(self.urlopen.call_args_list, paths, (1, 2, 1, 2, 3)):
            url = urlsplit(call.args[0].full_url)
            self.assertEqual(url.hostname, "apis.data.go.kr")
            self.assertTrue(url.path.endswith("/" + path))
            self.assertEqual(parse_qs(url.query), {
                "serviceKey": ["TEST+KEY"], "START_YMD": ["20260829"], "END_YMD": ["20260831"],
                "pageNo": [str(number)], "numOfRows": ["2"],
            })
        rows = json.loads(self.snapshot.read_text(encoding="utf-8"))
        self.assertEqual([(row["source"], row["source_id"]) for row in rows], [
            ("POLICE", "A-1"), ("POLICE", "B-1"), ("POLICE", "C-1"),
            ("PORTAL_INSTITUTION", "A-1"), ("PORTAL_INSTITUTION", "F-1"),
        ])
        self.assertEqual(rows[3]["item_name"], "카드 [PHONE]")
        self.assertEqual(rows[3]["title"], "번호 [NUMBER]")
        self.assertNotIn("TEST", self.state.read_text() + self.output.getvalue())
        self.assertNotIn("010-1234", self.output.getvalue())
        self.assertEqual(self.run_daily([]), 0)
        self.urlopen.assert_not_called()

    def test_switching_modes_rebuilds_even_with_legacy_state_and_identical_empty_output(self):
        self.assertEqual(self.run_daily([page(0)], include=False), 0)
        state = json.loads(self.state.read_text())
        legacy = {key: state[key] for key in ("start", "end", "completed_at", "sha256")}
        self.state.write_text(json.dumps(legacy))
        self.assertEqual(self.run_daily([page(0), page(0)]), 0)
        self.assertEqual(self.urlopen.call_count, 2)
        self.assertEqual(self.run_daily([page(0)], include=False), 0)
        self.assertEqual(self.urlopen.call_count, 1)
        self.assertEqual(self.run_daily([page(0), page(1, item())]), 0)
        self.assertEqual(json.loads(self.snapshot.read_text())[0]["source"], "PORTAL_INSTITUTION")

    def test_backfills_portal_after_police_only_interval_and_reconstructs_lost_snapshot(self):
        self.assertEqual(self.run_daily([page(0), page(0)]), 0)
        self.now += timedelta(days=10)
        self.assertEqual(self.run_daily([page(0)], include=False), 0)
        self.now += timedelta(days=8)
        self.assertEqual(self.run_daily([page(0)], include=False), 0)
        for _ in range(2):
            self.assertEqual(self.run_daily([page(0), page(1, item())]), 0)
            self.assertEqual(self.urlopen.call_count, 2)
            for request in self.urlopen.call_args_list:
                params = parse_qs(urlsplit(request.args[0].full_url).query)
                self.assertEqual(params["START_YMD"], ["20260901"])
                self.assertEqual(params["END_YMD"], ["20260918"])
            self.snapshot.unlink()

    def test_portal_error_keeps_previous_success_and_does_not_publish_police_alone(self):
        self.assertEqual(self.run_daily([page(1, item("P")), page(1, item("T"))]), 0)
        previous = self.state.read_bytes(), self.snapshot.read_bytes()
        self.now += timedelta(days=1)
        full = page(4, item(), item("B"))
        for invalid in [
            [b"<error>PRIVATE</error>"], [page("")], [page(1)], [page(1, item(sequence=""))],
            [page(1, item(extra="<source>POLICE</source>"))],
            [full, full], [full, page(3, item("C"))],
            [page(0).replace(b"<body>", b"<body><pageNo>2</pageNo>")],
            [TimeoutError("PRIVATE")] * 3,
        ]:
            with self.subTest(response=invalid):
                self.assertEqual(self.run_daily([page(1, item("NEW")), *invalid]), 1)
                self.assertEqual((self.state.read_bytes(), self.snapshot.read_bytes()), previous)
        self.assertNotIn("PRIVATE", self.output.getvalue())
        self.assertEqual(self.run_daily([page(1, item("NEW")), KeyboardInterrupt]), 130)
        self.assertEqual((self.state.read_bytes(), self.snapshot.read_bytes()), previous)

    def test_invalid_source_history_cannot_skip_missing_data(self):
        self.assertEqual(self.run_daily([page(0), page(0)]), 0)
        valid = json.loads(self.state.read_text())
        for change in [
            {"include_portal": "true"}, {"portal_end": None},
            {"portal_end": "2026-09-01"}, {"portal_end": "2026-08-29"},
        ]:
            with self.subTest(change=change):
                self.state.write_text(json.dumps({**valid, **change}))
                self.assertEqual(self.run_daily([]), 1)
                self.urlopen.assert_not_called()

    def test_failed_marker_install_restores_previous_validated_snapshot(self):
        self.assertEqual(self.run_daily([page(1, item("P"))], include=False), 0)
        previous = self.state.read_bytes(), self.snapshot.read_bytes()
        replace = Path.replace

        def deny_state(source, target):
            if target == self.state:
                raise PermissionError("PRIVATE")
            return replace(source, target)

        with patch.object(Path, "replace", deny_state):
            self.assertEqual(self.run_daily([page(1, item("NEW")), page(0)]), 1)
        self.assertEqual((self.state.read_bytes(), self.snapshot.read_bytes()), previous)
        self.assertNotIn("PRIVATE", self.output.getvalue())


if __name__ == "__main__":
    unittest.main()
