"""장표 빈칸 집중 재검색 (2차 검색).

장표를 다 만든 뒤 표 칸·핵심 지표 중 값이 빈 곳만 골라, 장표 제목·행·열·브랜드·기간으로 좁힌
웹 검색(Perplexity)을 한 번 더 한다. 빈칸마다 후보 답을 여러 개(최대 3개 출처) 받아 검증을 통과한
첫 후보만 채운다. 1차 후보가 모두 탈락한 칸만 질의를 바꿔(영문 표기·후기/리뷰/단점) 한 번 더 찾는다.
그래도 없으면 '-' 로 둔다. 지어내지 않는다.

검증(모두 맞아야 채움):
- 출처 URL 이 그 검색의 실제 인용 목록에 있다
- 출처 원문 문장(quote)이 있다
- 원문 문장에 빈칸의 대상이 나온다: 행이 브랜드면 그 브랜드(별칭·SNS 영문 핸들 포함),
  행이 브랜드가 아니면 장표 대상(자사·경쟁사 브랜드나 제품)과 행 이름의 핵심어가 함께 나온다
- 답의 숫자가 원문 문장에 모두 있다
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.models.base import utcnow_naive
from app.models.collection import RawSourceItem
from app.models.factbook import SlideDraft
from app.models.project import Project
from app.services.deck_sections import is_missing_value
from app.services.project_labels import market_label
from app.services.text_cleanup import sanitize_source_url

logger = logging.getLogger(__name__)

# 빈칸을 찾지 않는 장표: 표지·목차·구분 장표·부록(출처 목록·데이터 공백은 그 자체가 목록)
SKIP_SLIDE_TYPES = frozenset({"COVER", "INDEX", "SECTION_DIVIDER", "APPENDIX_SOURCES", "DATA_GAP"})
# 판단·제언 칸은 웹 검색으로 채울 수 있는 사실이 아니라서 건드리지 않는다
JUDGEMENT_HEADER_RE = re.compile(r"시사점|의미|대응|방향|할 일|제언|과제|전략|출처|URL|링크", re.IGNORECASE)

MAX_GAPS_PER_SLIDE = 8
MAX_GAPS_PER_DECK = 48
MAX_CANDIDATES = 3
# 비용 상한: 1차 묶음 질의는 빈칸 있는 장표당 1회, 재질의는 장표당 1회·덱당 아래 수까지
MAX_FIRST_CALLS_PER_DECK = 12
MAX_RETRY_CALLS_PER_DECK = 8
MAX_VALUE_CHARS = 60

NUMBER_RE = re.compile(r"\d[\d,.]*")
TOKEN_SPLIT_RE = re.compile(r"[\s·,/()\[\]'\"\-–—:|]+")
GENERIC_HANDLE_WORDS = frozenset(
    {"official", "korea", "kr", "kor", "store", "shop", "global", "brand", "the", "mall", "online", "channel", "tv"}
)
GENERIC_ROW_WORDS = frozenset({"브랜드", "제품", "기타", "주요", "전체", "평균", "기준", "합계"})

# 탈락 사유
R_NO_ANSWER = "답 없음"
R_BAD_VALUE = "값이 비었거나 너무 김"
R_BAD_URL = "출처가 검색 인용 목록에 없음"
R_NO_QUOTE = "원문 문장 없음"
R_NO_SUBJECT = "원문에 대상 브랜드·제품 없음"
R_NO_ROW_TOPIC = "원문에 행 주제 없음"
R_NUMBER = "숫자가 원문에 없음"
R_UNSUPPORTED = "원문이 값 내용을 뒷받침하지 않음"


@dataclass
class Gap:
    gap_id: str
    slide: SlideDraft
    kind: str  # "table" | "kpi"
    row_label: str
    header: str
    row_idx: int = 0
    col_idx: int = 0
    # 원문에 하나라도 나와야 하는 대상 표기들(브랜드·별칭·영문 핸들, 또는 장표 대상)
    subjects: list[str] = field(default_factory=list)
    # 행이 브랜드가 아닐 때 원문에 함께 나와야 하는 행 핵심어
    row_topics: list[str] = field(default_factory=list)
    english_alias: str = ""


@dataclass
class GapFillResult:
    attempted: int = 0
    filled: int = 0
    left_blank: int = 0
    first_calls: int = 0
    retry_calls: int = 0
    filled_on_retry: int = 0
    rejections: Counter = field(default_factory=Counter)
    evidence: list[RawSourceItem] = field(default_factory=list)


def _tokens(text: str) -> list[str]:
    return [t for t in TOKEN_SPLIT_RE.split(text or "") if len(t) >= 2]


def brand_aliases(project: Project) -> dict[str, list[str]]:
    """브랜드 이름 → 원문에서 찾을 표기들 (괄호 안 표기, 공백 없는 표기, SNS 핸들의 영문 단어)."""
    brands: list[tuple[str, str]] = [(project.brand_name, project.product_name)] + [
        (c.brand_name, c.product_name or "") for c in (project.competitors or [])
    ]
    aliases: dict[str, list[str]] = {}
    for brand, _product in brands:
        names = {brand.strip(), brand.replace(" ", "")}
        names.update(t for t in _tokens(brand) if len(t) >= 2)
        aliases[brand] = sorted(n for n in names if n)
    for acc in getattr(project, "sns_accounts", None) or []:
        label = str(getattr(acc, "brand_label", "") or "")
        owner = next((b for b in aliases if b in label or label in b), None)
        if not owner:
            continue
        handle = str(getattr(acc, "handle", "") or "").lstrip("@").lower()
        words = [w for w in re.split(r"[._\-]+", handle) if w and w.isascii()]
        core = [w for w in words if w not in GENERIC_HANDLE_WORDS]
        # 'lead.vault' → 'leadvault' 처럼 붙인 표기와, 일반어가 아닌 6자 이상 단어만 쓴다 ('lead'·'vault' 같은 흔한 단어 제외)
        if len(core) > 1:
            aliases[owner].append("".join(core))
        aliases[owner].extend(w for w in core if len(w) >= 6)
    return aliases


def _row_brand(row_label: str, aliases: dict[str, list[str]]) -> str | None:
    low = row_label.lower()
    for brand, names in aliases.items():
        if any(n.lower() in low for n in names if len(n) >= 2):
            return brand
    return None


def _target_subjects(project: Project, aliases: dict[str, list[str]]) -> list[str]:
    subjects = {project.product_name.strip()}
    subjects.update(_tokens(project.product_name))
    for names in aliases.values():
        subjects.update(names)
    return sorted(s for s in subjects if len(s) >= 2)


def find_gaps(
    slides: list[SlideDraft], *, project: Project | None = None, max_gaps: int = MAX_GAPS_PER_DECK
) -> list[Gap]:
    """표 칸·핵심 지표 중 행 이름·열 이름은 있는데 값이 빈 곳. project 를 주면 칸마다 검증 대상도 정한다."""
    aliases = brand_aliases(project) if project is not None else {}
    targets = _target_subjects(project, aliases) if project is not None else []
    gaps: list[Gap] = []

    def _make(slide: SlideDraft, kind: str, row_label: str, header: str, r: int, c: int) -> Gap:
        brand = _row_brand(row_label, aliases) if aliases else None
        if brand:
            subjects = list(aliases[brand])
            topics: list[str] = []
            english = next((a for a in subjects if a.isascii()), "")
        else:
            subjects = list(targets)
            topics = [t for t in _tokens(row_label) if t not in GENERIC_ROW_WORDS]
            english = ""
        return Gap(
            gap_id=f"g{len(gaps) + 1}", slide=slide, kind=kind, row_label=row_label, header=header,
            row_idx=r, col_idx=c, subjects=subjects, row_topics=topics, english_alias=english,
        )

    for slide in slides:
        if slide.slide_type in SKIP_SLIDE_TYPES:
            continue
        per_slide = 0
        tbl = slide.table_json if isinstance(slide.table_json, dict) else None
        if tbl:
            headers = [str(h or "") for h in (tbl.get("headers") or [])]
            for r_idx, row in enumerate(tbl.get("rows") or []):
                if not isinstance(row, list) or not row or is_missing_value(row[0]):
                    continue
                for c_idx in range(1, len(headers)):
                    header = headers[c_idx]
                    if not header or JUDGEMENT_HEADER_RE.search(header):
                        continue
                    cell = row[c_idx] if c_idx < len(row) else ""
                    if not is_missing_value(cell):
                        continue
                    if per_slide >= MAX_GAPS_PER_SLIDE or len(gaps) >= max_gaps:
                        break
                    gaps.append(_make(slide, "table", str(row[0]), header, r_idx, c_idx))
                    per_slide += 1
        for k_idx, kpi in enumerate(slide.kpi_cards_json or []):
            label = str((kpi or {}).get("label") or "").strip()
            if not label or not is_missing_value(kpi.get("value")):
                continue
            if per_slide >= MAX_GAPS_PER_SLIDE or len(gaps) >= max_gaps:
                break
            gaps.append(_make(slide, "kpi", label, "값", k_idx, 0))
            per_slide += 1
    return gaps


def _gap_line(g: Gap, *, retry: bool) -> str:
    what = f"'{g.row_label}'의 '{g.header}'" if g.kind == "table" else f"지표 '{g.row_label}'의 값"
    if retry:
        hint = f" (영문 표기 '{g.english_alias}'로도 검색, 후기·리뷰·단점 글 포함)" if g.english_alias else " (후기·리뷰·단점 글 포함)"
        return f"- id={g.gap_id}: {what}{hint}"
    return f"- id={g.gap_id}: {what}"


def build_prompt(project: Project, slide: SlideDraft, gaps: list[Gap], *, retry: bool = False) -> str:
    period = f"{project.period_start.isoformat()} ~ {project.period_end.isoformat()}"
    competitors = ", ".join(c.brand_name for c in project.competitors) or "-"
    intro = (
        "앞선 검색에서 출처를 확인하지 못한 칸이다. 검색어를 바꿔(브랜드 영문 표기, '후기', '리뷰', '단점', '사용기') 다시 찾아줘.\n"
        if retry
        else ""
    )
    return (
        f"한국 시장 팩트북 장표 '{slide.title}'의 빈 칸을 웹 검색으로 채우려고 한다.\n{intro}"
        f"자사: {project.brand_name} {project.product_name} / 경쟁사: {competitors} / 제품 카테고리: {market_label(project)} / 업종: {project.industry_category} / 기간: {period}\n"
        "빈 칸 목록:\n" + "\n".join(_gap_line(g, retry=retry) for g in gaps) + "\n"
        "규칙:\n"
        "1) 검색으로 찾은 문서에 직접 적힌 내용만 쓴다. 추측·일반론·다른 브랜드 이야기 금지.\n"
        f"2) 칸마다 서로 다른 출처로 후보를 최대 {MAX_CANDIDATES}개 준다.\n"
        "3) value 는 장표에 넣을 40자 이내 짧은 명사형 표현. 숫자는 원문에 있는 그대로.\n"
        "4) quote 는 근거 문서의 원문 문장을 그대로 옮기고, 그 문장에 해당 브랜드(또는 제품) 이름과 value 의 내용이 함께 들어 있어야 한다.\n"
        "5) 확인하지 못한 칸은 candidates 를 빈 배열로 둔다.\n"
        'JSON 만 답한다: {"answers":[{"id":"g1","candidates":[{"value":"...","source_url":"https://...","quote":"..."}]}]}'
    )


def parse_answers(content: str) -> dict[str, list[dict[str, Any]]]:
    """응답 본문의 JSON 에서 칸 id → 후보 목록. 예전 단일 답 형식({id,value,...})도 받는다."""
    text = (content or "").strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return {}
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return {}
    answers = data.get("answers") if isinstance(data, dict) else None
    out: dict[str, list[dict[str, Any]]] = {}
    for a in answers if isinstance(answers, list) else []:
        if not isinstance(a, dict):
            continue
        cands = a.get("candidates")
        if isinstance(cands, list):
            out[str(a.get("id"))] = [c for c in cands if isinstance(c, dict)][:MAX_CANDIDATES]
        elif a.get("value") is not None:
            out[str(a.get("id"))] = [a]
    return out


def _digits(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in NUMBER_RE.findall(text or "")}


def _supports(value: str, quote: str) -> bool:
    """값의 내용어(2자 이상) 중 하나라도 원문에 나오는지. 한국어 활용형을 고려해 앞 두 글자로 본다."""
    low = quote.lower()
    words = [w for w in _tokens(value) if not NUMBER_RE.fullmatch(w)]
    if not words:
        return True  # 숫자만 있는 값은 숫자 검증으로 충분
    return any(w[:2].lower() in low for w in words)


def _mentions(text: str, words: list[str]) -> bool:
    low = text.lower()
    return any(w.lower() in low for w in words if w)


def check_candidate(
    cand: dict[str, Any], cited_urls: set[str], gap: Gap
) -> tuple[tuple[str, str, str] | None, str]:
    """후보 하나를 검증해 ((value, url, quote) 또는 None, 탈락 사유)."""
    value = re.sub(r"\s+", " ", str(cand.get("value") or "")).strip()
    url = str(cand.get("source_url") or "").strip()
    quote = re.sub(r"\s+", " ", str(cand.get("quote") or "")).strip()
    if not value or is_missing_value(value) or len(value) > MAX_VALUE_CHARS:
        return None, R_BAD_VALUE
    if not url.startswith(("http://", "https://")) or url.rstrip("/") not in cited_urls:
        return None, R_BAD_URL
    if not quote:
        return None, R_NO_QUOTE
    if gap.subjects and not _mentions(quote, gap.subjects):
        return None, R_NO_SUBJECT
    if gap.row_topics and not _mentions(quote, gap.row_topics):
        return None, R_NO_ROW_TOPIC
    if not _digits(value) <= _digits(quote):
        return None, R_NUMBER
    if not _supports(value, quote):
        return None, R_UNSUPPORTED
    return (value, url, quote), ""


def _cited_urls(res: dict[str, Any]) -> set[str]:
    urls = {str(u).rstrip("/") for u in (res.get("citations") or []) if u}
    for sr in res.get("search_results") or []:
        if isinstance(sr, dict) and sr.get("url"):
            urls.add(str(sr["url"]).rstrip("/"))
    return urls


def _apply(gap: Gap, value: str) -> None:
    slide = gap.slide
    if gap.kind == "table":
        tbl = dict(slide.table_json or {})
        rows = [list(r) for r in (tbl.get("rows") or [])]
        row = rows[gap.row_idx]
        while len(row) <= gap.col_idx:
            row.append("-")
        row[gap.col_idx] = value
        tbl["rows"] = rows
        slide.table_json = tbl
    else:
        kpis = [dict(k) for k in (slide.kpi_cards_json or [])]
        kpis[gap.row_idx]["value"] = value
        slide.kpi_cards_json = kpis


async def fill_gaps(
    *,
    project: Project,
    slides: list[SlideDraft],
    research: Callable[..., Awaitable[dict[str, Any]]],
    on_progress: Callable[[str], Awaitable[None]] | None = None,
) -> GapFillResult:
    """빈칸을 장표별로 묶어 검색하고, 검증된 후보만 채운다. 탈락 칸만 질의를 바꿔 한 번 더. slides 는 제자리에서 바뀐다."""
    gaps = find_gaps(slides, project=project)
    result = GapFillResult(attempted=len(gaps))
    if not gaps:
        return result

    by_slide: dict[int, list[Gap]] = {}
    for g in gaps:
        by_slide.setdefault(id(g.slide), []).append(g)
    groups = list(by_slide.values())[:MAX_FIRST_CALLS_PER_DECK]
    retry_budget = MAX_RETRY_CALLS_PER_DECK
    budget_lock = asyncio.Lock()
    done = 0

    async def _ask(slide: SlideDraft, group: list[Gap], *, retry: bool) -> list[Gap]:
        """질의 1회 → 검증 통과한 칸은 채우고, 못 채운 칸 목록을 돌려준다."""
        label = "재검색" if retry else "빈칸 보강"
        try:
            res = await research(
                topic_title=f"[{label}] {slide.title}"[:200],
                query_prompt=build_prompt(project, slide, group, retry=retry),
            )
        except Exception as exc:  # 한 장표 실패가 나머지를 막지 않게
            logger.warning("gap fill search failed for %s: %s", slide.title, exc)
            res = {}
        answers = parse_answers(str(res.get("content") or ""))
        cited = _cited_urls(res)
        missed: list[Gap] = []
        for g in group:
            cands = answers.get(g.gap_id) or []
            if not cands:
                result.rejections[R_NO_ANSWER] += 1
                missed.append(g)
                continue
            chosen = None
            for cand in cands:
                ok, reason = check_candidate(cand, cited, g)
                if ok:
                    chosen = ok
                    break
                result.rejections[reason] += 1
            if not chosen:
                missed.append(g)
                continue
            value, url, quote = chosen
            _apply(g, value)
            result.filled += 1
            if retry:
                result.filled_on_retry += 1
            result.evidence.append(
                RawSourceItem(
                    project_id=project.id,
                    section_code=slide.section_code,
                    provider="PERPLEXITY",
                    channel="gap_fill",
                    title=f"{g.row_label} · {g.header}"[:480],
                    content=quote,
                    source_url=sanitize_source_url(url),
                    published_at=utcnow_naive(),
                    evidence_quote=quote[:500],
                    highlight_spans=[],
                    sentiment="NEUTRAL",
                    review_status="PENDING",
                    metadata_json={"slide_title": slide.title, "filled_value": value, "retry": retry},
                )
            )
        return missed

    async def _one(group: list[Gap]) -> None:
        nonlocal done, retry_budget
        slide = group[0].slide
        result.first_calls += 1
        missed = await _ask(slide, group, retry=False)
        if missed:
            async with budget_lock:
                allowed = retry_budget > 0
                if allowed:
                    retry_budget -= 1
            if allowed:
                result.retry_calls += 1
                missed = await _ask(slide, missed, retry=True)
        done += 1
        if on_progress:
            filled_here = len(group) - len(missed)
            await on_progress(f"'{slide.title[:30]}' 빈칸 {len(group)}개 중 {filled_here}개 채움 ({done}/{len(groups)}장)")

    await asyncio.gather(*(_one(group) for group in groups))
    result.left_blank = result.attempted - result.filled
    return result
