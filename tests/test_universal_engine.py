from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest
from pptx import Presentation

from app.models.collection import DataLabSeries, RawSourceItem
from app.models.factbook import SlideDraft
from app.models.project import CompetitorTarget, Project
from app.schemas.common import SectionCode, SummarySplitMode
from app.services.deck_sections import (
    build_section5_slides,
    drop_mostly_empty_columns,
    sanitize_slide_draft,
)
from app.services.deck_synthesizer import DeckSynthesizer
from app.services.localization import (
    is_empty_kpi_value,
    localize_system_tokens,
    normalize_percentage_precision,
    trim_to_complete_phrase,
)
from app.services.ppt_renderer.renderer import PPTXRenderer
from app.services.press_metrics_service import PressMetricsService


def _make_project() -> Project:
    proj = Project(
        id="proj-test-9001",
        name="알파브랜드 스킨케어 팩트북",
        brand_name="알파브랜드",
        product_name="하이드라 세럼",
        industry_category="뷰티/스킨케어",
        analysis_track="REVIEW_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 25),
        summary_split_mode=SummarySplitMode.SPLIT_2.value,
    )
    proj.competitors = [
        CompetitorTarget(
            project_id="proj-test-9001",
            brand_name="베타브랜드",
            product_name="모이스처 크림",
            display_order=0,
        ),
        CompetitorTarget(
            project_id="proj-test-9001",
            brand_name="감마브랜드",
            product_name="수분 앰플",
            display_order=1,
        ),
    ]
    return proj


def test_localization_precision_and_no_ellipsis_truncation() -> None:
    raw = "SPLIT_2 모드 기준 3_COMPETITOR 및 SHOPPING_INSIGHT, naver_blog, INSTAGRAM 채널 비교"
    localized = localize_system_tokens(raw)
    assert "SPLIT_2" not in localized
    assert "3_COMPETITOR" not in localized
    assert "SHOPPING_INSIGHT" not in localized
    assert "naver_blog" not in localized
    assert "INSTAGRAM" not in localized
    assert "https://instagram.com/naver_blog/split_2" == localize_system_tokens(
        "https://instagram.com/naver_blog/split_2"
    )

    assert normalize_percentage_precision("검색 점유율 11.92%, 증감 -3.48%") == "검색 점유율 11.9%, 증감 -3.5%"

    trimmed = trim_to_complete_phrase(
        "브랜드 인지도 상승에 따라 자사몰 유입 비중이 확대되었으나 객단가 개선이 추가로 필요한 상황입니다.",
        36,
    )
    assert "..." not in trimmed
    assert "…" not in trimmed
    assert len(trimmed) <= 36

    assert is_empty_kpi_value("0건") is True
    assert is_empty_kpi_value("0.0%") is True
    assert is_empty_kpi_value("12건") is False


def test_sanitize_slide_draft_hides_empty_kpis_and_sparse_columns() -> None:
    headers = ["브랜드", "보도일", "핵심 메시지"]
    rows = [
        ["알파브랜드", "-", "신제품 런칭"],
        ["베타브랜드", "", "할인 프로모션"],
        ["감마브랜드", "확인 못 함", "유튜브 협업"],
        ["델타브랜드", "-", "팝업스토어"],
        ["엡실론", "-", "패키지 리뉴얼"],
    ]
    cleaned_table = drop_mostly_empty_columns({"headers": headers, "rows": rows}, threshold=0.80)
    assert cleaned_table is not None
    assert cleaned_table["headers"] == ["브랜드", "핵심 메시지"]
    assert all(len(r) == 2 for r in cleaned_table["rows"])

    slide = SlideDraft(
        project_id="proj-test-9001",
        section_code=SectionCode.OWN.value,
        slide_order=5,
        slide_type="OWN_PRESS_ANALYSIS",
        title="SPLIT_2 naver_blog 보도 분석",
        headcopy="비중 11.92% 기록 및 INSTAGRAM 확산",
        kpi_cards_json=[
            {"label": "누적 보도", "value": "0건", "delta": "-", "footnote": "수집 없음"},
            {"label": "유효 기사", "value": "14건", "delta": "+11.92%", "footnote": "SHOPPING_INSIGHT"},
        ],
        table_json={"headers": headers, "rows": rows},
        bullets_json=[
            {"claim": "INSTAGRAM 및 naver_blog 언급 비중이 11.92% 상승함.", "evidence_quote": "SPLIT_2 요약"},
        ],
        footnote="INSTAGRAM 수집 기준",
    )
    cleaned = sanitize_slide_draft(slide)
    assert len(cleaned.kpi_cards_json) == 1
    assert cleaned.kpi_cards_json[0]["value"] == "14건"
    assert "11.9%" in (cleaned.kpi_cards_json[0].get("delta") or "")
    assert "SPLIT_2" not in cleaned.title
    assert "11.92%" not in cleaned.headcopy
    assert (cleaned.table_json or {}).get("headers") == ["브랜드", "핵심 메시지"]


def test_press_metrics_filters_unrelated_agency_noise() -> None:
    project = _make_project()
    sources = [
        RawSourceItem(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            provider="APIFY",
            channel="news_press",
            title="광고대행사 올해의 크리에이티브 어워드 대상 수상",
            content="국내 마케팅 에이전시 컨퍼런스에서 본상 수상 소식 발표",
            source_url="https://news.example.com/noise-award",
            published_at=datetime(2026, 10, 5),
            metadata_json={"brand_name": "알파브랜드", "published_date_raw": "2026-10-05"},
        ),
        RawSourceItem(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            provider="APIFY",
            channel="news_press",
            title="알파브랜드 하이드라 세럼 가을 기획전 오픈",
            content="알파브랜드는 하이드라 세럼 출시 기념 프로모션을 진행한다고 밝혔다.",
            source_url="https://news.example.com/alpha-launch",
            published_at=datetime(2026, 10, 12),
            metadata_json={"brand_name": "알파브랜드", "published_date_raw": "2026-10-12"},
        ),
    ]
    summary = PressMetricsService.summarize_press(
        sources=sources,
        brand_names=["알파브랜드", "베타브랜드"],
    )
    assert summary["total_articles"] == 1
    assert any("알파브랜드 하이드라 세럼" in row[3] for row in summary["sample_rows"])
    assert all("광고대행사" not in row[3] for row in summary["sample_rows"])


def test_section5_places_appendix_before_data_gap() -> None:
    project = _make_project()
    non_summary = [
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            slide_order=3,
            slide_type="OWN_PROFILE",
            title="1-1. 자사 현황",
            headcopy="자사 핵심 지표 점검",
            bullets_json=[{"claim": "자사 검색량 상승세 유지"}],
        )
    ]
    sources = [
        RawSourceItem(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            provider="NAVER",
            channel="naver_blog",
            title="알파브랜드 블로그 후기",
            content="보습력이 우수하다는 평가 다수",
            source_url="https://blog.naver.com/example/123",
        )
    ]
    sec5 = build_section5_slides(
        project=project,
        sources=sources,
        facts=[],
        datalab_series=[],
        non_summary_slides=non_summary,
        split_mode=SummarySplitMode.SPLIT_2,
        start_order=20,
    )
    types = [s.slide_type for s in sec5]
    assert "APPENDIX_SOURCES" in types
    assert "DATA_GAP" in types
    assert types.index("APPENDIX_SOURCES") < types.index("DATA_GAP")
    assert types[-1] == "DATA_GAP"


@pytest.mark.asyncio
async def test_two_stage_deck_synthesizer_passes_stage1_digest() -> None:
    project = _make_project()
    captured_user_prompts: list[str] = []

    class FakeClaude:
        async def complete_json(
            self,
            *,
            system_prompt: str,
            user_prompt: str,
            max_tokens: int = 4096,
            force_refresh: bool = False,
        ):
            captured_user_prompts.append(user_prompt)
            return {
                "slides": [
                    {
                        "slide_key": "5_SUMMARY_CONCLUSION::EXEC_SUMMARY::1",
                        "headcopy": "고할인 프로모션 의존이 정가 신뢰 저하로 연결되어 브랜드 자산화 전환 필요",
                        "bullets": [
                            {"claim": "상시 할인 비중 증가가 소비자 가격 저항과 재구매 지연 요인으로 작용함"}
                        ],
                    }
                ]
            }

    synth = DeckSynthesizer(FakeClaude())  # type: ignore[arg-type]
    slides = await synth.synthesize_deck(
        project=project,
        sources=[],
        facts=[],
        datalab_series=[],
        sns_posts=[],
        media_assets=[],
        split_mode=SummarySplitMode.SPLIT_2,
    )
    assert len(slides) > 10
    # 몇 번에 나눠 부르는지는 구현 방식이라 보지 않는다.
    # 마지막(요약·결론) 호출에 1~4부 장표들의 결론 요약이 넘어가는지만 본다.
    last = captured_user_prompts[-1]
    for code in ("1_OWN", "2_MARKET", "3_COMPETITOR", "4_CONSUMER"):
        assert f'"section": "{code}"' in last, code


def test_pptx_renders_positioning_map_voc_quotes_and_competitor_cards(tmp_path: Path) -> None:
    project = _make_project()
    datalab_series = [
        DataLabSeries(
            project_id=project.id,
            metric_type="SEARCH_TREND",
            group_label="알파브랜드",
            owner_type="OWN",
            period_start=date(2026, 9, 1),
            period_end=date(2026, 11, 25),
            points_json=[{"period": "2026-10-01", "ratio": 72.4}],
            share_of_search_pct=48.2,
            growth_rate_pct=12.4,
        ),
        DataLabSeries(
            project_id=project.id,
            metric_type="SEARCH_TREND",
            group_label="베타브랜드",
            owner_type="COMPETITOR",
            period_start=date(2026, 9, 1),
            period_end=date(2026, 11, 25),
            points_json=[{"period": "2026-10-01", "ratio": 54.1}],
            share_of_search_pct=31.8,
            growth_rate_pct=-4.2,
        ),
        DataLabSeries(
            project_id=project.id,
            metric_type="SEARCH_TREND",
            group_label="감마브랜드",
            owner_type="COMPETITOR",
            period_start=date(2026, 9, 1),
            period_end=date(2026, 11, 25),
            points_json=[{"period": "2026-10-01", "ratio": 38.0}],
            share_of_search_pct=20.0,
            growth_rate_pct=6.5,
        ),
    ]
    slides = [
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.COMPETITOR.value,
            slide_order=1,
            slide_type="COMPETITOR_DETAIL",
            title="3-1. 주요 경쟁사 상세 비교",
            headcopy="경쟁사별 가격대 및 핵심 소구점 비교 요약",
            table_json={
                "headers": ["브랜드", "주력 제품", "대표 가격", "핵심 포지션"],
                "rows": [
                    ["알파브랜드", "하이드라 세럼", "58,000원", "고보습 더마"],
                    ["베타브랜드", "모이스처 크림", "42,000원", "가성비 수분"],
                    ["감마브랜드", "수분 앰플", "65,000원", "프리미엄 진정"],
                ],
            },
            bullets_json=[{"claim": "알파브랜드는 중고가 더마 영역, 베타브랜드는 대용량 가성비 영역 선점"}],
        ),
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.COMPETITOR.value,
            slide_order=2,
            slide_type="COMPETITOR_PRICE_TREND",
            title="3-2. 경쟁사 포지셔닝 맵 및 가격 비교",
            headcopy="검색 주목도 대비 성장률 포지셔닝 4분면 분포 확인",
            visual_assets_json=[
                {
                    "asset_url": "chart://POSITIONING_MAP_2X2",
                    "caption": "검색 점유율(SoS) × 성장률(%) 2x2 포지셔닝 맵",
                }
            ],
            table_json={
                "headers": ["브랜드", "평균 가격", "할인율"],
                "rows": [
                    ["알파브랜드", "58,000원", "-15%"],
                    ["베타브랜드", "42,000원", "-30%"],
                ],
            },
            bullets_json=[{"claim": "베타브랜드 대비 알파브랜드는 검색 관심 우위 유지"}],
        ),
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.CONSUMER.value,
            slide_order=3,
            slide_type="CONSUMER_VOC_VOICES",
            title="4-3. 소비자 긍정·부정 핵심 발화",
            headcopy="흡수력 만족도는 높으나 정가 구매 부담 및 용량 개선 요구 공존",
            table_json={
                "headers": ["구분", "채널", "핵심 발화"],
                "rows": [
                    ["긍정", "네이버 쇼핑", "속건조가 바로 잡히고 끈적임이 적어 재구매 중"],
                    ["긍정", "유튜브 댓글", "민감 피부에도 자극 없이 순하게 흡수됨"],
                    ["부정", "네이버 블로그", "할인가 아니면 정가가 다소 부담스러워 프로모션 대기"],
                    ["부정", "커뮤니티", "스포이드 용기가 마지막 잔량 사용 시 불편함"],
                ],
            },
            bullets_json=[{"claim": "제품 효능 만족을 정가 가치 설득으로 연결하는 커뮤니케이션 필요"}],
        ),
    ]

    out_path = tmp_path / "universal_layouts.pptx"
    count = PPTXRenderer().render(
        project=project,
        slides=slides,
        datalab_series=datalab_series,
        output_path=out_path,
    )
    assert count == 4  # Auto cover + 3 content slides
    assert out_path.exists()

    prs = Presentation(str(out_path))
    texts = "\n".join(
        sh.text
        for s in prs.slides
        for sh in s.shapes
        if getattr(sh, "has_text_frame", False)
    )
    # 라벨 문구 대신, 넣은 제품 데이터가 장표에 그려졌는지만 본다.
    assert "하이드라 세럼" in texts
