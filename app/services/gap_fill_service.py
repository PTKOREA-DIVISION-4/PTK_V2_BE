"""장표 빈칸 집중 재검색 (2차 검색).

장표를 다 만든 뒤 표 칸·핵심 지표 중 값이 빈 곳만 골라, 장표 제목·행·열·브랜드·기간으로 좁힌
웹 검색(Perplexity)을 한 번 더 한다. 출처 URL 과 원문 문장이 함께 확인된 답만 채우고,
그래도 없으면 '-' 로 둔다. 지어내지 않는다(숫자는 원문 문장에 있는 것만).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.models.collection import RawSourceItem
from app.models.factbook import SlideDraft
from app.models.project import Project
from app.services.deck_sections import is_missing_value
from app.models.base import utcnow_naive

logger = logging.getLogger(__name__)

# 빈칸을 찾지 않는 장표: 표지·목차·구분 장표·부록(출처 목록·데이터 공백은 그 자체가 목록)
SKIP_SLIDE_TYPES = frozenset({"COVER", "INDEX", "SECTION_DIVIDER", "APPENDIX_SOURCES", "DATA_GAP"})
# 판단·제언 칸은 웹 검색으로 채울 수 있는 사실이 아니라서 건드리지 않는다
JUDGEMENT_HEADER_RE = re.compile(r"시사점|의미|대응|방향|할 일|제언|과제|전략|출처|URL|링크", re.IGNORECASE)
MAX_GAPS_PER_SLIDE = 8
MAX_GAPS_PER_DECK = 48
MAX_VALUE_CHARS = 60

NUMBER_RE = re.compile(r"\d[\d,.]*")


@dataclass
class Gap:
    gap_id: str
    slide: SlideDraft
    kind: str  # "table" | "kpi"
    row_label: str
    header: str
    row_idx: int = 0
    col_idx: int = 0


@dataclass
class GapFillResult:
    attempted: int = 0
    filled: int = 0
    left_blank: int = 0
    evidence: list[RawSourceItem] = field(default_factory=list)


def find_gaps(slides: list[SlideDraft], *, max_gaps: int = MAX_GAPS_PER_DECK) -> list[Gap]:
    """표 칸·핵심 지표 중 행 이름·열 이름은 있는데 값이 빈 곳."""
    gaps: list[Gap] = []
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
                    gaps.append(
                        Gap(
                            gap_id=f"g{len(gaps) + 1}",
                            slide=slide,
                            kind="table",
                            row_label=str(row[0]),
                            header=header,
                            row_idx=r_idx,
                            col_idx=c_idx,
                        )
                    )
                    per_slide += 1
        for k_idx, kpi in enumerate(slide.kpi_cards_json or []):
            label = str((kpi or {}).get("label") or "").strip()
            if not label or not is_missing_value(kpi.get("value")):
                continue
            if per_slide >= MAX_GAPS_PER_SLIDE or len(gaps) >= max_gaps:
                break
            gaps.append(
                Gap(gap_id=f"g{len(gaps) + 1}", slide=slide, kind="kpi", row_label=label, header="값", row_idx=k_idx)
            )
            per_slide += 1
    return gaps


def build_prompt(project: Project, slide: SlideDraft, gaps: list[Gap]) -> str:
    period = f"{project.period_start.isoformat()} ~ {project.period_end.isoformat()}"
    lines = [
        f"- id={g.gap_id}: '{g.row_label}'의 '{g.header}'" if g.kind == "table" else f"- id={g.gap_id}: 지표 '{g.row_label}'의 값"
        for g in gaps
    ]
    competitors = ", ".join(c.brand_name for c in project.competitors) or "-"
    return (
        f"한국 시장 팩트북 장표 '{slide.title}'의 빈 칸을 웹 검색으로 채우려고 한다.\n"
        f"자사: {project.brand_name} {project.product_name} / 경쟁사: {competitors} / 업종: {project.industry_category} / 기간: {period}\n"
        "빈 칸 목록:\n" + "\n".join(lines) + "\n"
        "규칙:\n"
        "1) 검색으로 찾은 문서에 직접 적힌 내용만 쓴다. 추측·일반론·다른 브랜드 이야기 금지.\n"
        "2) value 는 장표에 넣을 40자 이내 짧은 명사형 표현. 숫자는 원문에 있는 그대로.\n"
        "3) quote 는 그 근거가 된 출처 문서의 원문 문장을 그대로 옮긴다.\n"
        "4) 확인하지 못한 칸은 value 를 null 로 둔다.\n"
        "JSON 만 답한다: {\"answers\":[{\"id\":\"g1\",\"value\":\"...\",\"source_url\":\"https://...\",\"quote\":\"...\"}]}"
    )


def parse_answers(content: str) -> list[dict[str, Any]]:
    """응답 본문에서 JSON 객체를 꺼낸다 (코드 블록·앞뒤 설명이 붙어도)."""
    text = (content or "").strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return []
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return []
    answers = data.get("answers") if isinstance(data, dict) else None
    return [a for a in answers if isinstance(a, dict)] if isinstance(answers, list) else []


def _digits(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in NUMBER_RE.findall(text or "")}


def accept_answer(answer: dict[str, Any], cited_urls: set[str]) -> tuple[str, str, str] | None:
    """출처가 실제 검색 결과에 있고, 숫자가 원문 문장과 맞는 답만 (value, url, quote) 로 돌려준다."""
    value = re.sub(r"\s+", " ", str(answer.get("value") or "")).strip()
    url = str(answer.get("source_url") or "").strip()
    quote = re.sub(r"\s+", " ", str(answer.get("quote") or "")).strip()
    if not value or is_missing_value(value) or len(value) > MAX_VALUE_CHARS:
        return None
    if not url.startswith(("http://", "https://")) or not quote:
        return None
    if url.rstrip("/") not in cited_urls:
        return None
    if not _digits(value) <= _digits(quote):
        return None
    return value, url, quote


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
    """빈칸을 장표별로 묶어 한 번씩 검색하고, 검증된 답만 채운다. slides 는 제자리에서 바뀐다."""
    gaps = find_gaps(slides)
    result = GapFillResult(attempted=len(gaps))
    if not gaps:
        return result

    by_slide: dict[int, list[Gap]] = {}
    for g in gaps:
        by_slide.setdefault(id(g.slide), []).append(g)

    done = 0

    async def _one(group: list[Gap]) -> None:
        nonlocal done
        slide = group[0].slide
        try:
            res = await research(
                topic_title=f"[빈칸 보강] {slide.title}"[:200],
                query_prompt=build_prompt(project, slide, group),
            )
        except Exception as exc:  # 한 장표 실패가 나머지를 막지 않게
            logger.warning("gap fill search failed for %s: %s", slide.title, exc)
            res = {}
        answers = {str(a.get("id")): a for a in parse_answers(str(res.get("content") or ""))}
        cited = _cited_urls(res)
        filled_here = 0
        for g in group:
            ok = accept_answer(answers.get(g.gap_id, {}), cited)
            if not ok:
                continue
            value, url, quote = ok
            _apply(g, value)
            filled_here += 1
            result.evidence.append(
                RawSourceItem(
                    project_id=project.id,
                    section_code=slide.section_code,
                    provider="PERPLEXITY",
                    channel="gap_fill",
                    title=f"[빈칸 보강] {g.row_label} · {g.header}"[:480],
                    content=quote,
                    source_url=url,
                    published_at=utcnow_naive(),
                    evidence_quote=quote[:500],
                    highlight_spans=[],
                    sentiment="NEUTRAL",
                    review_status="PENDING",
                    metadata_json={"slide_title": slide.title, "filled_value": value},
                )
            )
        result.filled += filled_here
        done += 1
        if on_progress:
            await on_progress(f"'{slide.title[:30]}' 빈칸 {len(group)}개 중 {filled_here}개 채움 ({done}/{len(by_slide)}장)")

    await asyncio.gather(*(_one(group) for group in by_slide.values()))
    result.left_blank = result.attempted - result.filled
    return result
