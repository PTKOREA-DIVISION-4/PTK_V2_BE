"""소비자 섹션 장표별 근거 지도 · 정량/정성 출처 구분 (#132).

가명·합성 데이터만 쓴다: 브랜드 '샘플코스', 경쟁 '비교코스'.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import create_engine, inspect, text

from app.core.database import _ensure_slide_draft_columns
from app.models.collection import RawSourceItem
from app.models.factbook import FactItem
from app.models.project import CompetitorTarget, Project
from app.schemas.common import SectionCode, SummarySplitMode
from app.services.deck_sections import build_consumer_section_slides
from app.services.deck_synthesizer import DeckSynthesizer, clone_slide_draft
from app.services.evidence_map import (
    AI_SUMMARY_METHOD,
    ELEMENT_BULLETS,
    ELEMENT_CHART,
    ELEMENT_TABLE,
    is_voc_source,
    mark_ai_written,
    present_groups,
    refresh_evidence_map,
)
from app.services.review_service import ReviewService

BRAND = "샘플코스"
COMP = "비교코스"
CONS = SectionCode.CONSUMER.value
RESEARCH_URL = "https://research.example.org/consumer"
CITE_URL = "https://news.example.com/consumer-1"


def _project() -> Project:
    proj = Project(
        id="proj-evidence-01",
        name="샘플코스 팩트북",
        brand_name=BRAND,
        product_name="샘플 에센스",
        product_category="에센스",
        industry_category="뷰티",
        analysis_track="MARKET_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 25),
        summary_split_mode=SummarySplitMode.SPLIT_2.value,
    )
    proj.competitors = [CompetitorTarget(project_id=proj.id, brand_name=COMP, product_name="비교 에센스", display_order=0)]
    return proj


def _voc(i: int, brand: str, sentiment: str) -> RawSourceItem:
    return RawSourceItem(
        id=f"voc-{i}",
        project_id="proj-evidence-01",
        section_code=CONS,
        provider="APIFY",
        channel="naver_blog",
        title=f"{brand} 후기 {i}",
        content=f"{brand} 써보니 좋아요 {i}",
        evidence_quote=f"{brand} 후기 문장 {i}",
        source_url=f"https://blog.example.com/{i}",
        sentiment=sentiment,
    )


def _sources() -> list[RawSourceItem]:
    research = RawSourceItem(
        id="res-1",
        project_id="proj-evidence-01",
        section_code=CONS,
        provider="PERPLEXITY",
        channel="perplexity_research",
        title=f"{BRAND} 소비자 인식 리서치",
        content=f"{BRAND} 와 {COMP} 소비자 인식 비교",
        source_url=RESEARCH_URL,
        sentiment="NEUTRAL",
        metadata_json={"citations": [RESEARCH_URL, CITE_URL]},
    )
    gap = RawSourceItem(
        id="gap-1",
        project_id="proj-evidence-01",
        section_code=CONS,
        provider="PERPLEXITY",
        channel="gap_fill",
        title="빈칸 보강",
        content=f"{BRAND} 보강",
        sentiment="NEUTRAL",
    )
    return [
        research,
        gap,
        _voc(1, BRAND, "POSITIVE"),
        _voc(2, BRAND, "NEGATIVE"),
        _voc(3, COMP, "POSITIVE"),
    ]


def _facts() -> list[FactItem]:
    return [
        FactItem(
            id="fact-1",
            project_id="proj-evidence-01",
            section_code=CONS,
            claim_text=f"{BRAND} 보습 만족",
            evidence_quote="보습이 좋아요",
            source_item_id="voc-1",
            source_name="네이버 블로그",
            source_url="https://blog.example.com/1",
        )
    ]


def _consumer_slides():
    slides, _ = build_consumer_section_slides(
        project=_project(),
        sources=_sources(),
        facts_by_sec={CONS: _facts()},
        start_order=1,
    )
    return {s.slide_type: s for s in slides}


def _group(slide, element):
    return next(g for g in slide.evidence_map_json if g["element"] == element)


def test_voc_source_excludes_research_and_gap_fill() -> None:
    kinds = {s.id: is_voc_source(s) for s in _sources()}
    assert kinds == {"res-1": False, "gap-1": False, "voc-1": True, "voc-2": True, "voc-3": True}


def test_voc_counts_no_longer_include_research_as_neutral() -> None:
    voc_slide = _consumer_slides()["CONSUMER_VOC"]
    meta = voc_slide.visual_assets_json[0]["metadata"]
    # 예전에는 리서치·보강 원문 2건이 '중립'으로 함께 세어졌다
    assert (meta["positive"], meta["negative"], meta["neutral"]) == (2, 1, 0)
    chart = _group(voc_slide, ELEMENT_CHART)
    assert chart["data_type"] == "QUANT"
    assert chart["source_ids"] == ["voc-1", "voc-2", "voc-3"]


def test_brand_compare_separates_quant_chart_and_qual_table() -> None:
    slide = _consumer_slides()["CONSUMER_BRAND_COMPARE"]
    chart = _group(slide, ELEMENT_CHART)
    table = _group(slide, ELEMENT_TABLE)
    assert chart["data_type"] == "QUANT" and table["data_type"] == "QUAL"
    assert "res-1" not in chart["source_ids"]  # 리서치는 건수 집계에 들어가지 않는다
    assert set(chart["source_ids"]) == {"voc-1", "voc-2", "voc-3"}
    assert table["ai_written"] is False and table["reference_source_ids"] == []

    refresh_evidence_map([slide], _sources(), _facts())
    assert slide.footnote.startswith("출처: [차트: 수치 집계] 소비자 게시글 3건, 브랜드별 감성 분류")
    assert "[표: 원문 인용] 게시글 3건" in slide.footnote


def test_ai_rewrite_moves_to_reference_and_footnote_says_so() -> None:
    slide = _consumer_slides()["CONSUMER_BRAND_COMPARE"]
    mark_ai_written(slide, ELEMENT_TABLE, method=AI_SUMMARY_METHOD)
    table = _group(slide, ELEMENT_TABLE)
    assert table["ai_written"] is True and table["source_ids"] == []
    # 참고 자료 = 소비자 리서치 + VOC 팩트 원문 + 원래 인용하던 게시글
    assert "res-1" in table["reference_source_ids"] and "voc-1" in table["reference_source_ids"]

    slide.bullets_json = [
        {"claim": "보습 만족 우위", "source_name": "리서치", "source_url": CITE_URL + "/"},
        {"claim": "근거 없는 문장", "source_name": "리서치", "source_url": None},
    ]
    mark_ai_written(slide, ELEMENT_BULLETS, method=AI_SUMMARY_METHOD)
    refresh_evidence_map([slide], _sources(), _facts())
    # 리서치 인용 URL 로 쓴 문장은 그 리서치 원문을 직접 인용한 것으로 잡는다
    assert _group(slide, ELEMENT_BULLETS)["source_ids"] == ["res-1"]
    assert "[표: AI 요약] 리서치 1건, 게시글 3건 참고" in slide.footnote
    assert "[핵심 발견: AI 요약] 리서치 1건, 게시글 1건 참고, 리서치 1건 인용" in slide.footnote


def test_missing_table_is_not_listed() -> None:
    target = _consumer_slides()["CONSUMER_TARGET"]  # 사용 장면 표는 AI 가 채울 때만 생긴다
    assert target.table_json is None
    assert [g["element"] for g in present_groups(target)] == [ELEMENT_BULLETS]
    refresh_evidence_map([target], _sources(), _facts())
    assert "[표" not in (target.footnote or "")


def test_apply_synthesis_marks_consumer_table_ai_written() -> None:
    slides = _consumer_slides()
    deck = list(slides.values())
    DeckSynthesizer._apply_synthesis(
        deck,
        {
            "consumer_brand_compare": {
                "headcopy": "브랜드 인식 격차",
                "table": {"headers": ["브랜드", "호감", "우려", "시사점"], "rows": [[BRAND, "보습", "가격", "유지"]]},
            }
        },
        SummarySplitMode.SPLIT_2,
        _project(),
    )
    table = _group(slides["CONSUMER_BRAND_COMPARE"], ELEMENT_TABLE)
    assert table["ai_written"] is True
    # 표를 안 건드린 장표는 그대로
    assert _group(slides["CONSUMER_VOC_VOICES"], ELEMENT_TABLE)["ai_written"] is False


def test_response_clone_and_old_table_column() -> None:
    slide = _consumer_slides()["CONSUMER_BRAND_COMPARE"]
    slide.id = "slide-1"
    slide.review_status = "NEEDS_REVIEW"
    from datetime import datetime

    slide.updated_at = datetime(2026, 12, 1)
    assert clone_slide_draft(slide).evidence_map_json == slide.evidence_map_json
    res = ReviewService.slide_to_response(slide)
    assert [g.element for g in res.evidence_map] == [ELEMENT_CHART, ELEMENT_TABLE, ELEMENT_BULLETS]
    assert "pending_reference_ids" not in res.evidence_map[0].model_dump()

    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE slide_drafts (id VARCHAR(36) PRIMARY KEY, title VARCHAR(240))"))
        _ensure_slide_draft_columns(conn)
        _ensure_slide_draft_columns(conn)  # 두 번 돌아도 안전해야 한다
        cols = {c["name"] for c in inspect(conn).get_columns("slide_drafts")}
    assert "evidence_map_json" in cols
