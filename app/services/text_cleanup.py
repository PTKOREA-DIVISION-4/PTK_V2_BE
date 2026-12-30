"""수집 원문 텍스트 정리 (의존성 없는 가벼운 유틸)."""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# 검색 요약문 앞머리: "2023. 5. 30. — ", "2023-05-30 · ", "3일 전 — ", "— ", "• ", "..." 등
_QUOTE_LEAD_RE = re.compile(
    r"^(?:\s*(?:\d{4}\s*[.\-/]\s*\d{1,2}\s*[.\-/]\s*\d{1,2}\.?|\d+\s*(?:초|분|시간|일|주|개월|년)\s*전))?"
    # 하이픈·콜론은 뒤에 공백이 있을 때만 머리표로 본다 ("-10% 할인" 보존)
    r"(?:\s|[—–―·•|>…]|-(?=\s)|:(?=\s)|\.{2,})*"
)
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
# 인스타 캡션의 '빈 글자' 들여쓰기: 점자 빈칸(U+2800)·한글 채움(ㅤ U+3164, U+115F, U+1160)·폭 없는 공백
SNS_BLANK_GLYPH_RE = re.compile(r"[\u2800\u3164\u115f\u1160\u200b\ufeff]")


def clean_sns_text(text: str | None) -> str:
    """SNS 캡션·제목·설명에서 빈 글자 들여쓰기를 지우고 앞뒤를 다듬는다 (#105).

    예: "⠀\n[한국타이어 × 리드볼트] …" → "[한국타이어 × 리드볼트] …"
    """
    if not text:
        return ""
    cleaned = SNS_BLANK_GLYPH_RE.sub("", str(text))
    lines = [ln.strip() for ln in cleaned.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


# 블로그 검색 결과 발췌에 섞이는 화면 문구 (#154).
# '카테고리 이동 {블로그 이름} · 본문' 처럼 블로그 이름(작성자 닉네임 포함)이 앞에 붙는다 → 구분자까지 지운다.
_BLOG_CATEGORY_RE = re.compile(r"카테고리\s*이동\s*[^·•ㆍ,\n]{0,60}[·•ㆍ,]\s*")
_BLOG_UI_RE = re.compile(r"(?:이웃\s*추가|본문\s*바로가기|본문\s*기타\s*기능|URL\s*복사|번역\s*보기|블로그\s*메뉴)\s*")


def strip_blog_chrome(text: str | None) -> str:
    """블로그 화면 문구와 그 앞에 붙은 블로그 이름을 지운다. 장표 인용·판정 입력에 쓴다."""
    if not text:
        return ""
    cleaned = _BLOG_CATEGORY_RE.sub("", text)
    cleaned = _BLOG_UI_RE.sub("", cleaned)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def clean_evidence_quote(text: str | None) -> str | None:
    """근거 문장 앞의 날짜·줄표·글머리·보이지 않는 공백·블로그 화면 문구를 지운다 (저장 전·응답 전 공통)."""
    if not text:
        return text
    cleaned = _ZERO_WIDTH_RE.sub("", text)
    cleaned = _QUOTE_LEAD_RE.sub("", cleaned, count=1)
    cleaned = strip_blog_chrome(cleaned)
    cleaned = re.sub(r"(?:\s*\.\s*){2,}$", ".", cleaned)  # 끝의 ". . ." 잔여물
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned or None


_TRACKING_QUERY_KEYS = frozenset(
    {
        "utparam-url",
        "fbclid",
        "gclid",
        "dclid",
        "msclkid",
        "napm",
        "srsltid",
        "n_media",
        "n_query",
        "n_rank",
        "n_ad_group",
        "n_ad",
        "n_keyword_id",
        "n_keyword",
        "n_campaign_type",
        "n_ad_group_type",
        "n_match",
    }
)


def sanitize_source_url(url: str | None, *, max_len: int = 2048) -> str | None:
    """추적용 장문 쿼리 파라미터(utparam-url, utm_* 등)를 제거하고 안전한 길이로 정규화한다."""
    if not url:
        return None
    s = str(url).strip()
    if not s:
        return None
    try:
        parts = urlsplit(s)
        if parts.query:
            kept = [
                (k, v)
                for k, v in parse_qsl(parts.query, keep_blank_values=True)
                if k.lower() not in _TRACKING_QUERY_KEYS and not k.lower().startswith("utm_")
            ]
            s = urlunsplit(parts._replace(query=urlencode(kept, doseq=True)))
        if len(s) > max_len:
            # 여전히 지나치게 길면 쿼리·프래그먼트를 제거해 원문 경로만 보존
            parts2 = urlsplit(s)
            base_only = urlunsplit(parts2._replace(query="", fragment=""))
            s = base_only if base_only and len(base_only) <= max_len else s[:max_len]
    except Exception:
        s = s[:max_len]
    return s or None


def normalize_sns_metric(text: str) -> str:
    """SNS 지표 줄을 "조회 X  좋아요 Y  댓글 Z" 모양으로 맞춘다.

    - 조회수가 없는 게시물(인스타그램 사진)은 "조회 -" 를 앞에 붙인다 (예전에 저장된 장표 보정 포함)
    - 지표 사이 가운뎃점(·)·슬래시 대신 넓은 공백(em space)으로 띄운다
    """
    parts = [p.strip() for p in re.split(r"\s*[·/]\s*", text or "") if p.strip()]
    if parts and parts[0].startswith("좋아요"):
        parts.insert(0, "조회 -")
    return "\u2003".join(parts)
