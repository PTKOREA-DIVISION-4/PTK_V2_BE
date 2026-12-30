"""장표별 근거 지도 (#132).

장표 요소(차트·표·핵심 발견)마다 어떤 성격의 데이터(정량/정성)를 어떤 방법으로 썼고,
어떤 수집 원문을 직접 썼는지(source_ids)·AI 작성 때 참고로 줬는지(reference_source_ids)를 남긴다.
각주도 이 지도로 요소별로 나눠 쓴다. 지금은 소비자 섹션 장표만 채운다.
"""

from __future__ import annotations

from typing import Any

from app.models.collection import RawSourceItem
from app.models.factbook import FactItem, SlideDraft
from app.schemas.common import SectionCode

ELEMENT_CHART = "CHART"
ELEMENT_TABLE = "TABLE"
ELEMENT_BULLETS = "BULLETS"

DATA_QUANT = "QUANT"
DATA_QUAL = "QUAL"

AI_SUMMARY_METHOD = "AI 가 소비자 인식 리서치와 소비자 게시글을 참고해 요약"

# 장표 본문에 그려지지 않는 메타 자산 (차트 유무 판단에서 뺀다)
_META_ASSETS = {"READING_GUIDE", "SLIDE_STYLE", "EVIDENCE_INDEX"}

# 소비자 발화(VOC)가 아닌 원문: 리서치 보고서·빈칸 보강 근거
_NON_VOC_PROVIDERS = {"PERPLEXITY", "KOSIS"}
_NON_VOC_CHANNELS = {"perplexity_research", "gap_fill"}


def is_voc_source(src: RawSourceItem) -> bool:
    """소비자가 직접 쓴 게시글(블로그·카페·커뮤니티 등)인지. 리서치 보고서는 VOC 집계에서 뺀다."""
    return (src.provider or "").upper() not in _NON_VOC_PROVIDERS and (src.channel or "") not in _NON_VOC_CHANNELS


def is_research_source(src: RawSourceItem) -> bool:
    return (src.provider or "").upper() == "PERPLEXITY" and (src.channel or "") == "perplexity_research"


def _ids(items: list[Any]) -> list[str]:
    out: list[str] = []
    for it in items:
        sid = str(getattr(it, "id", "") or "")
        if sid and sid not in out:
            out.append(sid)
    return out


def evidence_group(
    *,
    element: str,
    label: str,
    data_type: str,
    method: str,
    sources: list[RawSourceItem] | None = None,
    reference_sources: list[RawSourceItem] | None = None,
    ai_written: bool = False,
    method_short: str | None = None,
    ai_reference_sources: list[RawSourceItem] | None = None,
) -> dict[str, Any]:
    """ai_reference_sources: AI 가 이 요소를 다시 쓰면 참고 자료가 될 원문 (그때 reference_source_ids 로 옮긴다)."""
    return {
        "element": element,
        "label": label,
        "data_type": data_type,
        "method": method,
        "method_short": method_short,
        "ai_written": ai_written,
        "source_ids": _ids(sources or []),
        "reference_source_ids": _ids(reference_sources or []),
        "pending_reference_ids": _ids(ai_reference_sources or []),
    }


def consumer_ai_reference_sources(
    sources: list[RawSourceItem], consumer_facts: list[FactItem]
) -> list[RawSourceItem]:
    """소비자 AI 합성 배치에 주는 자료와 같은 범위: 소비자·자사 리서치 + 소비자 VOC 팩트의 원문 (최대 24건)."""
    by_id = {s.id: s for s in sources if s.id}
    research = [
        s
        for s in sources
        if is_research_source(s) and s.section_code in {SectionCode.CONSUMER.value, SectionCode.OWN.value}
    ]
    voc: list[RawSourceItem] = []
    for f in consumer_facts[:24]:
        src = by_id.get(f.source_item_id or "")
        if src is not None and src not in voc:
            voc.append(src)
    return [*research, *voc]


def mark_ai_written(slide: SlideDraft, element: str, *, method: str) -> None:
    """AI 가 그 요소를 다시 썼으면: 정성, 직접 인용 대신 참고 자료 기준으로 바꾼다."""
    groups = list(slide.evidence_map_json or [])
    changed = False
    for g in groups:
        if isinstance(g, dict) and g.get("element") == element and not g.get("ai_written"):
            ref = list(
                dict.fromkeys(
                    [
                        *(g.get("reference_source_ids") or []),
                        *(g.get("pending_reference_ids") or []),
                        *(g.get("source_ids") or []),
                    ]
                )
            )
            g.update(
                data_type=DATA_QUAL,
                method=method,
                ai_written=True,
                source_ids=[],
                reference_source_ids=ref,
            )
            changed = True
    if changed:
        slide.evidence_map_json = groups


def element_present(slide: SlideDraft, element: str) -> bool:
    if element == ELEMENT_TABLE:
        return bool(isinstance(slide.table_json, dict) and slide.table_json.get("rows"))
    if element == ELEMENT_CHART:
        return any(
            isinstance(a, dict) and a.get("asset_type") not in _META_ASSETS
            for a in (slide.visual_assets_json or [])
        )
    if element == ELEMENT_BULLETS:
        return bool(slide.bullets_json)
    return True


def present_groups(slide: SlideDraft) -> list[dict[str, Any]]:
    """장표에 실제로 있는 요소의 근거만 (AI 가 표를 안 채웠으면 표 근거는 빼고 보여준다)."""
    return [
        g
        for g in (slide.evidence_map_json or [])
        if isinstance(g, dict) and element_present(slide, str(g.get("element") or ""))
    ]


def _source_kind_counts(ids: list[str], by_id: dict[str, RawSourceItem]) -> tuple[int, int]:
    research = sum(1 for i in ids if i in by_id and is_research_source(by_id[i]))
    voc = sum(1 for i in ids if i in by_id and is_voc_source(by_id[i]))
    return research, voc


_ELEMENT_SHORT = {ELEMENT_CHART: "차트", ELEMENT_TABLE: "표", ELEMENT_BULLETS: "핵심 발견"}


def _counts_text(research: int, voc: int) -> str:
    parts = []
    if research:
        parts.append(f"리서치 {research}건")
    if voc:
        parts.append(f"게시글 {voc}건")
    return ", ".join(parts)


def _group_footnote(g: dict[str, Any], by_id: dict[str, RawSourceItem]) -> str:
    """각주 한 조각. PPT 각주 칸이 두 줄 정도라 짧게 쓴다.

    예) '[차트: 수치 집계] 소비자 게시글 42건, 브랜드별 감성 분류'
        '[표: AI 요약] 리서치 3건, 게시글 12건 참고' · '[표: 원문 인용] 게시글 6건'
    (정량/정성 같은 용어는 쉬운 말 변환에서 바뀌므로 '수치 집계/원문 인용/AI 요약' 으로 쓴다)
    """
    short = _ELEMENT_SHORT.get(str(g.get("element")), str(g.get("label") or ""))
    direct = list(g.get("source_ids") or [])
    if g.get("data_type") == DATA_QUANT:
        _, voc = _source_kind_counts(direct, by_id)
        tail = f", {g['method_short']}" if g.get("method_short") else ""
        return f"[{short}: 수치 집계] 소비자 게시글 {voc or len(direct)}건{tail}"
    cited = _counts_text(*_source_kind_counts(direct, by_id))
    if g.get("ai_written"):
        refs = _counts_text(*_source_kind_counts(list(g.get("reference_source_ids") or []), by_id))
        parts = [f"{refs} 참고"] if refs else []
        if cited:
            parts.append(f"{cited} 인용")
        return f"[{short}: AI 요약] " + (", ".join(parts) if parts else "수집 자료 참고")
    tail = f", {g['method_short']}" if g.get("method_short") else ""  # 예: 대표 발화 선정 기준 (#152)
    return f"[{short}: 원문 인용] {cited or '원문'}{tail}"


def evidence_footnote(slide: SlideDraft, sources: list[RawSourceItem]) -> str | None:
    groups = present_groups(slide)
    if not groups:
        return None
    by_id = {s.id: s for s in sources if s.id}
    lines = [_group_footnote(g, by_id) for g in groups]
    return ("출처: " + " | ".join(lines))[:480]


def refresh_evidence_map(
    slides: list[SlideDraft],
    sources: list[RawSourceItem],
    facts: list[FactItem] | None = None,
) -> None:
    """핵심 발견(bullet)의 직접 인용 원문을 검증된 링크·팩트로 다시 잡고, 각주를 근거 지도대로 쓴다.

    `attach_verified_source_urls` 다음에 부른다 (bullet 링크가 이미 수집 URL 로 검증된 상태).
    """
    from app.services.deck_sections import normalize_source_url

    src_by_url: dict[str, RawSourceItem] = {}
    for s in sources:
        candidates = [s.source_url] if s.source_url else []
        meta = s.metadata_json if isinstance(s.metadata_json, dict) else {}
        if is_research_source(s):
            candidates += [str(c) for c in (meta.get("citations") or [])]
        for u in candidates:
            key = normalize_source_url(u)
            if key:
                src_by_url.setdefault(key, s)
    by_id = {s.id: s for s in sources if s.id}
    fact_src = {str(f.id): by_id.get(f.source_item_id or "") for f in (facts or [])}

    for slide in slides:
        groups = [g for g in (slide.evidence_map_json or []) if isinstance(g, dict)]
        if not groups:
            continue
        for g in groups:
            if g.get("element") != ELEMENT_BULLETS:
                continue
            cited: list[RawSourceItem] = []
            for b in slide.bullets_json or []:
                src = src_by_url.get(normalize_source_url(b.get("source_url")))
                if src is None and b.get("fact_id"):
                    src = fact_src.get(str(b.get("fact_id")))
                if src is not None and src not in cited:
                    cited.append(src)
            g["source_ids"] = _ids(cited)
        slide.evidence_map_json = groups
        fn = evidence_footnote(slide, sources)
        if fn:
            slide.footnote = fn
