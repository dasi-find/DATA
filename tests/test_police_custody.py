import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from collectors import police_custody as custody


def key(number="A", source="POLICE", sequence="1"):
    return {"source": source, "atc_id": number, "found_sequence": sequence}


def detail(status="반환", number="A", sequence="1", result="00"):
    return (f"<response><header><resultCode>{result}</resultCode></header><body><item>"
            f"<atcId>{number}</atcId><fdSn>{sequence}</fdSn><csteSteNm>{status}</csteSteNm>"
            "</item></body></response>").encode()


class PoliceCustodyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.selection = self.directory / "selected.json"
        self.output = self.directory / "ended.json"
        self.select(key())
        self.today = self.mock("_today", return_value=date(2026, 12, 29))
        self.connection = self.mock("HTTPSConnection")
        self.response = self.connection.return_value.getresponse.return_value
        self.response.status = 200
        self.response.headers = {}
        self.response.read.return_value = detail()

    def mock(self, name, **options):
        mocked = patch.object(custody, name, **options)
        self.addCleanup(mocked.stop)
        return mocked.start()

    def select(self, *rows):
        self.selection.write_text(json.dumps(rows))

    def collect(self, limit=30):
        return custody.collect("test%2Bkey%3D", self.selection, self.output, max_requests=limit)

    def test_separate_endpoints_canonical_keys_and_cumulative_output(self):
        portal = key(source="PORTAL_INSTITUTION")
        self.select(key(sequence="01"), portal, key(sequence="2"))
        self.response.read.side_effect = [detail("반환 완료"), detail("본인 인도", sequence="01"),
                                          detail("보관중", sequence="2"), detail("폐기", "B")]
        stats = self.collect()
        self.assertEqual((stats.attempts, stats.ended), (3, 2))
        self.assertEqual(json.loads(self.output.read_text())["custody_ended"], [key(), portal])
        for index, call in enumerate(self.connection.return_value.request.call_args_list):
            parts = urlsplit(call.args[1])
            self.assertEqual(parts.path, "/1320000/" + (
                "LosPtfundInfoInqireService/getPtLosfundDetailInfo" if index == 1
                else "LosfundInfoInqireService/getLosfundDetailInfo"))
            self.assertEqual(parse_qs(parts.query), {"ATC_ID": ["A"], "FD_SN": ["2" if index == 2 else "1"],
                                                     "serviceKey": ["test+key="]})
        self.assertEqual(self.connection.call_args.args, ("apis.data.go.kr",))
        self.today.return_value += timedelta(days=1)
        self.select(key(), key("B"))
        self.assertEqual(self.collect().attempts, 1)
        self.assertEqual(json.loads(self.output.read_text())["custody_ended"], [key(), portal, key("B")])
        self.select()
        self.collect()
        self.assertEqual(json.loads(self.output.read_text())["custody_ended"], [key(), portal, key("B")])

    def test_exact_ended_status_only(self):
        allowed = ["반환", "반환완료", "본인인도", "폐기", "국고 귀속", "양여", "보관 종료", "폐기완료", "국고귀속완료",
                   "본인인도완료", "양여완료", "반환종결"]
        other = ["반환예정", "보관중", "이관", "인계", "폐기 대기", "국고귀속예정", "반환불가", "", "999"]
        self.select(*(key(str(i)) for i in range(len(allowed + other))))
        self.response.read.side_effect = [detail(status, str(i)) for i, status in enumerate(allowed + other)]
        self.collect()
        self.assertEqual(json.loads(self.output.read_text())["custody_ended"], [key(str(i)) for i in range(len(allowed))])

    def test_malformed_error_ambiguous_and_mismatched_detail_never_end_custody(self):
        bad = [b"bad", detail(number="B"), detail(sequence="2"), detail(result="03"),
               detail().replace(b"<fdSn>1</fdSn>", b""), detail().replace(b"</item>", b"<fdSn>1</fdSn></item>"),
               detail().replace(b"</body>", b"<item/></body>"),
               detail().replace(b"</header>", b"<resultCode>01</resultCode></header>"),
               detail().replace(b"</header>", b"</header><header/>"),
               detail().replace(b"</body>", b"</body><body/>"),
               detail().replace(b"</body>", b"<totalCount>0</totalCount></body>"),
               detail().replace(b"</body>", b"<totalCount>2</totalCount></body>"),
               detail().replace(b"</body>", b"<totalCount>1</totalCount><totalCount>2</totalCount></body>"),
               detail().replace(b"</body>", b"<totalCount/></body>"),
               detail().replace(b"</body>", b"<other><item/></other></body>"),
               detail().replace(b"</body>", b"<csteSteNm>?</csteSteNm></body>"),
               detail().replace(b"</item>", b"<source>PORTAL_INSTITUTION</source></item>"),
               detail().replace(b"</item>", b"<csteSteNm>?</csteSteNm></item>")]
        for response in bad:
            with self.subTest(response=response):
                self.response.read.return_value = response
                self.assertEqual(self.collect().attempts, 1)
                self.assertEqual(json.loads(self.output.read_text())["custody_ended"], [])
                self.today.return_value += timedelta(days=1)

    def test_valid_count_one_with_nested_item(self):
        self.response.read.return_value = (detail().replace(b"<body>", b"<body><items>")
                                           .replace(b"</body>", b"</items><totalCount>1</totalCount></body>"))
        self.assertEqual(self.collect().ended, 1)

    def test_rechecks_oldest_even_with_more_new_candidates_than_daily_limit(self):
        checked = []

        def kept(_, identity):
            checked.append(identity[1])
            return detail("보관중", identity[1])

        with patch.object(custody, "_download", side_effect=kept):
            self.collect()
            self.today.return_value += timedelta(days=1)
            self.select(key("B"))
            self.collect()
            self.today.return_value += timedelta(days=31)
            new = [key(f"NEW{i}") for i in range(40)]
            self.select(*new, key("B"), key())
            checked.clear()
            self.assertEqual(self.collect().attempts, 30)
            self.assertEqual(checked[:4], ["NEW0", "A", "NEW1", "B"])
            self.assertEqual(len(set(checked)), 30)

    def test_daily_limit_of_one_alternates_new_and_rechecks(self):
        self.response.read.side_effect = [detail("보관중"), detail("보관중", "B"), detail("반환", "A")]
        self.collect(limit=1)
        self.today.return_value += timedelta(days=1)
        self.select(key("B"), key())
        self.assertEqual(self.collect(limit=1).failed, 0)
        self.today.return_value += timedelta(days=1)
        self.select(key("C"), key("B"), key())
        self.assertEqual(self.collect(limit=1).ended, 1)
        self.assertEqual(json.loads(self.output.read_text()), {"custody_ended": [key()]})

    def test_watch_waits_for_invalid_selection_replacement_before_any_request(self):
        self.selection.write_text("INVALID_PRIVATE_VALUE")
        argv = ["custody", "--selection", str(self.selection), "--output", str(self.output), "--watch"]
        messages = io.StringIO()

        def replace(_):
            if wait.call_count >= 2:
                raise KeyboardInterrupt
            self.connection.assert_not_called()
            self.select(key())

        with (patch("sys.argv", argv), patch.object(custody, "load_env_file"),
              patch.dict(os.environ, {"DATA_GO_KR_PORTAL_KEY": "TEST"}),
              patch.object(custody.time, "sleep", side_effect=replace) as wait,
              redirect_stdout(messages), redirect_stderr(messages)):
            self.assertEqual(custody.main(), 130)
            self.assertEqual(wait.call_count, 2)
        self.connection.assert_called_once()
        self.assertNotIn("INVALID_PRIVATE_VALUE", messages.getvalue())
        self.assertEqual(json.loads(self.output.read_text()), {"custody_ended": [key()]})

    def test_failure_and_interruption_count_across_restarts_and_next_day_prioritizes_new(self):
        self.select(key(), key("B"), key("C"))
        self.response.read.side_effect = [TimeoutError("SECRET"), KeyboardInterrupt, detail("양여", "C")]
        with self.assertRaises(KeyboardInterrupt):
            self.collect(limit=2)
        self.assertEqual(self.collect(limit=2).attempts, 0)
        self.today.return_value += timedelta(days=1)
        self.assertEqual(self.collect(limit=1).ended, 1)
        self.assertEqual(json.loads(self.output.read_text())["custody_ended"], [key("C")])
        self.assertNotIn("SECRET", (self.directory / "custody-attempts.json").read_text())

    def test_interruption_keeps_confirmed_keys_and_duplicate_retry_spends_no_budget(self):
        self.select(key(), key("B"))
        self.response.read.side_effect = [detail(), KeyboardInterrupt()]
        with self.assertRaises(KeyboardInterrupt):
            self.collect()
        self.assertEqual(json.loads(self.output.read_text()), {"custody_ended": [key()]})
        self.assertEqual(self.collect().attempts, 0)

    def test_output_replaced_during_request_must_not_be_overwritten(self):
        def replace(_):
            self.output.write_text("another file")
            return detail()

        self.response.read.side_effect = replace
        with self.assertRaises(ValueError):
            self.collect()
        self.assertEqual(self.output.read_text(), "another file")

    def test_malformed_selection_never_contacts_api_or_changes_endings(self):
        existing = {"custody_ended": [key("B")]}
        self.output.write_text(json.dumps(existing))
        for invalid in (existing, [dict(key(), name="extra")], [key(), key(sequence="01")],
                        [key(sequence="0")], [key(source="OTHER")]):
            self.selection.write_text(json.dumps(invalid))
            with self.assertRaises(ValueError):
                self.collect()
        self.connection.assert_not_called()
        self.assertEqual(json.loads(self.output.read_text()), existing)

    def test_stale_missing_changed_or_future_selection_and_zero_budget(self):
        self.collect(limit=0)
        for modified in (time.time() - 181, time.time() + 100):
            os.utime(self.selection, (modified, modified))
            self.collect()
        self.selection.unlink()
        self.collect()
        self.connection.assert_not_called()
        self.select(key(), key("B"))

        def replace_selection(_):
            self.select()
            return detail()

        self.response.read.side_effect = replace_selection
        self.assertEqual(self.collect().attempts, 1)
        self.assertEqual(json.loads(self.output.read_text())["custody_ended"], [key()])

    def test_no_overwrite_on_wrong_files_invalid_output_or_corrupt_budget(self):
        for invalid in ("{}", "[{}]", json.dumps([key()]), json.dumps({"custody_ended": [], "other": 0}),
                        json.dumps({"custody_ended": [dict(key(), name="private")]}),
                        json.dumps({"custody_ended": [key(), key(sequence="01")]}),
                        '{"custody_ended":[],"custody_ended":[]}'):
            self.output.write_text(invalid)
            with self.assertRaises(ValueError):
                self.collect()
            self.assertEqual(self.output.read_text(), invalid)
        self.output.unlink()
        for output in (self.selection, self.directory / "custody-attempts.json", self.directory / "not-json"):
            with self.assertRaises(ValueError):
                custody.collect("key", self.selection, output)
        self.output.symlink_to(self.selection)
        with self.assertRaises(ValueError):
            self.collect()
        self.output.unlink()
        (self.directory / "custody-attempts.json").write_text("corrupted")
        with self.assertRaises(ValueError):
            self.collect()
        self.connection.assert_not_called()

    def test_redirect_error_empty_key_and_private_values(self):
        self.response.status = 302
        self.response.headers = {"Location": "https://example.org/SECRET"}
        messages = io.StringIO()
        argv = ["custody", "--selection", str(self.selection), "--output", str(self.output)]
        with (patch("sys.argv", argv), patch.object(custody, "load_env_file"),
              patch.dict(os.environ, {"DATA_GO_KR_PORTAL_KEY": ""}), redirect_stdout(messages),
              redirect_stderr(messages)):
            self.assertEqual(custody.main(), 2)
            self.connection.assert_not_called()
            os.environ["DATA_GO_KR_PORTAL_KEY"] = "SECRET"
            custody.main()
        self.connection.assert_called_once()
        self.response.read.assert_not_called()
        self.assertNotIn("SECRET", messages.getvalue())
        self.assertEqual(json.loads(self.output.read_text())["custody_ended"], [])

    def test_watch_zero_budget_needs_no_key_and_positive_budget_honors_limit(self):
        argv = ["custody", "--selection", str(self.selection), "--output", str(self.output),
                "--max-requests", "0", "--watch"]
        self.select(key(), key("B"))
        with (patch("sys.argv", argv), patch.object(custody, "load_env_file"),
              patch.dict(os.environ, {"DATA_GO_KR_PORTAL_KEY": ""}),
              patch.object(custody.time, "sleep", side_effect=[KeyboardInterrupt, None, KeyboardInterrupt]) as wait,
              redirect_stdout(io.StringIO())):
            self.assertEqual(custody.main(), 130)
            self.connection.assert_not_called()
            self.assertEqual(json.loads(self.output.read_text()), {"custody_ended": []})
            os.environ["DATA_GO_KR_PORTAL_KEY"] = "TEST"
            argv[-2] = "1"
            self.assertEqual(custody.main(), 130)
            self.connection.assert_called_once()
            wait.assert_called_with(60)
            self.assertEqual(json.loads(self.output.read_text()), {"custody_ended": [key()]})
