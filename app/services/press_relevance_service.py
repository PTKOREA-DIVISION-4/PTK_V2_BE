"""언론 기사 전처리: 보도일 읽기 + 브랜드와 무관한 기사 거르기.

장표에는 브랜드를 실제로 다룬 기사만 들어가야 한다. 무관한 기사가 섞였다는 사실을 장표에 적는 대신,
장표를 만들기 전에 여기서 걸러 낸다.
- 규칙: 목록·사이트맵 페이지, 브랜드 이름이 대회·행사 이름(예: 'OO배')에만 붙은 기사
- LLM: 규칙으로 못 거르는 경우(다른 회사가 주인공이고 브랜드는 경품·나열로만 나오는 기사 등)를 한 번의 묶음 호출로 판정
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import logging
import re
from typing import Any

from app.models.collection import RawSourceItem

logger = logging.getLogger(__name__)

# 검색 결과 요약문 맨 앞의 날짜: '2025. 5. 19. — 본문', '3일 전 — 본문'
_SNIPPET_ABS_DATE_RE = re.compile(r"^\s*(20\d{2})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?\s*[—–-]+\s*")
_SNIPPET_REL_DATE_RE = re.compile(r"^\s*(\d{1,3})\s*(분|시간|일|주)\s*전\s*[—–-]+\s*")
_ANY_DATE_RE = re.compile(r"(20\d{2})\s*[./-]\s*(\d{1,2})\s*[./-]\s*(\d{1,2})")
_URL_COMPACT_DATE_RE = re.compile(r"(?:^|[/?=&_-])(20[2-3]\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?=\D|$|\d{1,8}(?:\D|$))")


def _ymd(y: int, m: int, d: int) -> str | None:
    try:
        return datetime(y, m, d).strftime("%Y-%m-%d")
    except ValueError:
        return None


def extract_url_date(url: str | None) -> str | None:
    """기사 URL 경로·쿼리에 포함된 날짜('/2025/05/19/', '20250519')를 YYYY-MM-DD 로 읽는다."""
    if not url:
        return None
    s = str(url)
    m = _ANY_DATE_RE.search(s)
    if m:
        return _ymd(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m2 = _URL_COMPACT_DATE_RE.search(s)
    if m2:
        return _ymd(int(m2.group(1)), int(m2.group(2)), int(m2.group(3)))
    return None


def normalize_press_date(raw: Any) -> str | None:
    """'2025-05-19T…', '2025.5.19', '2025. 5. 19.' → '2025-05-19'. 날짜가 아니면 None."""
    if not raw:
        return None
    m = _ANY_DATE_RE.search(str(raw))
    if not m:
        return None
    return _ymd(int(m.group(1)), int(m.group(2)), int(m.group(3)))


def split_snippet_date(text: str | None, *, reference: datetime | None = None) -> tuple[str | None, str]:
    """요약문 앞의 날짜를 떼어 (보도일, 나머지 본문) 으로 돌려준다.

    '3일 전' 같은 상대 날짜는 기준 시각(reference, 보통 수집 시각)이 있을 때만 날짜로 바꾼다."""
    s = str(text or "")
    m = _SNIPPET_ABS_DATE_RE.match(s)
    if m:
        return _ymd(int(m.group(1)), int(m.group(2)), int(m.group(3))), s[m.end():].strip()
    m = _SNIPPET_REL_DATE_RE.match(s)
    if m:
        rest = s[m.end():].strip()
        if reference is None:
            return None, rest
        n, unit = int(m.group(1)), m.group(2)
        delta = {"분": timedelta(minutes=n), "시간": timedelta(hours=n), "일": timedelta(days=n), "주": timedelta(weeks=n)}[unit]
        return (reference - delta).strftime("%Y-%m-%d"), rest
    return None, s


def press_item_date(item: Any) -> str | None:
    """기사 보도일 (YYYY-MM-DD). 저장된 날짜 → 요약문 앞 날짜 → URL 날짜 순으로 찾는다."""
    meta = getattr(item, "metadata_json", None) or {}
    found = normalize_press_date(meta.get("published_date_raw"))
    if found:
        return found
    reference = getattr(item, "published_at", None)  # 수집 시각 (상대 날짜 기준)
    found, _ = split_snippet_date(getattr(item, "content", "") or "", reference=reference)
    if found:
        return found
    return extract_url_date(getattr(item, "source_url", None))


def format_press_date(ymd: str | None) -> str:
    """장표 표기: '2025.05.19'. 없으면 '-'."""
    return ymd.replace("-", ".") if ymd else "-"


# 목록·사이트맵·기자 페이지처럼 기사 한 편이 아닌 페이지
_LISTING_URL_TOKENS = ("sitemap", "/reporter", "/search", "/tag/", "/tags/", "/list.", "/list?", "/section/")
_LISTING_TITLE_TOKENS = ("사이트맵", "전체기사", "기사 목록", "검색 결과", "검색결과")
_REPORTER_TITLE_RE = re.compile(r"기자\s*[-|·]\s*\S+")
# 브랜드 이름 바로 뒤에 붙어 대회·행사 이름이 되는 말 (예: 'OO배 바둑', 'OO컵')
_SPONSOR_SUFFIX_RE = r"(?:배|컵)(?=$|[\s'\"‘’“”·,.:)\]]|세계|국제|바둑|대회|최강전|오픈|골프|여자|남자|프로)"


def is_listing_page(title: str, url: str | None) -> bool:
    t = (title or "").strip()
    u = (url or "").lower()
    if any(tok in u for tok in _LISTING_URL_TOKENS):
        return True
    if any(tok in t for tok in _LISTING_TITLE_TOKENS):
        return True
    return bool(_REPORTER_TITLE_RE.search(t))


def brand_only_as_event_name(blob: str, brand_names: list[str]) -> bool:
    """본문에 나온 브랜드 이름이 모두 'OO배'·'OO컵' 같은 대회·행사 이름의 일부일 때 True."""
    seen_any = False
    for b in (x.strip() for x in brand_names if x and x.strip()):
        mentions = [m.start() for m in re.finditer(re.escape(b), blob)]
        if not mentions:
            continue
        seen_any = True
        sponsor_hits = len(re.findall(re.escape(b) + _SPONSOR_SUFFIX_RE, blob))
        if sponsor_hits < len(mentions):
            return False
    return seen_any


def is_rule_off_topic(item: Any, brand_names: list[str]) -> bool:
    title = str(getattr(item, "title", "") or "")
    content = str(getattr(item, "content", "") or "")
    if is_listing_page(title, getattr(item, "source_url", None)):
        return True
    return brand_only_as_event_name(f"{title} {content}", brand_names)


async def filter_relevant_press(
    claude: Any,
    *,
    brand_names: list[str],
    product_name: str,
    industry: str,
    sources: list[RawSourceItem],
) -> list[RawSourceItem]:
    """언론 기사 중 브랜드를 실제로 다룬 것만 남긴다 (기사가 아닌 자료는 그대로 둔다)."""
    clean_brands = [b.strip() for b in brand_names if b and b.strip()]
    press = [s for s in sources if s.channel == "news_press"]
    if not press:
        return sources
    dropped: set[int] = {id(s) for s in press if is_rule_off_topic(s, clean_brands)}
    remaining = [s for s in press if id(s) not in dropped]

    if remaining and claude is not None and claude.is_configured():
        compact = [
            {
                "i": idx,
                "brand": str((s.metadata_json or {}).get("brand_name") or ""),
                "title": str(s.title or "")[:90],
                "snippet": split_snippet_date(s.content)[1][:160],
            }
            for idx, s in enumerate(remaining[:80])
        ]
        prompt = (
            f"브랜드 목록: {', '.join(clean_brands)} | 제품: {product_name} | 산업: {industry}\n"
            "아래 기사마다 'brand' 에 적힌 브랜드(또는 그 회사·제품·매장·캠페인) 자체를 다룬 기사인지 판정해줘.\n"
            "관련 없음(off_topic)으로 볼 것:\n"
            "- 브랜드 이름이 대회·행사·후원 명칭에만 들어간 기사 (예: 'OO배 바둑대회' 경기 결과)\n"
            "- 다른 회사·다른 제품이 주인공이고 브랜드는 경품·협찬·나열 중 하나로만 스쳐 지나가는 기사\n"
            "- 사이트맵·기자 목록·검색 결과처럼 기사 한 편이 아닌 페이지\n"
            "- 이름만 같은 다른 대상(동명 인물·지명 등)\n"
            "브랜드가 제품 출시·협업·매장·실적·마케팅·논란 등으로 기사의 주요 대상이면 관련 있음.\n\n"
            f"기사 목록:\n{json.dumps(compact, ensure_ascii=False)}\n\n"
            '반환 JSON 형식: {"off_topic": [관련 없는 기사의 i 번호들]}'
        )
        try:
            res = await claude.complete_json(
                system_prompt="You are a careful Korean news editor judging article relevance. Return RFC8259 JSON only.",
                user_prompt=prompt,
                max_tokens=800,
            )
            for raw_idx in res.get("off_topic") or []:
                try:
                    idx = int(raw_idx)
                except (TypeError, ValueError):
                    continue
                if 0 <= idx < len(compact):
                    dropped.add(id(remaining[idx]))
        except Exception as exc:  # LLM 판정이 실패해도 규칙으로 거른 결과는 쓴다
            logger.warning("Press relevance check failed, keeping rule-filtered articles: %s", exc)

    if dropped:
        logger.info("Excluded %d off-topic press articles before slide synthesis", len(dropped))
    return [s for s in sources if id(s) not in dropped]
