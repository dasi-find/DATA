"""전국 경찰관서 공개 습득물을 BE가 읽는 JSON 배열로 저장한다."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from functools import partial
from http.client import HTTPException
from pathlib import Path

from collectors.police_api import API_URLS, build_url, mask_text
from collectors.portal_institution import (
    DEFAULT_OUTPUT_DIR,
    ENV_PATH,
    FoundItem,
    has_real_image,
    load_env_file,
    normalize_date,
    text_of,
    valid_date,
)


class CollectionError(Exception):
    """인증키나 응답 원문 없이 CLI에 표시할 수 있는 오류."""


class CountChanged(CollectionError):
    """페이지를 순회하는 동안 해당 기간의 전체 건수가 달라졌다."""


def _today() -> date:
    return datetime.now(timezone(timedelta(hours=9))).date()


def _fits(value: str, limit: int) -> bool:
    # BE와 같은 UTF-16 길이와 제어 문자 조건을 적용한다.
    return len(value.encode("utf-16-le")) <= limit * 2 and not re.search(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", value
    )


def normalize_item(node: ET.Element, source: str = "POLICE") -> FoundItem | None:
    atc_id = text_of(node, "atcId")
    sequence = text_of(node, "fdSn").lstrip("0")
    name = mask_text(text_of(node, "fdPrdtNm"))
    if (
        source not in API_URLS
        or text_of(node, "source") not in ("", source)
        or not atc_id
        or not _fits(atc_id, 100)
        or re.search(r"\s", atc_id)
        or not re.fullmatch(r"[0-9]{1,10}", sequence)
        or int(sequence) > 2_147_483_647
        or not name
        or not _fits(name, 200)
    ):
        return None

    found_date = text_of(node, "fdYmd")
    if found_date:
        if found_date.startswith("0") or not re.fullmatch(
            r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}", found_date
        ):
            return None
        try:
            found_date = date.fromisoformat(normalize_date(found_date)).isoformat()
        except ValueError:
            return None

    def optional(tag: str, limit: int) -> str:
        value = text_of(node, tag)
        return value if _fits(value, limit) else ""

    image_url = optional("fdFilePathImg", 2048)
    return FoundItem(
        source=source,
        source_id=f"{atc_id}-{sequence}",
        atc_id=atc_id,
        found_sequence=sequence,
        category=optional("prdtClNm", 100),
        color=optional("clrNm", 100),
        item_name=name,
        title=mask_text(text_of(node, "fdSbjt")),
        image_url=image_url,
        has_real_image=has_real_image(image_url),
        storage_place=optional("depPlace", 200),
        found_date=found_date,
    )


def _download(request: urllib.request.Request) -> bytes:
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code not in (408, 429, 500, 502, 503, 504):
                raise CollectionError(f"경찰청 API 오류 (HTTP {exc.code})") from None
        except (OSError, HTTPException):
            pass
        if attempt < 2:
            time.sleep(2**attempt)
    raise CollectionError("경찰청 API 연결에 실패했습니다.")


def fetch_page(
    key: str, start: str, end: str, page: int, rows: int, *, source: str = "POLICE"
) -> tuple[list[ET.Element], int]:
    params = {"START_YMD": start, "END_YMD": end, "pageNo": page, "numOfRows": rows}
    request = urllib.request.Request(build_url(API_URLS[source], key, params))
    raw = _download(request)
    try:
        root = ET.fromstring(raw)
    except (ET.ParseError, ValueError, LookupError):
        raise CollectionError("경찰청 API 응답이 올바른 XML이 아닙니다.") from None
    if text_of(root, ".//resultCode") != "00":
        raise CollectionError("경찰청 API가 정상 처리되지 않았습니다. 인증키와 신청 상태를 확인하세요.")

    total = text_of(root, "body/totalCount")
    if not re.fullmatch(r"[0-9]{1,10}", total):
        raise CollectionError("전체 건수를 확인할 수 없습니다.")
    for tag, expected in (("pageNo", page), ("numOfRows", rows)):
        reported = text_of(root, f"body/{tag}")
        if reported and reported != str(expected):
            raise CollectionError("요청과 응답의 페이지 정보가 다릅니다.")
    return root.findall("body/items/item"), int(total)


def _write_snapshot(path: Path, items: list[FoundItem]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    output = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    )
    temporary = Path(output.name)
    try:
        with output:
            output.write("[")
            for index, item in enumerate(items):
                if index:
                    output.write(",\n")
                json.dump(asdict(item), output, ensure_ascii=False)
            output.write("]\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _collect_window(
    key: str, start: str, end: str, rows: int, pages: int | None, *, source: str
) -> tuple[dict[tuple[str, str], FoundItem], int, int, int]:
    fetch = fetch_page if source == "POLICE" else partial(fetch_page, source=source)
    unique: dict[tuple[str, str], FoundItem] = {}
    total = None
    page = 1
    received = skipped = 0
    while True:
        nodes, count = fetch(key, start, end, page, rows)
        if total is not None and total != count:
            raise CountChanged("수집 중 전체 건수가 변경되었습니다. 조회 기간을 줄여 다시 실행하세요.")
        total = count
        # 중복과 잘못된 행은 수신 건수에 포함해야 다음 페이지를 정확히 계산할 수 있다.
        if len(nodes) != min(rows, total - received):
            raise CollectionError(f"{page}페이지 수신 건수가 예상과 다릅니다.")
        received += len(nodes)
        previous_size = len(unique)
        for node in nodes:
            item = normalize_item(node, source)
            if item is None:
                skipped += 1
                continue
            unique[item.atc_id, item.found_sequence] = item
        if page > 1 and len(nodes) == rows and len(unique) == previous_size:
            raise CollectionError(f"{page}페이지에 새 식별자가 없습니다. 페이지 중복을 확인하세요.")
        if received == total or page == pages:
            break
        page += 1

    if received and not unique:
        raise CollectionError("저장할 수 있는 유효한 습득물이 없습니다.")
    return unique, total, received, skipped


def collect(
    key: str, start: str, end: str, rows: int, pages: int | None, output_dir: Path,
    *, include_portal: bool = False,
) -> Path:
    # 오늘 들어오는 새 습득물 때문에 지난 기간의 모든 페이지를 다시 받지 않도록 분리한다.
    today = _today()
    day = today.strftime("%Y%m%d")
    windows = [(start, end)]
    if pages is None and start < day <= end:
        windows = [(start, (today - timedelta(days=1)).strftime("%Y%m%d")), (day, end)]

    # 출처마다 별도의 식별자 집합을 사용한다. 같은 관리번호와 순번도 출처가 다르면 별개다.
    sources = ("POLICE", "PORTAL_INSTITUTION") if include_portal else ("POLICE",)
    items = []
    complete = True
    for source in sources:
        unique = {}
        total = received = skipped = 0
        for first, last in windows:
            try:
                result = _collect_window(key, first, last, rows, pages, source=source)
            except CountChanged:
                if pages is not None or first != day:
                    raise
                # 당일 구간만 한 번 다시 시도한다. 이전 시도의 불완전한 행은 버린다.
                result = _collect_window(key, first, last, rows, pages, source=source)
            records, count, fetched, rejected = result
            unique.update(records)
            total += count
            received += fetched
            skipped += rejected

        complete = complete and received == total
        items.extend(unique.values())
        print(f"{source} 총 {total}건 중 {received}건 수신, 검증 제외 {skipped}건, 유효 {len(unique)}건")

    output = output_dir / ("police_items.json" if complete else "police_items_sample.json")
    _write_snapshot(output, items)
    if not complete:
        print("일부 페이지만 받아 BE 연동 파일은 변경하지 않았습니다.")
    print(output.name)
    return output


def main() -> int:
    today = _today()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=valid_date, help="시작일 YYYYMMDD (기본값은 종료일 29일 전)")
    parser.add_argument("--end", type=valid_date, default=today.strftime("%Y%m%d"), help="종료일 YYYYMMDD")
    parser.add_argument("--rows", type=int, default=100, help="페이지당 건수")
    parser.add_argument("--pages", type=int, help="최대 페이지 수 (기본값은 전체)")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    args = parser.parse_args()
    if args.rows < 1 or (args.pages is not None and args.pages < 1):
        parser.error("--rows와 --pages는 1 이상이어야 합니다.")
    if args.end.startswith("0") or (args.start and args.start.startswith("0")):
        parser.error("저장 가능한 연도는 1000년부터입니다.")
    end_date = datetime.strptime(args.end, "%Y%m%d").date()
    start = args.start or (end_date - timedelta(days=29)).strftime("%Y%m%d")
    if start > args.end:
        parser.error("시작일은 종료일보다 늦을 수 없습니다.")
    try:
        load_env_file(ENV_PATH)
        key = os.environ.get("DATA_GO_KR_PORTAL_KEY", "").strip()
        if not key or key in ("여기에_인증키를_입력하세요", "발급받은_인증키"):
            print("DATA/.env 또는 실행 환경에 DATA_GO_KR_PORTAL_KEY를 설정하세요.", file=sys.stderr)
            return 2
        collect(key, start, args.end, args.rows, args.pages, args.output_dir)
    except CollectionError as exc:
        print(exc, file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print("환경 설정과 파일 읽기·쓰기 권한을 확인하세요.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
