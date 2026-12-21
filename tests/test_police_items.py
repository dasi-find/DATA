import io
import json
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from collectors import police_items as collector
from collectors.portal_institution import FoundItem


def item(code="A01", sequence="1", name="남색 지갑", found="20260801", extra=""):
    return (
        f"<item><atcId>{code}</atcId><fdSn>{sequence}</fdSn>"
        f"<fdPrdtNm>{name}</fdPrdtNm><fdYmd>{found}</fdYmd>{extra}</item>"
    )


def page(total, *items):
    return (
        f"<response><header><resultCode>00</resultCode></header>"
        f"<body><items>{''.join(items)}</items><totalCount>{total}</totalCount>"
        "</body></response>"
    ).encode()


class PoliceItemTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.snapshot = self.directory / "police_items.json"
        self.snapshot.write_text("old", encoding="utf-8")

    def run_collector(self, responses, *args, key="abc%2Fdef%3D"):
        self.output = io.StringIO()
        with (
            patch.dict(os.environ, {"DATA_GO_KR_PORTAL_KEY": key}),
            patch.object(collector, "ENV_PATH", self.directory / ".env"),
            patch.object(collector, "_today", return_value=date(2026, 9, 1)),
            patch("sys.argv", ["collect", "--output-dir", str(self.directory), "--end", "20260830", *args]),
            patch("urllib.request.urlopen") as urlopen,
            patch("time.sleep"),
            redirect_stdout(self.output),
            redirect_stderr(self.output),
        ):
            self.urlopen = urlopen
            urlopen.side_effect = [
                io.BytesIO(body) if isinstance(body, bytes) else body for body in responses
            ]
            return collector.main()

    def test_all_pages_nationwide_and_last_duplicate_wins(self):
        responses = [
            page(3, item("000a", "01"), item("000A", extra="<depPlace>테스트역</depPlace>")),
            page(3, item("000a", name="지갑 1234567", extra="<clrNm>검정</clrNm>")),
        ]
        self.assertEqual(self.run_collector(responses, "--rows", "2"), 0)
        self.assertEqual(self.urlopen.call_count, 2)
        for number, call in enumerate(self.urlopen.call_args_list, start=1):
            request = urlsplit(call.args[0].full_url)
            self.assertEqual(request.hostname, "apis.data.go.kr")
            self.assertTrue(request.path.endswith("/getLosfundInfoAccToClAreaPd"))
            self.assertEqual(parse_qs(request.query), {
                "serviceKey": ["abc/def="], "START_YMD": ["20260801"], "END_YMD": ["20260830"],
                "pageNo": [str(number)], "numOfRows": ["2"],
            })
            self.assertGreater(call.kwargs["timeout"], 0)
        saved = json.loads(self.snapshot.read_text(encoding="utf-8"))
        self.assertEqual(len(saved), 2)
        self.assertEqual(set(saved[0]), set(FoundItem.__dataclass_fields__))
        self.assertEqual(saved[0]["source"], "POLICE")
        self.assertEqual(saved[0]["source_id"], "000a-1")
        self.assertEqual(saved[0]["found_sequence"], "1")
        self.assertEqual(saved[0]["found_date"], "2026-08-01")
        self.assertEqual(saved[0]["color"], "검정")
        self.assertEqual(saved[0]["item_name"], "지갑 [NUMBER]")
        self.assertEqual([record["storage_place"] for record in saved], ["", "테스트역"])
        self.assertNotIn("지갑", self.output.getvalue())
        self.assertNotIn("abc", self.output.getvalue())

    def test_invalid_rows_are_skipped_without_miscounting_pages(self):
        self.assertEqual(self.run_collector([
            page(3, item(code=""), item(sequence="")),
            page(3, item(found="")),
        ], "--rows", "2"), 0)
        saved = json.loads(self.snapshot.read_text(encoding="utf-8"))
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["found_date"], "")

    def test_repeated_full_page_preserves_previous_snapshot(self):
        repeated = page(4, item("A"), item("B"))
        self.assertEqual(self.run_collector([repeated, repeated], "--rows", "2"), 1)
        self.assertEqual(self.snapshot.read_text(), "old")

    def test_in_page_duplicate_and_complete_final_page(self):
        responses = [
            page(4, item("A", "01"), item("A", "1", name="파란 지갑")),
            page(4, item("B"), item("C")),
        ]
        self.assertEqual(self.run_collector(responses, "--rows", "2"), 0)
        saved = json.loads(self.snapshot.read_text(encoding="utf-8"))
        self.assertEqual([record["atc_id"] for record in saved], ["A", "B", "C"])
        self.assertEqual(saved[0]["item_name"], "파란 지갑")

    def test_only_today_is_retried_and_unstable_rows_are_discarded(self):
        responses = [
            page(1, item("HISTORY")),
            page(2, item("UNSTABLE")), page(3, item("B")),
            page(2, item("A")), page(2, item("B")),
        ]
        self.assertEqual(self.run_collector(responses, "--end", "20260901", "--rows", "1"), 0)
        params = [parse_qs(urlsplit(call.args[0].full_url).query) for call in self.urlopen.call_args_list]
        self.assertEqual(params[0]["START_YMD"], ["20260803"])
        self.assertEqual(params[0]["END_YMD"], ["20260831"])
        self.assertTrue(all(p["START_YMD"] == p["END_YMD"] == ["20260901"] for p in params[1:]))
        self.assertEqual([p["pageNo"][0] for p in params], ["1", "1", "2", "1", "2"])
        saved = json.loads(self.snapshot.read_text(encoding="utf-8"))
        self.assertEqual([record["atc_id"] for record in saved], ["HISTORY", "A", "B"])

    def test_unstable_today_after_retry_does_not_publish_history_alone(self):
        responses = [page(1, item("HISTORY"))] + [page(2, item("A")), page(3, item("B"))] * 2
        self.assertEqual(self.run_collector(responses, "--end", "20260901", "--rows", "1"), 1)
        self.assertEqual(self.urlopen.call_count, 5)
        self.assertEqual(self.snapshot.read_text(), "old")

    def test_invalid_identity_name_date_and_source(self):
        for row in [
            item(code=" "), item(code="A 12"), item(code="A" * 101), item(code="A\x7f"),
            item(sequence="0"), item(sequence="-1"), item(sequence="A"), item(sequence="2147483648"),
            item(name=" "), item(name="👜" * 101), item(found="20260229"), item(found="2026120"),
            item(found="09991231"), item(extra="<source>PORTAL_INSTITUTION</source>"),
        ]:
            with self.subTest(row=row):
                self.assertIsNone(collector.normalize_item(ET.fromstring(row)))

    def test_long_optional_fields_are_empty(self):
        row = item(found="2026-08-01", extra=(
            f"<prdtClNm>{'가' * 101}</prdtClNm><depPlace>{'가' * 201}</depPlace>"
            f"<fdFilePathImg>{'x' * 2049}</fdFilePathImg>"
        ))
        saved = collector.normalize_item(ET.fromstring(row))
        self.assertEqual(saved.found_date, "2026-08-01")
        self.assertEqual((saved.category, saved.storage_place, saved.image_url), ("", "", ""))
        self.assertFalse(saved.has_real_image)

    def test_invalid_page_never_overwrites_snapshot(self):
        for response in [
            b"<not-xml", b"<response><resultCode>fail</resultCode></response>",
            b"<response><totalCount>0</totalCount></response>",
            page(""), page(-1), page(2), page(3, item("B")), page(2, item("B"), item("C")),
            page(2, item("B")).replace(b"<body>", b"<body><pageNo>1</pageNo>"),
        ]:
            with self.subTest(response=response):
                self.assertEqual(self.run_collector([page(2, item()), response], "--rows", "1"), 1)
                self.assertEqual(self.snapshot.read_text(), "old")

    def test_explicit_page_cap_uses_a_separate_file(self):
        self.assertEqual(self.run_collector([page(2, item())], "--rows", "1", "--pages", "1"), 0)
        self.assertEqual(self.snapshot.read_text(), "old")
        self.assertTrue((self.directory / "police_items_sample.json").is_file())

    def test_no_valid_rows_and_failed_write_preserve_previous_snapshot(self):
        self.assertEqual(self.run_collector([page(1, item(code=""))]), 1)
        with patch("json.dump", side_effect=OSError("no space")):
            self.assertEqual(self.run_collector([page(1, item())]), 1)
        self.assertEqual(self.snapshot.read_text(), "old")
        self.assertEqual(list(self.directory.iterdir()), [self.snapshot])

    def test_retries_are_bounded_and_errors_are_redacted(self):
        self.assertEqual(self.run_collector([TimeoutError("SECRET")] * 3), 1)
        self.assertEqual(self.urlopen.call_count, 3)
        self.assertNotIn("SECRET", self.output.getvalue())
        self.assertEqual(self.snapshot.read_text(), "old")
        failure = HTTPError("https://example.org?serviceKey=SECRET", 403, "SECRET", {}, io.BytesIO())
        self.assertEqual(self.run_collector([failure]), 1)
        self.assertEqual(self.urlopen.call_count, 1)
        self.assertNotIn("SECRET", self.output.getvalue())
        self.assertEqual(self.run_collector([TimeoutError(), page(0)]), 0)
        self.assertEqual(json.loads(self.snapshot.read_text()), [])

    def test_missing_key_never_calls_api(self):
        self.assertEqual(self.run_collector([], key=""), 2)
        self.urlopen.assert_not_called()
        self.assertEqual(self.snapshot.read_text(), "old")


if __name__ == "__main__":
    unittest.main()
