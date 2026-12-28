"""실행 중인 동안 한국 날짜 기준으로 매일 경찰관서 및 선택한 포털기관 습득물 목록을 갱신한다."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from collectors.police_items import CollectionError, collect
from collectors.portal_institution import DEFAULT_OUTPUT_DIR, ENV_PATH, load_env_file


KST = timezone(timedelta(hours=9))
DAY = timedelta(days=1)


class StateError(Exception):
    """자동 재시도 없이 종료해야 하는 로컬 상태 오류."""


def _now() -> datetime:
    return datetime.now(KST)


@contextmanager
def exclusive_run(directory: Path):
    """같은 출력 폴더의 일일 수집기는 한 프로세스만 실행한다."""
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "police_items.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            raise StateError("같은 폴더에서 일일 수집기가 이미 실행 중입니다.") from None
        # 프로세스가 종료되거나 파일이 닫히면 잠금이 해제된다.
        yield


def _checksum(snapshot: Path) -> str:
    digest = hashlib.sha256()
    with snapshot.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class PreviousRun:
    first: date
    last: date
    checksum: str
    include_portal: bool
    portal_end: date | None


def _previous_run(state: Path, end: date) -> PreviousRun | None:
    if not state.exists():
        return None
    try:
        record = json.loads(state.read_text(encoding="utf-8"))
        first = date.fromisoformat(record["start"])
        last = date.fromisoformat(record["end"])
        completed = datetime.fromisoformat(record["completed_at"])
        checksum = record["sha256"]
        if not isinstance(checksum, str) or len(checksum) != 64 or not date(1000, 1, 1) <= first <= last:
            raise ValueError
        if completed.tzinfo is None or last >= completed.astimezone(KST).date() or last > end:
            raise ValueError
        # 두 필드가 없던 초기 버전은 경찰관서 전용 기록이다.
        if ("include_portal" in record) != ("portal_end" in record):
            raise ValueError
        include_portal = record.get("include_portal", False)
        portal_end = record.get("portal_end")
        if portal_end is not None:
            portal_end = date.fromisoformat(portal_end)
            if not date(1000, 1, 1) <= portal_end <= last:
                raise ValueError
        if not isinstance(include_portal, bool) or (include_portal and portal_end != last):
            raise ValueError
        return PreviousRun(first, last, checksum, include_portal, portal_end)
    except (ValueError, TypeError, KeyError, OverflowError):
        raise StateError("마지막 수집 기록과 현재 날짜를 확인하세요.") from None


def _publish(data: Path, marker: Path, snapshot: Path, state: Path) -> None:
    # BE에는 검증을 마친 JSON 전체만 공개한다. 성공 기록 교체에 실패하면 이전 파일로 되돌린다.
    backup = data.with_name("previous.json")
    if snapshot.exists():
        try:
            os.link(snapshot, backup)
        except OSError:
            shutil.copy2(snapshot, backup)
    data.replace(snapshot)
    try:
        marker.replace(state)
    except (OSError, KeyboardInterrupt):
        if backup.exists():
            backup.replace(snapshot)
        else:
            snapshot.unlink(missing_ok=True)
        raise


def refresh(key: str, directory: Path, days: int, rows: int, include_portal: bool = False) -> date:
    # 완료 시각이 자정을 지나도 실제로 조회한 종료일까지만 완료로 기록한다.
    end = _now().date() - DAY
    state = directory / "police_items.last-success.json"
    snapshot = directory / "police_items.json"
    previous = _previous_run(state, end)
    start = end - timedelta(days=days - 1)
    if previous:
        intact = snapshot.is_file() and _checksum(snapshot) == previous.checksum
        same_mode = previous.include_portal == include_portal
        if intact and same_mode and previous.last == end and previous.first <= start:
            print(f"{end}까지 수집한 목록이 있습니다.", flush=True)
            return end
        # 이전 파일이 사라졌거나 교체됐으면 장기 중단을 보완했던 기간까지 복원한다.
        start = min(start, previous.last + DAY if intact else previous.first)
        if include_portal and previous.portal_end:
            # 경찰관서 단독 실행을 반복해도 포털기관 누락 기간을 잃지 않는다.
            start = min(start, previous.portal_end + DAY)

    scope = "경찰관서·포털기관" if include_portal else "경찰관서"
    print(f"{scope} 습득물 수집 {start} ~ {end}", flush=True)
    with tempfile.TemporaryDirectory(dir=directory) as staging:
        data = collect(
            key, start.strftime("%Y%m%d"), end.strftime("%Y%m%d"), rows, None, Path(staging),
            include_portal=include_portal,
        )
        portal_end = previous.portal_end if previous else None
        if include_portal:
            portal_end = end
        record = {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "completed_at": _now().isoformat(),
            "sha256": _checksum(data),
            "include_portal": include_portal,
            "portal_end": portal_end.isoformat() if portal_end else None,
        }
        marker = Path(staging) / state.name
        marker.write_text(json.dumps(record), encoding="utf-8")
        _publish(data, marker, snapshot, state)
    print(f"{end}까지 수집을 완료했습니다.", flush=True)
    return end


def run(
    key: str, directory: Path, days: int, rows: int, once: bool, include_portal: bool = False
) -> None:
    with exclusive_run(directory):
        while True:
            try:
                end = refresh(key, directory, days, rows, include_portal)
            except CollectionError as error:
                if once:
                    raise
                print(f"{error} 15분 후 한 번 더 시도합니다.", file=sys.stderr)
                time.sleep(900)
                end = refresh(key, directory, days, rows, include_portal)
            if once:
                return

            next_run = datetime.combine(end + 2 * DAY, datetime.min.time(), tzinfo=KST)
            # 노트북 절전 해제 후에도 다음 한국 날짜가 됐는지 확인한다.
            while (remaining := (next_run - _now()).total_seconds()) > 0:
                time.sleep(min(remaining, 300))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=30, help="어제까지 다시 조회할 일수")
    parser.add_argument("--rows", type=int, default=100, help="페이지당 건수")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--include-portal", action="store_true", help="포털기관 전체 페이지도 함께 수집")
    parser.add_argument("--once", action="store_true", help="수집 여부를 한 번 확인한 후 종료")
    args = parser.parse_args()
    if args.rows < 1 or not 1 <= args.days <= (_now().date() - date(1000, 1, 1)).days:
        parser.error("--rows는 양수, --days는 1000년 이후 조회 가능한 양수여야 합니다.")
    try:
        load_env_file(ENV_PATH)
        key = os.environ.get("DATA_GO_KR_PORTAL_KEY", "").strip()
        if not key or key in ("여기에_인증키를_입력하세요", "발급받은_인증키"):
            print("DATA/.env 또는 실행 환경에 DATA_GO_KR_PORTAL_KEY를 설정하세요.", file=sys.stderr)
            return 2
        run(key, args.output_dir, args.days, args.rows, args.once, args.include_portal)
    except KeyboardInterrupt:
        print("일일 수집을 취소했습니다.", file=sys.stderr)
        return 130
    except (StateError, CollectionError) as error:
        print(error, file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print("환경 설정과 파일 읽기·쓰기 권한을 확인하세요.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
