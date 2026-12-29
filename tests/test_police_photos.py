import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from collectors import police_photos as photos

try:
    from PIL import Image
except ImportError:
    Image = None


BASE = "https://minwon24.police.go.kr/lostnfs/images/uploadImg/"


def item(key, filename="wallet.jpg", source="POLICE"):
    return dict(source=source, atc_id=key, found_sequence="1", item_name="검정 지갑",
                image_url=BASE + filename, has_real_image=True)


class DownloadTests(unittest.TestCase):
    def test_url_policy_rejects_unsafe_or_placeholder_before_network(self):
        for url in (
            "http://minwon24.police.go.kr/a.jpg", "https://127.0.0.1/test.jpg",
            "https://minwon24.police.go.kr.evil.example/a.jpg",
            "https://x@minwon24.police.go.kr/a.jpg", "https://minwon24.police.go.kr:80/a.jpg",
            BASE + "img02_no_img.jpg", BASE + "abc.jpg?serviceKey=private",
            BASE + "x.svg", BASE + "%2e%2e/x.jpg", BASE + "../x.jpg",
            BASE + "x\n.jpg", BASE + "x.jpg#secret", BASE + "x\\y.jpg",
        ):
            with self.subTest(url=url), patch.object(photos, "HTTPSConnection") as connection:
                with self.assertRaises(ValueError):
                    photos._download(url)
                connection.assert_not_called()

    def test_https_image_only_with_bounded_read_and_no_redirect(self):
        with patch.object(photos, "HTTPSConnection") as connection:
            call = connection.return_value
            response = call.getresponse.return_value
            response.status = 200
            response.headers = {"Content-Type": "image/jpeg", "Content-Length": "3"}
            response.read.return_value = b"123"
            self.assertEqual(photos._download(BASE + "file.jpg"), b"123")
            self.assertEqual(connection.call_args.args, ("minwon24.police.go.kr",))
            self.assertGreater(connection.call_args.kwargs["timeout"], 0)
            self.assertEqual(call.request.call_args.args, ("GET", "/lostnfs/images/uploadImg/file.jpg"))
            response.read.assert_called_once_with(photos.MAX_INPUT + 1)
            call.close.assert_called_once()

            for status, header in (
                (302, {"Location": "https://example.org/file.jpg"}),
                (404, {}), (200, {"Content-Type": "text/html"}),
                (200, {"Content-Length": str(photos.MAX_INPUT + 1)}),
                (200, {"Content-Length": "4"}), (200, {"Content-Encoding": "gzip"}),
            ):
                with self.subTest(header=header):
                    connection.reset_mock()
                    response.status = status
                    response.headers = {"Content-Type": "image/jpeg", **header}
                    with self.assertRaises(ValueError):
                        photos._download(BASE + "file.jpg")
                    self.assertEqual(connection.call_count, 1)
                    call.request.assert_called_once()
                    call.close.assert_called_once()


@unittest.skipIf(Image is None, "사진 처리에는 requirements-photos.txt가 필요합니다.")
class PhotoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.source = self.directory / "police_items.json"
        self.output = self.directory / "photos" / "police_items.json"
        self.images = self.output.parent / "images"
        self.selection = self.directory / "selected.json"
        raw = io.BytesIO()
        image = Image.new("RGB", (1536, 1024), color="navy")
        tags = image.getexif()
        tags[270] = "do not keep"
        tags[274] = 6
        image.save(raw, format="JPEG", exif=tags)
        self.photo = raw.getvalue()
        mock = patch.object(photos, "_download", return_value=self.photo)
        self.download = mock.start()
        self.addCleanup(mock.stop)

    def run_step(self, rows, **options):
        content = json.dumps(rows)
        self.source.write_text(content, encoding="utf-8")
        photos.collect(self.source, self.output, **options)
        self.assertEqual(self.source.read_text(encoding="utf-8"), content)
        return json.loads(self.output.read_text(encoding="utf-8"))

    def test_two_sources_keep_rows_reuse_file_and_remove_metadata_after_rotation(self):
        rows = [item("a"), item("a", source="PORTAL_INSTITUTION"), item("b", "other.jpg")]
        saved = self.run_step(rows)
        self.assertEqual(self.download.call_count, 2)
        self.assertEqual([r["source"] for r in saved], [r["source"] for r in rows])
        self.assertEqual(len(list(self.images.glob("*.jpg"))), 1)
        digest = saved[0]["image_sha256"]
        self.assertRegex(digest, "^[a-f0-9]{64}$")
        self.assertEqual({r["image_sha256"] for r in saved}, {digest})
        path = self.images / (digest + ".jpg")
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
        self.assertLessEqual(path.stat().st_size, 256 * 1024)
        with Image.open(path) as image:
            self.assertEqual(image.format, "JPEG")
            self.assertEqual(image.size, (512, 768))
            self.assertFalse(image.getexif())
        self.download.reset_mock()
        self.assertEqual(self.run_step(rows, max_downloads=0), saved)
        self.assertEqual(self.run_step(rows), saved)
        self.download.assert_not_called()
        path.write_bytes(b"corrupted")
        self.assertEqual(self.run_step(rows)[0], saved[0])
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)

    def test_strict_selection_and_cap_apply_to_new_requests_only(self):
        rows = [item("a"), item("a", "other.jpg", "PORTAL_INSTITUTION"), item("b", "third.jpg")]
        self.selection.write_text(json.dumps(rows[1:]))
        saved = self.run_step(rows, selection=self.selection, max_downloads=1)
        self.download.assert_called_once_with(BASE + "other.jpg")
        self.assertEqual([bool(r["image_sha256"]) for r in saved], [False, True, False])
        self.download.reset_mock()
        saved = self.run_step(rows, max_downloads=1)
        self.download.assert_called_once_with(BASE + "wallet.jpg")
        self.assertEqual([bool(r["image_sha256"]) for r in saved], [True, True, False])
        self.selection.write_text("[]")
        self.assertEqual(self.run_step(rows, selection=self.selection), saved)

    def test_unusable_url_or_untrusted_digest_cannot_attach_photo(self):
        rows = [item("missing", "no_img.jpg"), dict(item("false"), has_real_image=False),
                dict(item("foreign"), image_url="https://example.org/file.jpg"),
                dict(item("spoof"), image_sha256="a" * 64, image_url="")]
        saved = self.run_step(rows)
        self.assertTrue(all(r["image_sha256"] is None for r in saved))
        self.download.assert_not_called()

    def test_refresh_failure_keeps_verified_photo_only_for_unchanged_url(self):
        original = self.run_step([item("a")])
        self.download.side_effect = TimeoutError("serviceKey=SECRET")
        self.assertEqual(self.run_step([item("a")], refresh=True), original)
        self.assertIsNone(self.run_step([item("a", "new.jpg")])[0]["image_sha256"])
        self.assertIsNone(self.run_step([item("a", "no_img.jpg")])[0]["image_sha256"])

    def test_failures_and_duplicates_consume_bounded_attempts_without_content_logging(self):
        rows = [item("a"), item("b"), item("c", "bad.png"), item("d", "last.jpg")]
        self.source.write_text(json.dumps(rows))
        self.download.side_effect = [TimeoutError("serviceKey=SECRET"), b"<html>SECRET", self.photo]
        output = io.StringIO()
        with (patch("sys.argv", ["photos", "--input", str(self.source), "--output", str(self.output),
                                "--max-downloads", "2"]), redirect_stderr(output), redirect_stdout(output)):
            self.assertEqual(photos.main(), 0)
        self.assertEqual(self.download.call_count, 2)
        self.assertNotIn("SECRET", output.getvalue())
        self.assertNotIn("wallet.jpg", output.getvalue())
        saved = json.loads(self.output.read_text())
        self.assertTrue(all(r["image_sha256"] is None for r in saved))

    def test_invalid_input_and_storage_failure_leave_last_snapshot_intact(self):
        self.run_step([item("a")])
        current = self.output.read_bytes()
        self.download.reset_mock()
        for bad in (
            None, {}, [item("a"), item("a")], [item("a"), {}], [item("a", source="bad")],
            [dict(item("a"), found_date="2026-02-30")], [dict(item("a"), item_name="👜" * 101)],
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.run_step(bad)
        self.download.assert_not_called()
        with self.assertRaises(ValueError):
            photos.collect(self.source, self.source)
        with patch("pathlib.Path.replace", side_effect=OSError("Disk full")), self.assertRaises(OSError):
            self.run_step([item("new", "new.jpg")])
        self.assertEqual(self.output.read_bytes(), current)

    def test_replaced_photo_gets_a_new_hash_without_removing_previous_file(self):
        old = self.run_step([item("a")])[0]["image_sha256"]
        raw = io.BytesIO()
        Image.new("RGB", (80, 60), "red").save(raw, "PNG")
        self.download.return_value = raw.getvalue()
        new = self.run_step([item("a")], refresh=True)[0]["image_sha256"]
        self.assertNotEqual(old, new)
        for digest in (old, new):
            self.assertTrue((self.images / (digest + ".jpg")).is_file())

    def test_conflicting_fields_and_symbolic_image_folder_are_rejected_before_network(self):
        self.source.write_text('[{"source":"POLICE","source":"POLICE","atc_id":"A",'
                               '"found_sequence":"1","item_name":"wallet"}]', encoding="utf-8")
        with self.assertRaises(ValueError):
            photos.collect(self.source, self.output)
        self.output = self.directory / "with_symlink" / "snapshot.json"
        self.output.parent.mkdir()
        linked_images = self.output.parent / "images"
        try:
            linked_images.symlink_to(self.directory, target_is_directory=True)
        except OSError:
            self.skipTest("폴더 심볼릭 링크를 만들 권한이 없습니다.")
        with self.assertRaises(ValueError):
            self.run_step([item("b")])
        self.download.assert_not_called()

    def test_unsupported_over_limit_or_animated_image_is_rejected(self):
        with patch.object(photos, "MAX_PIXELS", 100), self.assertRaises(ValueError):
            photos.normalize(self.photo)
        with patch.object(photos, "MAX_INPUT", 100), self.assertRaises(ValueError):
            photos.normalize(self.photo)
        image = Image.new("RGBA", (100, 50), (10, 20, 30, 0))
        raw = io.BytesIO()
        image.save(raw, format="PNG", save_all=True, append_images=[Image.new("RGB", image.size, "red")])
        with self.assertRaises(ValueError):
            photos.normalize(raw.getvalue())
        raw = io.BytesIO()
        image.save(raw, format="PNG")
        with Image.open(io.BytesIO(photos.normalize(raw.getvalue()))) as normalized:
            self.assertEqual(normalized.getpixel((0, 0)), (255, 255, 255))


if __name__ == "__main__":
    unittest.main()
