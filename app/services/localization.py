"""Output localization dictionary, numeric precision standardization, and ellipsis-free trimming."""
from __future__ import annotations

import re
from urllib.parse import urlparse

LOCALIZATION_MAP: dict[str, str] = {
    # Section codes
    "0_OVERVIEW": "0. 핵심 요약",
    "1_OWN": "1. 자사 분석",
    "2_MARKET": "2. 시장 분석",
    "3_COMPETITOR": "3. 경쟁사 분석",
    "4_CONSUMER": "4. 소비자 분석",
    "5_TREND_BENCHMARK": "5. 트렌드 동향 분석",
    "5_SUMMARY_CONCLUSION": "6. 현황 요약·결론",
    # Channels / Providers
    "naver_blog": "네이버 블로그",
    "naver_cafe": "네이버 카페",
    "naver_kin": "네이버 지식iN",
    "web_blog": "블로그",
    "web_youtube": "유튜브",
    "web_news": "언론 보도",
    "web_community": "해외·SNS 커뮤니티",
    "web_document": "웹 문서",
    "community_web": "웹 문서",
    "instagram": "인스타그램",
    "youtube": "유튜브",
    "tiktok": "틱톡",
    "x": "X",
    "facebook": "페이스북",
    "reddit": "레딧",
    "gap_fill": "추가 검색",
    "theqoo": "더쿠",
    "dcinside": "디시인사이드",
    "fmkorea": "에펨코리아",
    "clien": "클리앙",
    "news_press": "언론 보도",
    "perplexity_research": "산업 리서치",
    "kosis_stats": "통계청 KOSIS",
    "instagram_profile": "인스타그램 공식",
    "youtube_profile": "유튜브 공식",
    "tiktok_profile": "틱톡 공식",
    "x_profile": "X 공식",
    "facebook_profile": "페이스북 공식",
    # Platforms
    "INSTAGRAM": "인스타그램",
    "YOUTUBE": "유튜브",
    "TIKTOK": "틱톡",
    "X": "X",
    "FACEBOOK": "페이스북",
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

# 일반 웹 검색 결과를 주소(도메인)로 나누는 기준. 순서대로 먼저 맞는 것을 쓴다.
_WEB_CHANNEL_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("dcinside", ("dcinside.com",)),
    ("fmkorea", ("fmkorea.com",)),
    ("theqoo", ("theqoo.net",)),
    ("clien", ("clien.net",)),
    ("naver_blog", ("blog.naver.com", "m.blog.naver.com")),
    ("naver_cafe", ("cafe.naver.com", "m.cafe.naver.com")),
    ("naver_kin", ("kin.naver.com",)),
    ("web_youtube", ("youtube.com", "youtu.be")),
    (
        "web_blog",
        ("tistory.com", "brunch.co.kr", "velog.io", "egloos.com", "blog.daum.net", "medium.com", "blogspot.com", "wordpress.com"),
    ),
    (
        "web_community",
        ("reddit.com", "facebook.com", "instagram.com", "threads.net", "x.com", "twitter.com", "quora.com", "tiktok.com"),
    ),
    (
        "web_news",
        (
            "news.naver.com", "n.news.naver.com", "v.daum.net", "mk.co.kr", "hankyung.com", "edaily.co.kr", "yna.co.kr",
            "chosun.com", "joongang.co.kr", "donga.com", "hani.co.kr", "khan.co.kr", "mt.co.kr", "sedaily.com",
            "fnnews.com", "heraldcorp.com", "asiae.co.kr", "newsis.com", "news1.kr", "etnews.com", "zdnet.co.kr",
            "kmib.co.kr", "segye.com", "seoul.co.kr", "munhwa.com", "hankookilbo.com", "ytn.co.kr", "sbs.co.kr",
            "kbs.co.kr", "imbc.com", "jtbc.co.kr", "businesspost.co.kr", "dt.co.kr", "ajunews.com", "inews24.com",
            "biz.chosun.com", "businessnews.chosun.com", "wowtv.co.kr", "nocutnews.co.kr", "ohmynews.com",
            "fashionbiz.co.kr", "fashionn.com", "thebell.co.kr", "bloter.net", "economist.co.kr", "mbn.co.kr",
        ),
    ),
)


def classify_web_url(url: str | None) -> str:
    """검색으로 찾은 일반 웹 문서를 주소로 분류한다 (블로그·유튜브·언론·지식iN·커뮤니티·웹 문서)."""
    raw = (url or "").strip().lower()
    if not raw:
        return "web_document"
    try:
        host = (urlparse(raw if "://" in raw else f"https://{raw}").hostname or "").removeprefix("www.")
    except ValueError:
        host = ""
    for key, domains in _WEB_CHANNEL_RULES:
        if any(host == d or host.endswith(f".{d}") for d in domains):
            return key
    if host.startswith("news.") or ".news." in host:
        return "web_news"
    return "web_document"


def refine_channel(channel: str | None, url: str | None) -> str:
    """예전에 일반 웹 결과를 한 덩어리(community_web)로 저장한 자료를 주소로 다시 분류한다."""
    ch = (channel or "").strip()
    if ch in {"", "community_web"}:
        return classify_web_url(url)
    return ch


# 부록 출처 표의 '자료명'에 쓸 사이트 이름 (페이지 제목을 모를 때)
_SITE_NAMES: dict[str, str] = {
    "mk.co.kr": "매일경제", "hankyung.com": "한국경제", "edaily.co.kr": "이데일리", "yna.co.kr": "연합뉴스",
    "chosun.com": "조선일보", "biz.chosun.com": "조선비즈", "joongang.co.kr": "중앙일보", "donga.com": "동아일보",
    "hani.co.kr": "한겨레", "khan.co.kr": "경향신문", "mt.co.kr": "머니투데이", "sedaily.com": "서울경제",
    "fnnews.com": "파이낸셜뉴스", "heraldcorp.com": "헤럴드경제", "asiae.co.kr": "아시아경제", "newsis.com": "뉴시스",
    "news1.kr": "뉴스1", "etnews.com": "전자신문", "zdnet.co.kr": "지디넷코리아", "news.naver.com": "네이버 뉴스",
    "blog.naver.com": "네이버 블로그", "cafe.naver.com": "네이버 카페", "kin.naver.com": "네이버 지식iN",
    "youtube.com": "유튜브", "tistory.com": "티스토리 블로그", "brunch.co.kr": "브런치", "velog.io": "벨로그",
    "namu.wiki": "나무위키", "wikipedia.org": "위키백과", "reddit.com": "레딧", "facebook.com": "페이스북",
    "instagram.com": "인스타그램", "kosis.kr": "통계청 KOSIS", "statista.com": "Statista",
    "coupang.com": "쿠팡", "smartstore.naver.com": "네이버 스마트스토어", "musinsa.com": "무신사",
}


def site_name(url: str | None) -> str:
    """주소 → 사람이 읽는 사이트 이름 (모르는 곳은 도메인)."""
    try:
        host = (urlparse((url or "").strip()).hostname or "").lower().removeprefix("www.").removeprefix("m.")
    except ValueError:
        return "-"
    if not host:
        return "-"
    for domain, name in sorted(_SITE_NAMES.items(), key=lambda kv: -len(kv[0])):
        if host == domain or host.endswith(f".{domain}"):
            return name
    return host


def channel_label(channel: str | None) -> str:
    """장표에 보이는 채널 이름 (내부 키 → 한글 이름). 모르는 값은 '웹 문서'."""
    ch = (channel or "").strip()
    if not ch:
        return "웹 문서"
    if ch in LOCALIZATION_MAP:
        return LOCALIZATION_MAP[ch]
    if ch.lower() in LOCALIZATION_MAP:
        return LOCALIZATION_MAP[ch.lower()]
    if re.fullmatch(r"[a-z0-9_]+", ch):
        return "웹 문서"
    return ch


# 한 글자 키(예: 채널 "x")는 본문의 "3 x 5" 같은 글자까지 바꾸므로 텍스트 치환에서는 뺀다 (channel_label 로만 쓴다)
_LOCALIZE_KEYS_SORTED = sorted((k for k in LOCALIZATION_MAP if len(k) > 1), key=len, reverse=True)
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
