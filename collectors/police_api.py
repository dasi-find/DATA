"""경찰청 습득물 API와 초기 실험 표본에서 쓰는 공통 처리."""

from __future__ import annotations

import re
import urllib.parse

from collectors.portal_institution import API_URL as PORTAL_API_URL


API_URLS = {
    "POLICE": (
        "https://apis.data.go.kr/1320000/LosfundInfoInqireService/"
        "getLosfundInfoAccToClAreaPd"
    ),
    "PORTAL_INSTITUTION": PORTAL_API_URL,
}

LONG_NUMBER = re.compile(r"(?<!\d)\d{6,}(?!\d)")
PHONE_NUMBER = re.compile(r"01[016789][- ]?\d{3,4}[- ]?\d{4}")


def build_url(base_url: str, service_key: str, params: dict[str, str | int]) -> str:
    query = urllib.parse.urlencode(params)
    if "%" in service_key:
        return f"{base_url}?serviceKey={service_key}&{query}"
    return f"{base_url}?{urllib.parse.urlencode({'serviceKey': service_key, **params})}"


def mask_text(value: str) -> str:
    value = PHONE_NUMBER.sub("[PHONE]", value)
    return LONG_NUMBER.sub("[NUMBER]", value)
