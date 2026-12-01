from __future__ import annotations

from datetime import date, datetime

import pytest

from app.models.collection import DataLabSeries, RawSourceItem, SnsTopPost
from app.models.project import CompetitorTarget, Project
from app.schemas.common import SectionCode, SummarySplitMode
from app.services.datalab_metrics_service import DataLabMetricsService
from app.services.deck_blueprint import build_deterministic_deck
from app.services.deck_synthesizer import DeckSynthesizer
from app.services.press_metrics_service import PressMetricsService
from app.services.sns_ranking_service import SnsRankingService


def _make_project() -> Project:
    proj = Project(
        id="proj-phase1-01",
        name="알파브랜드 트래블 기어 팩트북",
        brand_name="알파브랜드",
        product_name="스마트 백팩",
        industry_category="패션/잡화",
        analysis_track="REVIEW_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 25),
        summary_split_mode=SummarySplitMode.SPLIT_2.value,
    )
    proj.competitors = [
        CompetitorTarget(
            project_id="proj-phase1-01",
            brand_name="베타브랜드",
            product_name="노마드 백팩",
            display_order=0,
        ),
        CompetitorTarget(
            project_id="proj-phase1-01",
            brand_name="감마브랜드",
            product_name="어반 팩",
            display_order=1,
        ),
    ]
    return proj


def test_sns_anomaly_detection_flags_paid_ads_and_collab_skew() -> None:
    paid_posts = [
        {
            "rank_order": 1,
            "platform": "INSTAGRAM",
            "views": 1_000_000,
            "likes": 300,
            "comments": 10,
            "is_creator_collab": False,
        },
        {
            "rank_order": 2,
            "platform": "INSTAGRAM",
            "views": 2_000,
            "likes": 120,
            "comments": 8,
            "is_creator_collab": False,
        },
    ]
    res = SnsRankingService.analyze_sns_anomalies(paid_posts, follower_count=50_000)
    assert res["paid_ad_post_count"] == 1
    assert res["per_post_metrics"][0]["paid_ad_suspected"] is True
    assert res["per_post_metrics"][0]["engagement_rate_pct"] == 0.031
    assert res["per_post_metrics"][0]["views_to_followers_ratio"] == 20.0

    collab_heavy = [
        {
            "rank_order": 1,
            "platform": "INSTAGRAM",
            "views": 40_000,
            "likes": 1_800,
            "comments": 120,
            "is_creator_collab": True,
        },
        {
            "rank_order": 2,
            "platform": "INSTAGRAM",
            "views": 1_500,
            "likes": 90,
            "comments": 10,
            "is_creator_collab": False,
        },
    ]
    collab_res = SnsRankingService.analyze_sns_anomalies(collab_heavy, follower_count=10_000)
    assert collab_res["paid_ad_post_count"] == 0
    assert collab_res["collab_view_share_pct"] > 70.0
    # 유형 이름(문구)은 바뀔 수 있으니, 광고형과 협업 쏠림형이 서로 다른 유형으로 갈리는지만 본다.
    assert res["account_archetype"] and collab_res["account_archetype"]
    assert res["account_archetype"] != collab_res["account_archetype"]


def test_three_way_hashtags_splits_own_competitor_and_behavior_format() -> None:
    own_posts = [
        {"caption": "알파브랜드 신상 백팩 화보 공개 #알파브랜드 #스마트백팩 #일상"},
        {"caption": "주말 여행 필수품 소개 #알파브랜드 #신상"},
    ]
    comp_posts = [
        {"caption": "베타브랜드 수납력 실사용 리뷰 #베타브랜드 #짐싸기 #언박싱 #하울"},
    ]
    sources = [
        RawSourceItem(
            project_id="proj-phase1-01",
            section_code=SectionCode.CONSUMER.value,
            provider="APIFY",
            channel="naver_blog",
            title="최근 숏폼에서는 #짐싸기 #언박싱 #하울 포맷이 대세",
            content="#감마브랜드 비교 후기 및 언박싱 테스트 공유",
            source_url="https://blog.naver.com/test/1",
        )
    ]
    out = SnsRankingService.analyze_three_way_hashtags(
        own_posts=own_posts,
        comp_posts=comp_posts,
        sources=sources,
        brand_name="알파브랜드",
        competitor_names=["베타브랜드", "감마브랜드"],
        product_name="스마트 백팩",
    )
    own_tags = [t["tag"] for t in out["own_tags"]]
    comp_tags = [t["tag"] for t in out["competitor_tags"]]
    beh_tags = [t["tag"] for t in out["behavior_trend_tags"]]

    assert "#알파브랜드" in own_tags
    assert "#베타브랜드" in comp_tags
    assert "#감마브랜드" in comp_tags
    assert any(tag in beh_tags for tag in ("#짐싸기", "#언박싱", "#하울"))
    assert 0.0 <= out["owned_format_alignment_pct"] <= 100.0


def test_press_clustering_separates_syndicated_pr_from_unique_issues() -> None:
    sources = [
        RawSourceItem(
            project_id="proj-phase1-01",
            section_code=SectionCode.OWN.value,
            provider="APIFY",
            channel="news_press",
            title="[경제뉴스] 알파브랜드 스마트 백팩 가을 신규 라인업 출시",
            content="알파브랜드는 스마트 백팩 가을 신규 라인업을 출시한다고 밝혔다.",
            source_url="https://news.example.com/1",
            metadata_json={"brand_name": "알파브랜드", "published_date_raw": "2026-10-01"},
        ),
        RawSourceItem(
            project_id="proj-phase1-01",
            section_code=SectionCode.OWN.value,
            provider="APIFY",
            channel="news_press",
            title="알파브랜드, 스마트 백팩 가을 신규 라인업 출시 발표",
            content="알파브랜드는 스마트 백팩 가을 신규 라인업을 출시한다고 밝혔다.",
            source_url="https://news.example.com/2",
            metadata_json={"brand_name": "알파브랜드", "published_date_raw": "2026-10-01"},
        ),
        RawSourceItem(
            project_id="proj-phase1-01",
            section_code=SectionCode.OWN.value,
            provider="APIFY",
            channel="news_press",
            title="알파브랜드 가을 신규 라인업 스마트 백팩 출시",
            content="알파브랜드 관계자는 신제품을 선보인다고 밝혔다.",
            source_url="https://news.example.com/3",
            metadata_json={"brand_name": "알파브랜드", "published_date_raw": "2026-10-02"},
        ),
        RawSourceItem(
            project_id="proj-phase1-01",
            section_code=SectionCode.OWN.value,
            provider="APIFY",
            channel="news_press",
            title="알파브랜드 스마트 백팩 신규 라인업 가을 출시",
            content="보도자료 기반 신규 출시 안내.",
            source_url="https://news.example.com/4",
            metadata_json={"brand_name": "알파브랜드", "published_date_raw": "2026-10-02"},
        ),
        RawSourceItem(
            project_id="proj-phase1-01",
            section_code=SectionCode.OWN.value,
            provider="APIFY",
            channel="news_press",
            title="심층 취재: 백팩 시장 내구성과 소비자 구매 기준 변화 분석",
            content="알파브랜드 등 주요 브랜드 제품의 소재 경쟁력을 현장 인터뷰로 분석했다.",
            source_url="https://news.example.com/5",
            metadata_json={"brand_name": "알파브랜드", "published_date_raw": "2026-10-15"},
        ),
    ]
    summary = PressMetricsService.summarize_press(
        sources=sources, brand_names=["알파브랜드"]
    )
    assert summary["total_articles"] == 5
    assert summary["unique_issue_count"] == 2
    assert summary["top_clusters"][0]["outlet_count"] == 4
    assert summary["pr_release_ratio_pct"] == 80.0
    assert summary["editorial_ratio_pct"] == 20.0


def test_macro_own_decoupling_detects_divergence() -> None:
    series = [
        DataLabSeries(
            project_id="proj-phase1-01",
            metric_type="SEARCH_TREND",
            group_label="백팩 시장 수요",
            owner_type="INDUSTRY",
            period_start=date(2026, 9, 1),
            period_end=date(2026, 11, 25),
            points_json=[
                {"period": "2026-09-01", "ratio": 40.0},
                {"period": "2026-10-15", "ratio": 47.4},
            ],
            share_of_search_pct=60.0,
            growth_rate_pct=18.5,
        ),
        DataLabSeries(
            project_id="proj-phase1-01",
            metric_type="SEARCH_TREND",
            group_label="알파브랜드",
            owner_type="OWN",
            period_start=date(2026, 9, 1),
            period_end=date(2026, 11, 25),
            points_json=[
                {"period": "2026-09-01", "ratio": 50.0},
                {"period": "2026-10-15", "ratio": 44.4},
            ],
            share_of_search_pct=40.0,
            growth_rate_pct=-11.2,
        ),
    ]
    dec = DataLabMetricsService.detect_macro_own_decoupling(series)
    assert dec["is_decoupled"] is True
    assert dec["macro_growth_pct"] == 18.5
    assert dec["own_growth_pct"] == -11.2
    assert dec["gap_pct"] == -29.7
    assert dec["headline_hint"]


@pytest.mark.asyncio
async def test_phase1_deterministic_deck_and_synthesizer_grounding() -> None:
    project = _make_project()
    sources = [
        RawSourceItem(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            provider="APIFY",
            channel="news_press",
            title="알파브랜드 스마트 백팩 신규 컬렉션 출시",
            content="알파브랜드는 스마트 백팩 신규 컬렉션을 출시한다고 밝혔다.",
            source_url="https://news.example.com/p1",
            metadata_json={"brand_name": "알파브랜드", "published_date_raw": "2026-10-10"},
        )
    ]
    sns_posts = [
        SnsTopPost(
            project_id=project.id,
            owner_type="OWN",
            brand_label="알파브랜드",
            platform="INSTAGRAM",
            post_url="https://instagram.com/p/abc",
            caption="출근길 스마트 백팩 #알파브랜드 #언박싱",
            published_at=datetime(2026, 10, 12),
            views=120_000,
            likes=45,
            comments=3,
            engagement_score=100.0,
            rank_order=1,
            is_creator_collab=False,
        )
    ]
    dl = [
        DataLabSeries(
            project_id=project.id,
            metric_type="SEARCH_TREND",
            group_label="백팩 시장",
            owner_type="INDUSTRY",
            period_start=date(2026, 9, 1),
            period_end=date(2026, 11, 25),
            points_json=[{"period": "2026-09-01", "ratio": 40.0}, {"period": "2026-11-01", "ratio": 50.0}],
            share_of_search_pct=65.0,
            growth_rate_pct=15.0,
            peak_date="2026-11-01",
            peak_value=50.0,
            methodology_note="출처: 네이버 데이터랩 테스트",
        ),
        DataLabSeries(
            project_id=project.id,
            metric_type="SEARCH_TREND",
            group_label="알파브랜드",
            owner_type="OWN",
            period_start=date(2026, 9, 1),
            period_end=date(2026, 11, 25),
            points_json=[{"period": "2026-09-01", "ratio": 45.0}, {"period": "2026-11-01", "ratio": 38.0}],
            share_of_search_pct=35.0,
            growth_rate_pct=-10.0,
            peak_date="2026-09-01",
            peak_value=45.0,
            methodology_note="출처: 네이버 데이터랩 테스트",
        ),
    ]

    deck = build_deterministic_deck(
        project=project,
        sources=sources,
        facts=[],
        datalab_series=dl,
        sns_posts=sns_posts,
        media_assets=[],
        split_mode=SummarySplitMode.SPLIT_2,
    )
    by_type = {s.slide_type: s for s in deck}

    # 사용 장면 카드는 LLM 이 근거로 채울 때만 그린다 — 결정적 초안에는 고정 일반론 행이 없어야 한다 (#39)
    assert by_type["CONSUMER_TARGET"].table_json is None

    press_kpis = by_type["OWN_PRESS_ANALYSIS"].kpi_cards_json or []
    assert press_kpis  # 보도 분석 지표 카드가 채워진다 (주요 주제·보도가 몰린 달)
    assert press_kpis[0]["label"] == "가장 많이 다룬 주제"
    press_meta = (by_type["OWN_PRESS_ANALYSIS"].visual_assets_json[0] or {}).get("metadata") or {}
    assert "reading_guide" in press_meta

    trends_meta = (by_type["CONSUMER_TRENDS_SOCIAL"].visual_assets_json[0] or {}).get("metadata") or {}
    assert "hashtag_3way" in trends_meta

    ctx = DeckSynthesizer._build_evidence_context(
        project=project,
        sources=sources,
        facts=[],
        datalab_series=dl,
        sns_posts=sns_posts,
    )
    assert ctx["sns_anomalies"]["instagram"]["paid_ad_post_count"] == 1
    # LLM 에는 보도 주제·시기 분포만 넘긴다 (중복·고유 이슈 같은 수집 품질 지표는 장표 내용이 아님)
    assert ctx["press_overview"]["topics"][0]["value"] == 1
    assert "press_clustering" not in ctx
    assert ctx["macro_own_decoupling"]["is_decoupled"] is True
    assert "#언박싱" in [t["tag"] for t in ctx["hashtag_3way"]["behavior_trend_tags"]]
