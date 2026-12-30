"""BE가 선별한 습득물의 상세 보관 상태를 조회하고 확인된 종료 식별자만 누적한다."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from http.client import HTTPException, HTTPSConnection
from itertools import zip_longest
from pathlib import Path

from collectors.candidate_keys import MAX_SELECTION_AGE_NS, DailyAttempts, Key, item_key, read_keys, stamp
from collectors.daily_police_items import StateError, exclusive_run
from collectors.police_api import build_url
from collectors.police_items import _today
from collectors.portal_institution import ENV_PATH, load_env_file


DETAIL_PATHS = {
    "POLICE": "/1320000/LosfundInfoInqireService/getLosfundDetailInfo",
    "PORTAL_INSTITUTION": "/1320000/LosPtfundInfoInqireService/getPtLosfundDetailInfo",
}
ENDED = {
    "반환", "반환완료", "반환종결", "본인인도", "본인인도완료", "폐기", "폐기완료",
    "국고귀속", "국고귀속완료", "양여", "양여완료", "보관종료",
}
MAX_RESPONSE = 1024 * 1024


class InvalidSelection(ValueError):
    """BE가 다음 선별 파일을 게시하면 복구할 수 있는 입력 오류."""


def _download(service_key: str, identity: Key) -> bytes:
    source, number, sequence = identity
    path = build_url(DETAIL_PATHS[source], service_key, {"ATC_ID": number, "FD_SN": sequence})
    # 인증키를 다른 호스트로 전달하지 않도록 고정 HTTPS 연결에서 한 번만 요청한다.
    connection = HTTPSConnection("apis.data.go.kr", timeout=15)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        if response.status != 200 or response.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise ValueError
        data = response.read(MAX_RESPONSE + 1)
        size = response.headers.get("Content-Length")
        if not 0 < len(data) <= MAX_RESPONSE or (size is not None and len(data) != int(size)):
            raise ValueError
        return data
    finally:
        connection.close()


def _one(node: ET.Element, path: str) -> str:
    children = node.findall(path)
    if len(children) != 1 or len(children[0]) or not (children[0].text or "").strip():
        raise ValueError
    return children[0].text.strip()


def _ended(data: bytes, identity: Key) -> bool:
    if b"<!DOCTYPE" in data or b"\x00" in data:
        raise ValueError
    root = ET.fromstring(data)
    if (root.tag != "response" or len(root.findall("header")) != 1 or len(root.findall("body")) != 1
            or _one(root, "header/resultCode") != "00"):
        raise ValueError
    for tag in ("resultCode", "item", "atcId", "fdSn", "csteSteNm"):
        if len(root.findall(".//" + tag)) != 1:
            raise ValueError
    if root.find(".//totalCount") is not None and _one(root, ".//totalCount") != "1":
        raise ValueError
    items = root.findall("body/item") + root.findall("body/items/item")
    if len(items) != 1:
        raise ValueError
    item = items[0]
    received = item_key({"source": identity[0], "atc_id": _one(item, "atcId"),
                         "found_sequence": _one(item, "fdSn")})
    if received != identity or (item.find("source") is not None and _one(item, "source") != identity[0]):
        raise ValueError
    return "".join(_one(item, "csteSteNm").split()) in ENDED


@dataclass
class CustodyStats:
    attempts: int = 0
    failed: int = 0
    ended: int = 0


def _publish(stage: Path, output: Path, confirmed: list[Key]):
    rows = [{"source": source, "atc_id": number, "found_sequence": str(sequence)}
            for source, number, sequence in confirmed]
    temp = stage / "ended.json"
    temp.write_text(json.dumps({"custody_ended": rows}, ensure_ascii=False), encoding="utf-8")
    temp.chmod(0o600)
    temp.replace(output)


def _order(budget: DailyAttempts, pending: dict[str, Key], recheck_first: bool):
    # 재확인이 한도 밖으로 계속 밀리지 않도록 신규와 마지막 조회가 오래된 후보를 번갈아 처리한다.
    new, old = [], []
    for tag in pending:
        last = budget.last_attempt(tag)
        if last != budget.today:
            (old if last else new).append(tag)
    old.sort(key=budget.last_attempt)
    groups = (old, new) if recheck_first else (new, old)
    return (tag for pair in zip_longest(*groups) for tag in pair if tag is not None)


def collect(service_key: str, selection: Path, output: Path, max_requests: int = 30) -> CustodyStats:
    state = output.parent / "custody-attempts.json"
    paths = (selection, output, state)
    if (max_requests < 0 or (max_requests and not service_key.strip())
            or len({p.resolve() for p in paths}) != len(paths)
            or any(p.suffix.lower() != ".json" or p.is_symlink() or (p.exists() and not p.is_file())
                   for p in paths)):
        raise ValueError
    stats = CustodyStats()
    with exclusive_run(output.parent), tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp)
        previous = stamp(output)
        confirmed = read_keys(output, ended=True) if previous else []
        today = _today()
        if previous is None:
            if output.exists() or output.is_symlink():
                raise ValueError
            _publish(stage, output, [])
            previous = stamp(output)
        selected = stamp(selection)

        def fresh():
            return (selected and 0 <= time.time_ns() - selected.modified <= MAX_SELECTION_AGE_NS
                    and not selection.is_symlink() and stamp(selection) == selected and _today() == today)

        if not fresh() or max_requests == 0:
            return stats
        known = set(confirmed)
        try:
            pending = {json.dumps(key): key for key in read_keys(selection) if key not in known}
        except (OSError, ValueError, RecursionError):
            raise InvalidSelection from None
        budget = DailyAttempts(state, today, active=pending)
        if budget.used >= max_requests:
            return stats
        # 하루 한 건이면 날짜별로, 재시작하면 오늘 시도 횟수에 맞춰 시작 순서를 바꾼다.
        recheck_first = (budget.used + (today.toordinal() if max_requests == 1 else 0)) % 2 == 1
        for tag in _order(budget, pending, recheck_first):
            if budget.used + stats.attempts >= max_requests or not fresh():
                break
            budget.reserve(stage, tag)
            stats.attempts += 1
            identity = pending[tag]
            try:
                ended = _ended(_download(service_key, identity), identity)
            except (ValueError, OSError, HTTPException, ET.ParseError, LookupError):
                stats.failed += 1
                continue
            if ended:
                if output.is_symlink() or stamp(output) != previous:
                    raise ValueError
                confirmed.append(identity)
                # 뒤의 요청이 중단되어도 확인이 끝난 식별자는 보존한다.
                _publish(stage, output, confirmed)
                previous = stamp(output)
                stats.ended += 1
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", type=Path, required=True, help="BE가 선별한 공개 식별자 JSON 배열")
    parser.add_argument("--output", type=Path, required=True, help="보관 종료 누적 전용 JSON 파일")
    parser.add_argument("--max-requests", type=int, default=30, help="한국 날짜별 요청 한도")
    parser.add_argument("--watch", action="store_true", help="선별 파일을 1분마다 확인")
    args = parser.parse_args()
    if args.max_requests < 0:
        parser.error("--max-requests는 0 이상이어야 합니다.")
    try:
        load_env_file(ENV_PATH)
        key = os.environ.get("DATA_GO_KR_PORTAL_KEY", "").strip()
        if args.max_requests and key in ("", "여기에_인증키를_입력하세요", "발급받은_인증키"):
            print("DATA_GO_KR_PORTAL_KEY를 설정하세요.", file=sys.stderr)
            return 2
        while True:
            try:
                stats = collect(key, args.selection, args.output, args.max_requests)
            except InvalidSelection:
                print("보관 상태 선별 파일을 확인하세요. 이번에는 상세 조회를 건너뜁니다.", file=sys.stderr)
                if not args.watch:
                    return 1
            else:
                if stats.attempts or not args.watch:
                    print(f"상세 요청 {stats.attempts}건, 확인 실패 {stats.failed}건, 신규 종료 {stats.ended}건", flush=True)
                if not args.watch:
                    return 1 if stats.failed else 0
            time.sleep(60)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RecursionError, StateError):
        print("보관 종료 파일과 요청 기록, 실행 중인 작업을 확인하세요.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
