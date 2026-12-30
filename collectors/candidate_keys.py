"""BE가 선별한 공개 습득물 식별자와 일일 요청 기록을 검증한다."""

from __future__ import annotations

import hashlib
import json
import re
import stat
from datetime import date, timedelta
from pathlib import Path
from typing import Iterable, NamedTuple

from collectors.daily_police_items import StateError
from collectors.police_api import API_URLS
from collectors.police_items import _fits


MAX_SELECTION_AGE_NS = 180 * 10**9
Key = tuple[str, str, int]


def item_key(row: dict) -> Key:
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


def unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def read_keys(path: Path, *, ended: bool = False) -> list[Key]:
    if path.is_symlink() or not path.is_file():
        raise ValueError
    rows = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields)
    if ended:
        if not isinstance(rows, dict) or set(rows) != {"custody_ended"}:
            raise ValueError
        rows = rows["custody_ended"]
    if not isinstance(rows, list):
        raise ValueError
    result = []
    for row in rows:
        key = item_key(row)
        if len(row) != 3:
            raise ValueError
        result.append(key)
    if len(result) != len(set(result)):
        raise ValueError
    return result


class FileStamp(NamedTuple):
    device: int
    inode: int
    size: int
    modified: int


def stamp(path: Path) -> FileStamp | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return FileStamp(info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _digest(identity: str) -> str:
    return hashlib.sha256(identity.encode()).hexdigest()


class DailyAttempts:
    """실패와 중단도 하루 예산에 포함하도록 요청 직전에 시도를 기록한다."""

    def __init__(self, path: Path, today: date, *, active: Iterable[str] = ()):
        self.path = path
        self.today = today.isoformat()
        self.dates = {}
        if path.is_symlink():
            raise StateError("요청 기록은 일반 파일이어야 합니다.")
        if path.exists():
            retained = {_digest(identity) for identity in active}
            data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
            if not isinstance(data, dict):
                raise ValueError
            for digest, value in data.items():
                if (not re.fullmatch("[0-9a-f]{64}", digest) or not isinstance(value, str)
                        or date.fromisoformat(value).isoformat() != value or value > self.today):
                    raise ValueError
                if digest in retained or date.fromisoformat(value) >= today - timedelta(days=30):
                    self.dates[digest] = value
        self.used = sum(day == self.today for day in self.dates.values())

    def last_attempt(self, identity: str) -> str:
        return self.dates.get(_digest(identity), "")

    def remaining(self, pending: dict[str, int]) -> list[str]:
        # 새 항목을 우선하고 같은 날짜에 시도한 항목끼리는 BE 선별 순서를 따른다.
        dates = {identity: self.last_attempt(identity) for identity in pending}
        return sorted((identity for identity in pending if dates[identity] != self.today),
                      key=lambda identity: (dates[identity], pending[identity]))

    def reserve(self, stage: Path, identity: str):
        self.dates[_digest(identity)] = self.today
        tmp = stage / self.path.name
        tmp.write_text(json.dumps(self.dates), encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(self.path)
