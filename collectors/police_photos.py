"""기존 습득물 목록을 보존하고 사진을 검증한 별도 BE 입력 파일을 만든다."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import stat
import sys
import tempfile
import time
import warnings
from dataclasses import dataclass
from datetime import date, timedelta
from http.client import HTTPException, HTTPSConnection
from importlib.util import find_spec
from pathlib import Path
from typing import Callable, NamedTuple
from urllib.parse import urlsplit

from collectors.daily_police_items import StateError, _checksum, exclusive_run
from collectors.police_api import API_URLS
from collectors.police_items import _fits, _today
from collectors.portal_institution import DEFAULT_OUTPUT_DIR, has_real_image


HOSTS = {"minwon24.police.go.kr", "www.lost112.go.kr"}
MAX_INPUT = 5 * 1024 * 1024
MAX_PIXELS = 12_000_000
MAX_OUTPUT = 256 * 1024
DEFAULT_OUTPUT = DEFAULT_OUTPUT_DIR.parent / "with_photos" / "police_items.json"
MAX_SELECTION_AGE_NS = 180 * 10**9


def _allowed(url: str) -> bool:
    if not isinstance(url, str) or len(url) > 2048 or not has_real_image(url):
        return False
    # 정해진 HTTPS 호스트와 정적 사진 경로만 받는다. 인증·쿼리·인코딩된 경로는 전달하지 않는다.
    if not re.fullmatch(r"https://[A-Za-z0-9.\-]+/[a-zA-Z0-9_./\-]+", url):
        return False
    parts = urlsplit(url)
    return (
        parts.netloc.lower() in HOSTS
        and not any(p in ("", ".", "..") for p in parts.path[1:].split("/"))
        and parts.path.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
    )


def _download(url: str) -> bytes:
    if not _allowed(url):
        raise ValueError
    parts = urlsplit(url)
    # 직접 연결하고 리다이렉트를 따라가지 않는다. 목록 API의 인증키도 사용하지 않는다.
    connection = HTTPSConnection(parts.hostname, timeout=10)
    try:
        connection.request("GET", parts.path)
        response = connection.getresponse()
        mime = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        encoding = response.headers.get("Content-Encoding", "identity").lower()
        if (
            response.status != 200 or encoding != "identity"
            or mime not in ("image/jpeg", "image/png", "image/webp")
        ):
            raise ValueError
        size = response.headers.get("Content-Length")
        if size is not None and not 0 < int(size) <= MAX_INPUT:
            raise ValueError
        data = response.read(MAX_INPUT + 1)
        if not 0 < len(data) <= MAX_INPUT or (size is not None and len(data) != int(size)):
            raise ValueError
        return data
    finally:
        connection.close()


def normalize(data: bytes) -> bytes:
    from PIL import Image, ImageOps

    if not 0 < len(data) <= MAX_INPUT:
        raise ValueError
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            with Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as source:
                if source.width * source.height > MAX_PIXELS or getattr(source, "is_animated", False):
                    raise ValueError
                source.thumbnail((768, 768))
                rgba = ImageOps.exif_transpose(source).convert("RGBA")
        # 새 RGB 캔버스에는 픽셀만 합성한다. EXIF·GPS·주석 등은 복사하지 않는다.
        clean = Image.new("RGB", rgba.size, "white")
        clean.paste(rgba, mask=rgba.getchannel("A"))
        for quality in (88, 75, 60, 45):
            out = io.BytesIO()
            clean.save(out, "JPEG", quality=quality)
            if out.tell() <= MAX_OUTPUT:
                return out.getvalue()
    except (Image.DecompressionBombError, Warning, OSError, SyntaxError, OverflowError, IndexError):
        raise ValueError from None
    raise ValueError


def _key(row: dict) -> tuple[str, str, int]:
    if not isinstance(row, dict):
        raise ValueError
    source = row.get("source")
    number = row.get("atc_id")
    sequence = row.get("found_sequence")
    if (
        not isinstance(source, str) or source not in API_URLS
        or not isinstance(number, str) or not number or not _fits(number, 100) or re.search(r"\s", number)
        or not isinstance(sequence, str) or not re.fullmatch("[0-9]{1,10}", sequence)
        or not 1 <= int(sequence) <= 2_147_483_647
    ):
        raise ValueError
    return source, number, int(sequence)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def _rows(path: Path, *, keys_only: bool = False) -> list[dict]:
    rows = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_fields)
    if not isinstance(rows, list):
        raise ValueError
    keys = set()
    for row in rows:
        key = _key(row)
        if key in keys:
            raise ValueError
        keys.add(key)
        if keys_only:
            continue
        # 손상된 입력은 사진을 받기 전에 중단한다. 정상 목록의 마지막 BE 입력 파일을 보존한다.
        for name, limit in (("item_name", 200), ("category", 100), ("color", 100), ("storage_place", 200)):
            value = row.get(name)
            if value is not None and (not isinstance(value, str) or not _fits(value, limit)):
                raise ValueError
        if not (row.get("item_name") or "").strip():
            raise ValueError
        found = row.get("found_date")
        if found not in ("", None):
            if not isinstance(found, str) or date.fromisoformat(found).isoformat() != found:
                raise ValueError
    return rows


def _existing(output: Path) -> dict[str, str]:
    """입력 파일의 해시는 신뢰하지 않고 이전 출력의 검증된 파일만 재사용한다."""
    if not output.is_file():
        return {}
    existing = {}
    for row in _rows(output):
        url, digest = row.get("image_url"), row.get("image_sha256")
        if _allowed(url) and isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest):
            existing[url] = digest
    return existing


def _valid_file(path: Path, digest: str) -> bool:
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_OUTPUT:
        return False
    with path.open("rb") as image:
        data = image.read(MAX_OUTPUT + 1)
    return len(data) <= MAX_OUTPUT and hashlib.sha256(data).hexdigest() == digest


@dataclass
class PhotoStats:
    attempts: int = 0
    failed: int = 0
    attached: int = 0


def _paths(source: Path, output: Path, selection: Path | None, max_downloads: int) -> Path:
    images = output.parent / "images"
    if (
        max_downloads < 0 or output.suffix.lower() != ".json" or source.resolve() == output.resolve()
        or (selection and selection.resolve() in (output.resolve(), source.resolve()))
        or images.is_symlink() or output.is_symlink()
    ):
        raise ValueError
    return images


class _Stamp(NamedTuple):
    device: int
    inode: int
    size: int
    modified: int


def _stamp(path: Path) -> _Stamp | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return _Stamp(info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _url_id(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()


class _DailyAttempts:
    """실패와 중단도 하루 예산에 포함하도록 요청 직전에 시도를 기록한다."""

    def __init__(self, path: Path, today: date):
        self.path = path
        self.today = today.isoformat()
        self.dates = {}
        if path.is_symlink():
            raise StateError("사진 요청 기록은 일반 파일이어야 합니다.")
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
            if not isinstance(data, dict):
                raise ValueError
            for digest, value in data.items():
                if (not re.fullmatch("[0-9a-f]{64}", digest) or not isinstance(value, str)
                        or date.fromisoformat(value).isoformat() != value or value > self.today):
                    raise ValueError
                if date.fromisoformat(value) >= today - timedelta(days=30):
                    self.dates[digest] = value
        self.used = sum(day == self.today for day in self.dates.values())

    def remaining(self, pending: dict[str, int]) -> list[str]:
        # 새 주소를 우선하고 같은 날짜에 시도한 주소끼리는 BE 선별 순서를 따른다.
        dates = {url: self.dates.get(_url_id(url), "") for url in pending}
        return sorted((url for url in pending if dates[url] != self.today),
                      key=lambda url: (dates[url], pending[url]))

    def reserve(self, stage: Path, url: str):
        self.dates[_url_id(url)] = self.today
        tmp = stage / self.path.name
        tmp.write_text(json.dumps(self.dates), encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(self.path)


def collect(
    source: Path, output: Path, *, max_downloads: int = 30,
    selection: Path | None = None, refresh: bool = False,
) -> PhotoStats:
    images = _paths(source, output, selection, max_downloads)
    with exclusive_run(images), tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        selected = {_key(row): 0 for row in _rows(selection, keys_only=True)} if selection else None
        return _collect(source, output, Path(tmp), selected, max_downloads, refresh)


def _collect(
    source: Path, output: Path, stage: Path, selected: dict[tuple[str, str, int], int] | None,
    max_downloads: int, refresh: bool = False, *, budget: _DailyAttempts | None = None,
    can_request: Callable[[], bool] | None = None, source_stamp: _Stamp | None = None,
) -> PhotoStats:
    images = output.parent / "images"
    stats = PhotoStats()
    previous = _existing(output)
    rows = _rows(source)
    cache = {}
    pending = {}
    # 같은 URL이 여러 출처에 있어도 다운로드는 한 번만 한다.
    for row in rows:
        url = row.get("image_url")
        eligible = row.get("has_real_image") is True and _allowed(url)
        if source_stamp:
            # 자동 선별에서 내려받을 수 없는 주소가 카드별 한도를 차지하지 않도록 한다.
            row["has_real_image"] = eligible
        if not eligible:
            continue
        if url not in cache:
            digest = previous.get(url)
            if digest and not _valid_file(images / f"{digest}.jpg", digest):
                digest = None
            cache[url] = digest
        rank = 0 if selected is None else selected.get(_key(row))
        if rank is not None and (refresh or not cache[url]):
            pending[url] = min(rank, pending.get(url, rank))

    urls = budget.remaining(pending) if budget else pending
    for url in urls:
        if stats.attempts >= max_downloads:
            break
        if budget:
            if not can_request or not can_request():
                break
            budget.reserve(stage, url)
        stats.attempts += 1
        try:
            data = normalize(_download(url))
        except (ValueError, OSError, HTTPException):
            stats.failed += 1
            continue  # 같은 URL의 검증된 이전 사진이 있으면 유지한다.
        digest = hashlib.sha256(data).hexdigest()
        target = images / f"{digest}.jpg"
        if not _valid_file(target, digest):
            temp = stage / target.name
            temp.write_bytes(data)
            temp.chmod(0o600)
            temp.replace(target)
        cache[url] = digest

    # JPEG가 모두 준비된 뒤에만 새 목록을 공개한다. 기존 JPEG는 BE가 여전히 참조할 수 있다.
    snapshot = stage / "snapshot.json"
    with snapshot.open("w", encoding="utf-8") as stream:
        stream.write("[")
        for index, row in enumerate(rows):
            url = row.get("image_url")
            digest = cache.get(url) if row.get("has_real_image") is True and isinstance(url, str) else None
            row["image_sha256"] = digest
            stats.attached += int(bool(digest))
            if index:
                stream.write(",\n")
            json.dump(row, stream, ensure_ascii=False, allow_nan=False)
        stream.write("]\n")
    snapshot.chmod(0o600)
    if source_stamp:
        if output.exists() and _checksum(output) == _checksum(snapshot):
            return stats
        if _stamp(source) != source_stamp:
            return stats
    snapshot.replace(output)
    return stats


class PhotoWatch:
    """전체 습득물 목록을 먼저 전달하고 BE 선별 결과에 따라 사진을 보완한다."""

    def __init__(self, source: Path, output: Path, selection: Path, max_downloads: int = 30):
        self.source, self.output, self.selection = source, output, selection
        self.limit = max_downloads
        self.state = output.parent / "photo-attempts.json"
        if not selection or self.state.resolve() in {path.resolve() for path in (source, output, selection)}:
            raise ValueError
        self._seen = None

    def _fresh(self, stamp: _Stamp | None, earliest: int) -> bool:
        return (stamp is not None and not self.selection.is_symlink() and stamp.modified > earliest
                and 0 <= time.time_ns() - stamp.modified <= MAX_SELECTION_AGE_NS)

    def _selection(self, stamp: _Stamp | None, earliest: int) -> dict[tuple[str, str, int], int]:
        if not self._fresh(stamp, earliest):
            return {}
        try:
            rows = _rows(self.selection, keys_only=True)
            if any(set(row) != {"source", "atc_id", "found_sequence"} for row in rows):
                raise ValueError
            return {_key(row): rank for rank, row in enumerate(rows)}
        except (OSError, ValueError, RecursionError):
            print("선별 파일을 확인하세요. 이번에는 사진을 요청하지 않습니다.", file=sys.stderr)
            return {}

    def tick(self) -> PhotoStats | None:
        images = _paths(self.source, self.output, self.selection, self.limit)
        with exclusive_run(images), tempfile.TemporaryDirectory(dir=self.output.parent) as tmp:
            source = _stamp(self.source)
            if not source:
                return None
            output = _stamp(self.output)
            today = _today()
            # 시작·재시작 시와 목록 변경 직후에는 사진 요청 없이 전체 목록을 먼저 동기화한다.
            synced = output and self._seen and self._seen[:2] == (source, output)
            earliest = max(source.modified, output.modified) if output else source.modified
            selection = _stamp(self.selection)
            selected = self._selection(selection, earliest) if synced else {}
            if self._seen == (source, output, selected, today):
                return None
            budget = _DailyAttempts(self.state, today) if selected and self.limit else None
            limit = max(0, self.limit - budget.used) if budget else 0

            def current():
                return (_today() == today and _stamp(self.source) == source
                        and _stamp(self.selection) == selection and self._fresh(selection, earliest))

            stats = _collect(self.source, self.output, Path(tmp), selected, limit, budget=budget,
                             can_request=current, source_stamp=source)
            if not budget or current():
                self._seen = source, _stamp(self.output), selected, today
            else:
                self._seen = None
            return stats

    def run(self):
        while True:
            stats = self.tick()
            if stats:
                _report(stats)
            time.sleep(60)


def _report(stats: PhotoStats):
    print(f"사진 요청 {stats.attempts}건, 실패 {stats.failed}건, 사진 연결 {stats.attached}행", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_OUTPUT_DIR / "police_items.json")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--selection", type=Path, help="선별된 출처·관리번호·순번을 담은 JSON 배열")
    parser.add_argument("--max-downloads", type=int, default=30, help="실패를 포함한 최대 요청 수. 0이면 캐시만 사용")
    parser.add_argument("--refresh", action="store_true", help="같은 URL의 사진도 다시 확인")
    parser.add_argument("--watch", action="store_true", help="선별 목록을 매분 확인하고 한국 날짜별 요청 한도 적용")
    args = parser.parse_args()
    if args.watch and (not args.selection or args.refresh):
        parser.error("--watch에는 --selection이 필요하며 --refresh는 사용할 수 없습니다.")
    if args.max_downloads < 0:
        parser.error("--max-downloads는 0 이상이어야 합니다.")
    if args.max_downloads and find_spec("PIL") is None:
        print("사진 처리에는 requirements-photos.txt를 설치하세요.", file=sys.stderr)
        return 2
    try:
        if args.watch:
            PhotoWatch(args.input, args.output, args.selection, args.max_downloads).run()
            return 0
        stats = collect(args.input, args.output, max_downloads=args.max_downloads,
                        selection=args.selection, refresh=args.refresh)
    except KeyboardInterrupt:
        print("사진 수집을 취소했습니다.", file=sys.stderr)
        return 130
    except (OSError, ValueError, StateError):
        print("사진 수집의 입력·출력 파일과 실행 중인 작업을 확인하세요.", file=sys.stderr)
        return 1
    _report(stats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
