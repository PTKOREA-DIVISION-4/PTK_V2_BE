"""Output localization dictionary, numeric precision standardization, and ellipsis-free trimming."""
from __future__ import annotations

import re

LOCALIZATION_MAP: dict[str, str] = {
    # Section codes
    "0_OVERVIEW": "0. Executive Summary",
    "1_OWN": "1. 자사 분석",
    "2_MARKET": "2. 시장 분석",
    "3_COMPETITOR": "3. 경쟁사 분석",
    "4_CONSUMER": "4. 소비자 분석",
    "5_SUMMARY_CONCLUSION": "5. 현황 요약·결론",
    # Channels / Providers
    "naver_blog": "네이버 블로그",
    "naver_cafe": "네이버 카페",
    "theqoo": "더쿠",
    "dcinside": "디시인사이드",
    "fmkorea": "에펨코리아",
    "clien": "클리앙",
    "news_press": "국내 언론",
    "perplexity_research": "산업 리서치",
    "kosis_stats": "통계청 KOSIS",
    "instagram_profile": "인스타그램 공식",
    "youtube_profile": "유튜브 공식",
    # Platforms
    "INSTAGRAM": "인스타그램",
    "YOUTUBE": "유튜브",
    "TIKTOK": "틱톡",
    # Metrics / Modes
    "SHOPPING_INSIGHT": "쇼핑 클릭",
    "SEARCH_TREND": "검색 트렌드",
    "SPLIT_2": "요약 2장",
    "SPLIT_4": "요약 4장",
    "REVIEW_CENTRIC": "후기·실사용 중심",
    "MARKET_CENTRIC": "시장·검색 중심",
    "OWN": "자사",
    "COMPETITOR": "경쟁사",
    "INDUSTRY": "산업",
}

_LOCALIZE_KEYS_SORTED = sorted(LOCALIZATION_MAP.keys(), key=len, reverse=True)
_LOCALIZE_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])(" + "|".join(re.escape(k) for k in _LOCALIZE_KEYS_SORTED) + r")(?![A-Za-z0-9_./-])"
)
_PCT_MULTI_DECIMAL_RE = re.compile(r"([+-]?\d+\.\d{2,})%")
_URL_RE = re.compile(r"https?://\S+")


def localize_system_tokens(text: str | None) -> str:
    """Replace leaked system/API enum keys with human Korean labels without mutating URLs."""
    if not text:
        return ""
    s = str(text)
    if s.strip().startswith("http://") or s.strip().startswith("https://"):
        return s

    placeholders: dict[str, str] = {}

    def _mask_url(m: re.Match[str]) -> str:
        tok = f"__URL_{len(placeholders)}__"
        placeholders[tok] = m.group(0)
        return tok

    masked = _URL_RE.sub(_mask_url, s)
    localized = _LOCALIZE_RE.sub(lambda m: LOCALIZATION_MAP[m.group(1)], masked)
    for tok, url in placeholders.items():
        localized = localized.replace(tok, url)
    return localized


def normalize_percentage_precision(text: str | None) -> str:
    """Unify percentage figures within a slide to 1 decimal place (e.g. 11.92% -> 11.9%)."""
    if not text:
        return ""
    s = str(text)
    if s.strip().startswith("http://") or s.strip().startswith("https://"):
        return s

    def _round_pct(m: re.Match[str]) -> str:
        try:
            val = float(m.group(1))
            prefix = "+" if m.group(1).startswith("+") else ""
            return f"{prefix}{val:.1f}%"
        except ValueError:
            return m.group(0)

    return _PCT_MULTI_DECIMAL_RE.sub(_round_pct, s)


def trim_to_complete_phrase(text: str | None, max_len: int) -> str:
    """Trim text cleanly at a sentence/clause/word boundary WITHOUT appending '...' ellipsis."""
    if not text:
        return ""
    t = re.sub(r"\s{2,}", " ", str(text).replace("…", "")).strip()
    if len(t) <= max_len:
        return t
    if max_len <= 4:
        return t[:max_len]
    window = t[:max_len]
    for sep in (". ", " / ", " · ", ", ", " "):
        idx = window.rfind(sep)
        if idx >= int(max_len * 0.55):
            return window[:idx].rstrip(" ,·;/(-.")
    return window.rstrip(" ,·;/(-.")


def is_empty_kpi_value(val: str | None) -> bool:
    """Return True if a KPI card value represents 0/missing data that should be hidden."""
    s = (val or "").strip()
    return s in {"", "-", "0", "0건", "0%", "0.0%", "수집 0건", "확인 못 함", "미확인"}
