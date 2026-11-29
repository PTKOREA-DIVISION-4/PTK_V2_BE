from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest
from pptx import Presentation

from app.models.collection import DataLabSeries, RawSourceItem, SnsTopPost
from app.models.factbook import FactItem
from app.models.project import CompetitorTarget, Project
from app.schemas.common import SectionCode, SummarySplitMode
from app.services.deck_blueprint import build_deterministic_deck, polish_korean_ppt_style
from app.services.deck_synthesizer import (
    DeckSynthesizer,
    PPT_STYLE_PROMPT_RULES,
    _extract_price_discount_from_table,
    _sanitize_table,
)
from app.services.ppt_renderer.renderer import PPTXRenderer


def test_polish_korean_ppt_style_removes_ai_jargon_and_converts_endings() -> None:
    assert polish_korean_ppt_style("단일 분석 타겟: 테스트브랜드") == "테스트브랜드"
    assert polish_korean_ppt_style("비교 경쟁 세트 대비 관찰된 특징") == "주요 경쟁사 대비 핵심 인사이트"
    assert polish_korean_ppt_style("수집·검증 원천 부족으로 판단이 불가하다.") == "조사 출처 부족으로 판단이 불가"
    assert polish_korean_ppt_style("검색 점유율 62.5%에 달한다.") == "검색 점유율 62.5%에 달함"
    assert polish_korean_ppt_style("추가 수집이 필요하다.") == "추가 수집이 필요"
    assert polish_korean_ppt_style("신규 협업 콘텐츠 비중이 높다.") == "신규 협업 콘텐츠 비중이 높음"
    assert polish_korean_ppt_style("https://example.com/test.html") == "https://example.com/test.html"


def test_executive_summary_and_pptx_polish(tmp_path: Path) -> None:
    proj = Project(
        id="proj-exec-test",
        name="브랜드A 주력제품 팩트북",
        brand_name="브랜드A",
        product_name="히어로모델",
        industry_category="소비재/리테일",
        analysis_track="REVIEW_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 25),
        summary_split_mode=SummarySplitMode.SPLIT_2.value,
    )
    proj.competitors = [
        CompetitorTarget(
            id="comp-1",
            project_id=proj.id,
            brand_name="경쟁사B",
            product_name="라이벌모델",
            display_order=0,
        )
    ]
    sources = [
        RawSourceItem(
            id="src-1",
            project_id=proj.id,
            section_code=SectionCode.OWN.value,
            provider="APIFY",
            channel="news_press",
            title="브랜드A 신제품 캠페인 공개",
            content="브랜드A가 캠페인을 공개했습니다.",
            source_url="https://news.example.com/brand-a-campaign",
            review_status="APPROVED",
            metadata_json={"published_date_raw": "2026-10-12", "brand_name": "브랜드A"},
        )
    ]
    facts = [
        FactItem(
            id="fact-1",
            project_id=proj.id,
            section_code=SectionCode.OWN.value,
            claim_text="검색 점유율이 전기 대비 24.5% 증가했다.",
            evidence_quote="주간 지수 상승 확인",
            source_name="네이버 데이터랩",
            source_url="https://datalab.naver.com",
        )
    ]
    dl_series = [
        DataLabSeries(
            id="dl-1",
            project_id=proj.id,
            metric_type="SEARCH_TREND",
            group_label="브랜드A 히어로모델",
            owner_type="OWN",
            period_start=date(2026, 9, 1),
            period_end=date(2026, 11, 25),
            time_unit="week",
            points_json=[{"period": "2026-09-01", "ratio": 50.0}, {"period": "2026-11-01", "ratio": 100.0}],
            cumulative_index_sum=150.0,
            share_of_search_pct=65.0,
            growth_rate_pct=24.5,
            peak_date="2026-11-01",
            peak_value=100.0,
            methodology_note="출처: 네이버 데이터랩",
        )
    ]
    sns_posts = [
        SnsTopPost(
            id="sns-1",
            project_id=proj.id,
            owner_type="OWN",
            brand_label="브랜드A",
            platform="YOUTUBE",
            post_url="https://www.youtube.com/watch?v=abc123",
            caption="히어로모델 실사용 챌린지",
            published_at=datetime(2026, 10, 15, 12, 0),
            views=11042911,
            likes=340,
            comments=25,
            engagement_score=5000.0,
            rank_order=1,
            is_creator_collab=False,
        )
    ]

    slides = build_deterministic_deck(
        project=proj,
        sources=sources,
        facts=facts,
        datalab_series=dl_series,
        sns_posts=sns_posts,
        media_assets=[],
        split_mode=SummarySplitMode.SPLIT_2,
    )

    cover = slides[0]
    assert "단일 분석 타겟" not in cover.headcopy
    assert all("단일 분석 타겟" not in str(k.get("label")) for k in cover.kpi_cards_json)

    overview = next(s for s in slides if s.slide_type == "OVERVIEW")
    assert "Executive Summary" in overview.title
    assert overview.table_json is not None
    assert len(overview.table_json["rows"]) == 4
    meta_labels = {"단일 분석 타겟", "비교 경쟁 세트", "수집·검증 원천", "정량 시계열·SNS"}
    assert all(k.get("label") not in meta_labels for k in overview.kpi_cards_json)

    out_pptx = tmp_path / "exec_polish.pptx"
    PPTXRenderer().render(project=proj, slides=slides, datalab_series=dl_series, output_path=out_pptx)

    prs = Presentation(str(out_pptx))
    all_texts = "\n".join(
        sh.text
        for s in prs.slides
        for sh in s.shapes
        if getattr(sh, "has_text_frame", False)
    )
    for banned in ("단일 분석 타겟", "비교 경쟁 세트", "관찰된 특징", "원문 보기"):
        assert banned not in all_texts

    # Verify proportional table column widths & appendix-only hyperlinks
    appendix_idx = next(i for i, s in enumerate(slides) if s.slide_type == "APPENDIX_SOURCES")
    non_appendix_links = 0
    appendix_links = 0
    found_varied_col_widths = False
    for s_idx, ppt_slide in enumerate(prs.slides):
        for sh in ppt_slide.shapes:
            if sh.has_table:
                widths = [col.width for col in sh.table.columns]
                if len(widths) >= 2 and max(widths) - min(widths) > 50000:
                    found_varied_col_widths = True
            frames = (
                [c.text_frame for r in sh.table.rows for c in r.cells]
                if sh.has_table
                else ([sh.text_frame] if sh.has_text_frame else [])
            )
            for tf in frames:
                for p in tf.paragraphs:
                    for r in p.runs:
                        if r.hyperlink and r.hyperlink.address and r.hyperlink.address.startswith("http"):
                            if s_idx == appendix_idx:
                                appendix_links += 1
                            else:
                                non_appendix_links += 1

    assert found_varied_col_widths
    assert non_appendix_links == 0
    assert appendix_links >= 1


@pytest.mark.asyncio
async def test_deck_synthesizer_runs_all_8_batches_with_ppt_style_guard() -> None:
    class _FakeClaude:
        def __init__(self) -> None:
            self.prompts: list[str] = []

        async def complete_json(self, *, system_prompt: str, user_prompt: str, max_tokens: int = 4000):
            del system_prompt, max_tokens
            self.prompts.append(user_prompt)
            if "overview: Executive Summary" in user_prompt:
                return {
                    "overview": {
                        "headcopy": "브랜드A 검색 점유율 65% 우위를 유지하고 있다.",
                        "table": {
                            "headers": ["핵심 영역", "주요 현황 및 인사이트"],
                            "rows": [
                                ["1. 자사", "공식 유튜브 바이럴이 성장을 견인함"],
                                ["2. 시장", "온라인 중심 수요 재편이 가속화됨"],
                                ["3. 경쟁", "검색 점유율 격차 유지"],
                                ["4. 소비자", "경량성·내구성 긍정 발화 다수"],
                            ],
                        },
                        "bullets": [
                            {"claim": "숏폼 중심 크리에이티브 확장이 필요하다.", "evidence_quote": None, "source_name": "종합"}
                        ],
                    },
                    "summary_parts": [],
                    "as_is_to_be": {
                        "headcopy": "실사용 신뢰 기반 전환 전략이 필요하다.",
                        "as_is_points": ["조회수 대비 구매 전환 근거가 부족하다."],
                        "key_issues": ["가격 저항 완화가 시급하다."],
                        "to_be_directions": ["실사용 숏폼 시리즈를 강화한다."],
                    },
                    "data_gaps": {"headcopy": "오프라인 매출 데이터는 미확보 상태다."},
                }
            if "own_profile" in user_prompt:
                return {
                    "own_profile": {
                        "headcopy": "단일 분석 타겟: 브랜드A 점유율이 상승하고 있다.",
                        "kpi_cards": [
                            {"label": "분석 트랙", "value": "Track A"},
                            {"label": "자사 검색 점유율", "value": "65.0%", "delta": "+24.5%", "basis": "데이터랩"},
                        ],
                        "bullets": [
                            {"claim": "비교 경쟁 세트 대비 검색 모멘텀이 높다.", "evidence_quote": None, "source_name": "데이터랩"}
                        ],
                    }
                }
            return {}

    proj = Project(
        id="proj-synth-test",
        name="브랜드A 팩트북",
        brand_name="브랜드A",
        product_name="히어로모델",
        industry_category="소비재/리테일",
        analysis_track="REVIEW_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 25),
        summary_split_mode=SummarySplitMode.SPLIT_2.value,
    )
    proj.competitors = []

    fake_claude = _FakeClaude()
    deck = await DeckSynthesizer(fake_claude).synthesize_deck(  # type: ignore[arg-type]
        project=proj,
        sources=[],
        facts=[],
        datalab_series=[],
        sns_posts=[],
        media_assets=[],
        split_mode=SummarySplitMode.SPLIT_2,
    )

    assert len(fake_claude.prompts) == 8
    assert all(PPT_STYLE_PROMPT_RULES in p for p in fake_claude.prompts)

    overview = next(s for s in deck if s.slide_type == "OVERVIEW")
    assert overview.headcopy == "브랜드A 검색 점유율 65% 우위를 유지하고 있음"
    assert overview.bullets_json[0]["claim"] == "숏폼 중심 크리에이티브 확장이 필요"
    assert len((overview.table_json or {}).get("rows", [])) == 4

    own_prof = next(s for s in deck if s.slide_type == "OWN_PROFILE")
    assert "단일 분석 타겟" not in own_prof.headcopy
    assert own_prof.headcopy.endswith("있음")
    assert all(k["label"] != "분석 트랙" for k in (own_prof.kpi_cards_json or []))
    assert "주요 경쟁사" in own_prof.bullets_json[0]["claim"]
    assert own_prof.bullets_json[0]["claim"].endswith("높음")


def test_table_dedupe_and_price_chart_fallback_extraction() -> None:
    cleaned = _sanitize_table(
        {
            "headers": ["라인업", "포지션", "정가 → 실판매가", "출처"],
            "rows": [
                ["모델A (20인치 기내용)", "상시 고할인 주력", "59.8만 / 35.9만 (-40%)", "공식몰"],
                ["모델B (28인치 위탁용)", "신제품 정가 방어", "77.9만 → 54.5만", "공식몰"],
            ],
        },
        None,
    )
    assert cleaned is not None
    assert cleaned["headers"] == ["라인업", "포지션", "정가 → 실판매가"]
    assert len(cleaned["rows"][0]) == 3

    extracted = _extract_price_discount_from_table(cleaned)
    assert len(extracted) == 2
    assert extracted[0]["list_price"] == 59.8
    assert extracted[0]["sale_price"] == 35.9
    assert extracted[0]["discount_pct"] == 40.0
    assert extracted[1]["list_price"] == 77.9
    assert extracted[1]["sale_price"] == 54.5
    assert extracted[1]["discount_pct"] == 30.0


