"""수집 원문 텍스트 정리 (의존성 없는 가벼운 유틸)."""
from __future__ import annotations

import re

# 검색 요약문 앞머리: "2023. 5. 30. — ", "2023-05-30 · ", "3일 전 — ", "— ", "• ", "..." 등
_QUOTE_LEAD_RE = re.compile(
    r"^(?:\s*(?:\d{4}\s*[.\-/]\s*\d{1,2}\s*[.\-/]\s*\d{1,2}\.?|\d+\s*(?:초|분|시간|일|주|개월|년)\s*전))?"
    # 하이픈·콜론은 뒤에 공백이 있을 때만 머리표로 본다 ("-10% 할인" 보존)
    r"(?:\s|[—–―·•|>…]|-(?=\s)|:(?=\s)|\.{2,})*"
)
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")


def clean_evidence_quote(text: str | None) -> str | None:
    """근거 문장 앞의 날짜·줄표·글머리·보이지 않는 공백을 지운다 (저장 전·응답 전 공통)."""
    if not text:
        return text
    cleaned = _ZERO_WIDTH_RE.sub("", text)
    cleaned = _QUOTE_LEAD_RE.sub("", cleaned, count=1)
    cleaned = re.sub(r"(?:\s*\.\s*){2,}$", ".", cleaned)  # 끝의 ". . ." 잔여물
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned or None
