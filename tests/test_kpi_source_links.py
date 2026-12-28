"""장표 수치 출처 링크 · 지표 기준 통일 (#130).

KPI 카드는 실제 수집한 근거 URL 과 일치할 때만 링크를 갖고, bullet 링크는 돌려 붙이지 않는다.
브랜드·수치는 모두 가명/임의 값이다.
"""

from __future__ import annotations

from pathlib import Path

from pptx import Presentation

from app.models.collection import RawSourceItem, SnsTopPost
from app.models.factbook import FactItem, SlideDraft
from app.schemas.review import KpiCard
from app.services.deck_sections import (
    KPI_BASIS_MAX,
    attach_verified_source_urls,
    normalize_source_url,
    sanitize_slide_draft,
)
from app.services.deck_synthesizer import PPT_STYLE_PROMPT_RULES, _sanitize_kpis
from app.services.ppt_renderer.slide_builders import SlideBuilder

NEWS_URL = "https://news.example.com/article/101"
CITE_URL = "https://research.example.org/market-report"


def _sources() -> list[RawSourceItem]:
    return [
        RawSourceItem(
            project_id="p1",
            section_code="2_MARKET",
            provider="PERPLEXITY",
            channel="perplexity_research",
            title="샘플 카테고리 시장 리서치",
            content="시장 규모 1,000억 원",
            source_url=None,
            metadata_json={"citations": [CITE_URL, "https://research.example.org/other"]},
        ),
        RawSourceItem(
            project_id="p1",
            section_code="1_OWN",
            provider="APIFY",
            channel="news_press",
            title="샘플 브랜드 매출 보도",
            content="샘플 브랜드 연 매출 100억 원",
            source_url=NEWS_URL,
            metadata_json={"brand_name": "샘플 브랜드"},
        ),
    ]


def _slide(section: str = "2_MARKET", **kw) -> SlideDraft:
    return SlideDraft(
        project_id="p1",
        section_code=section,
        slide_order=10,
        slide_type="MARKET_OVERVIEW",
        title="2-1. 시장 규모",
        headcopy="시장 확대",
        **kw,
    )


def test_sanitize_kpis_keeps_source_fields_and_longer_basis() -> None:
    basis = "샘플 브랜드 단일, 2025 연간, 샘플일보 경제면 보도 기준 수치"
    out = _sanitize_kpis(
        [
            {
                "label": "샘플 브랜드 단일 매출",
                "value": "100억 원",
                "delta": "+10.0%",
                "basis": basis,
                "source_name": "샘플일보",
                "source_url": NEWS_URL,
            },
            {"label": "시장 규모", "value": "1,000억 원", "source_url": "not-a-url"},
        ],
        [],
    )
    assert out[0]["source_name"] == "샘플일보"
    assert out[0]["source_url"] == NEWS_URL
    assert out[0]["basis"] == basis[:KPI_BASIS_MAX]
    assert len(basis) > 32  # 예전 32자 제한이면 잘렸을 길이
    assert out[1]["source_url"] is None


def test_kpi_url_kept_only_when_it_matches_collected_sources() -> None:
    slide = _slide(
        kpi_cards_json=[
            # 끝 슬래시·utm 파라미터 차이는 같은 문서로 본다 → 수집 원본 URL 로 정규화
            {"label": "시장 규모", "value": "1,000억 원", "source_url": CITE_URL + "/?utm_source=x"},
            # 수집 목록에 없는 링크(지어낸 링크)는 지운다
            {"label": "성장률", "value": "5.0%", "source_url": "https://made-up.example.com/x"},
            # 데이터랩처럼 원문 링크가 없는 출처는 링크를 달지 않는다
            {"label": "검색 점유율", "value": "30.0%", "basis": "네이버 데이터랩", "source_url": CITE_URL},
        ]
    )
    attach_verified_source_urls([slide], _sources(), [])
    urls = [k.get("source_url") for k in slide.kpi_cards_json]
    assert urls == [CITE_URL, None, None]


def test_bullet_links_are_not_round_robin_assigned() -> None:
    slide = _slide(
        bullets_json=[
            {"claim": "시장 확대", "source_name": "Perplexity 리서치", "source_url": None},
            {"claim": "수요 증가", "source_name": "언론 보도", "source_url": None},
            {"claim": "지어낸 링크", "source_name": "리서치", "source_url": "https://made-up.example.com/y"},
            {"claim": "실제 인용", "source_name": "리서치", "source_url": CITE_URL},
        ]
    )
    attach_verified_source_urls([slide], _sources(), [])
    urls = [b.get("source_url") for b in slide.bullets_json]
    # 예전에는 섹션 리서치 링크를 순서대로 돌려 붙였다. 이제 근거가 확실한 링크만 남는다
    assert urls == [None, None, None, CITE_URL]


def test_bullet_fact_id_resolves_to_fact_url() -> None:
    fact = FactItem(
        id="fact-1",
        project_id="p1",
        section_code="2_MARKET",
        claim_text="시장 성장",
        evidence_quote="시장이 성장",
        source_name="샘플일보",
        source_url="https://news.example.com/fact-1",
    )
    slide = _slide(bullets_json=[{"claim": "시장 성장", "source_name": "샘플일보", "fact_id": "fact-1"}])
    attach_verified_source_urls([slide], _sources(), [], [fact])
    assert slide.bullets_json[0]["source_url"] == "https://news.example.com/fact-1"


def test_channel_match_only_when_unambiguous() -> None:
    def post(url: str, rank: int) -> SnsTopPost:
        return SnsTopPost(
            project_id="p1",
            owner_type="OWN",
            brand_label="샘플 브랜드",
            platform="INSTAGRAM",
            post_url=url,
            caption="캡션",
            views=100,
            likes=10,
            comments=1,
            engagement_score=100.0,
            rank_order=rank,
        )

    one = _slide(section="1_OWN", bullets_json=[{"claim": "반응 우위", "source_name": "instagram"}])
    attach_verified_source_urls([one], [], [post("https://www.instagram.com/p/a/", 1)])
    assert one.bullets_json[0]["source_url"] == "https://www.instagram.com/p/a/"

    many = _slide(section="1_OWN", bullets_json=[{"claim": "반응 우위", "source_name": "instagram"}])
    attach_verified_source_urls(
        [many], [], [post("https://www.instagram.com/p/a/", 1), post("https://www.instagram.com/p/b/", 2)]
    )
    assert many.bullets_json[0]["source_url"] is None


def test_normalize_source_url() -> None:
    assert normalize_source_url("https://www.Example.com/a/?utm_medium=x#top") == "example.com/a"
    assert normalize_source_url("http://example.com/a?id=3&utm_source=y") == "example.com/a?id=3"
    assert normalize_source_url("example.com/a") == ""
    assert normalize_source_url(None) == ""


def test_sanitize_and_schema_keep_kpi_source_fields() -> None:
    slide = _slide(
        kpi_cards_json=[
            {"label": "시장 규모", "value": "1,000억 원", "basis": "카테고리 전체, 2025 연간, 샘플연구소",
             "source_name": "샘플연구소", "source_url": CITE_URL},
        ]
    )
    kpi = sanitize_slide_draft(slide).kpi_cards_json[0]
    assert kpi["source_url"] == CITE_URL
    card = KpiCard.model_validate(kpi)
    assert card.source_name == "샘플연구소"
    assert card.model_dump()["source_url"] == CITE_URL


def test_prompt_rule_unifies_metric_and_forbids_made_up_links() -> None:
    assert "14) 수치는 지표마다 하나로" in PPT_STYLE_PROMPT_RULES
    assert "source_url" in PPT_STYLE_PROMPT_RULES
    assert "지어내지 않음" in PPT_STYLE_PROMPT_RULES


def test_pptx_kpi_basis_is_hyperlinked(tmp_path: Path) -> None:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    kpis = [
        {"label": "시장 규모", "value": "1,000억 원", "delta": "+5.0%",
         "basis": "카테고리 전체, 2025 연간, 샘플연구소", "source_url": CITE_URL},
        {"label": "점유율", "value": "30.0%", "delta": "+1.0%p", "basis": "네이버 데이터랩"},
    ]
    SlideBuilder(tmp_path)._draw_kpi_strip(slide, kpis, top=1.24, height=1.2)
    runs = [
        r
        for shp in slide.shapes
        if shp.has_text_frame
        for p in shp.text_frame.paragraphs
        for r in p.runs
    ]
    linked = [r for r in runs if r.hyperlink.address]
    assert [(r.text, r.hyperlink.address) for r in linked] == [("카테고리 전체, 2025 연간, 샘플연구소", CITE_URL)]
    texts = " ".join(r.text for r in runs)
    assert "+5.0%, " in texts and "+1.0%p, 네이버 데이터랩" in texts
