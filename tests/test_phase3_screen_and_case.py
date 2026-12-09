from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from pptx import Presentation

from app.integrations.media_downloader import MediaDownloader
from app.models.collection import DataLabSeries, MediaAsset, RawSourceItem, SnsTopPost
from app.models.factbook import FactItem
from app.models.project import CompetitorTarget, Project
from app.schemas.common import SectionCode, SummarySplitMode
from app.services.deck_blueprint import build_deterministic_deck
from app.services.deck_synthesizer import DeckSynthesizer
from app.services.ppt_renderer.renderer import PPTXRenderer


def _make_project() -> Project:
    proj = Project(
        id="proj-phase3-01",
        name="알파브랜드 스킨케어 팩트북",
        brand_name="알파브랜드",
        product_name="수분 세럼",
        industry_category="뷰티/스킨케어",
        analysis_track="REVIEW_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 25),
    )
    proj.competitors = [
        CompetitorTarget(
            project_id="proj-phase3-01",
            brand_name="베타브랜드",
            product_name="진정 토너",
            display_order=0,
        ),
        CompetitorTarget(
            project_id="proj-phase3-01",
            brand_name="감마브랜드",
            product_name="장벽 크림",
            display_order=1,
        ),
    ]
    return proj


def test_phase3_screen_annotated_and_case_board_generation_sync_and_pptx(tmp_path: Path) -> None:
    project = _make_project()
    downloader = MediaDownloader(media_root=tmp_path / "media")
    card_own = downloader.create_placeholder_card(
        project_id=project.id,
        filename="own_collab.png",
        title="알파브랜드 크리에이터 협업",
        subtitle="조회 32만",
    )
    card_comp = downloader.create_placeholder_card(
        project_id=project.id,
        filename="comp_campaign.png",
        title="베타브랜드 챌린지",
        subtitle="조회 18만",
    )

    media_assets = [
        MediaAsset(
            id="ma-own-1",
            project_id=project.id,
            asset_type="SNS_THUMBNAIL",
            local_path=str(card_own),
            caption="협업 썸네일",
        ),
        MediaAsset(
            id="ma-comp-1",
            project_id=project.id,
            asset_type="SNS_THUMBNAIL",
            local_path=str(card_comp),
            caption="경쟁 캠페인 썸네일",
        ),
    ]
    sources = [
        RawSourceItem(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            provider="PERPLEXITY",
            channel="official_mall",
            title="알파브랜드 수분 세럼 2세대 공식 스펙 및 USP 안내",
            content="히알루론산 복합체와 48시간 보습 지속 임상 테스트 결과를 공식몰에서 공개함.",
            source_url="https://alphamall.example.com/serum-usp",
            evidence_quote="48시간 보습 지속 및 저자극 테스트 완료",
            published_at=datetime(2026, 10, 5),
        ),
        RawSourceItem(
            project_id=project.id,
            section_code=SectionCode.CONSUMER.value,
            provider="APIFY",
            channel="naver_blog",
            title="베타브랜드 수분 진정 챌린지 실사용 후기",
            content="소비자 참여형 릴스 챌린지 이후 자사몰 검색 유입이 증가함.",
            source_url="https://blog.naver.com/example/2",
            evidence_quote="끈적임 없이 빠르게 흡수되어 아침 메이크업 전에 좋다는 반응 다수",
            sentiment="POSITIVE",
        ),
    ]
    facts = [
        FactItem(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            category_tag="USP",
            claim_text="저분자 히알루론산 5중 배합으로 속건조 개선 소구",
            evidence_quote="48시간 보습 임상 완료",
            source_name="알파브랜드 공식몰",
            source_url="https://alphamall.example.com/serum-usp",
            is_quote_verified=True,
        ),
        FactItem(
            project_id=project.id,
            section_code=SectionCode.COMPETITOR.value,
            category_tag="MARKETING",
            claim_text="베타브랜드는 숏폼 체험 챌린지를 통해 20대 여성층 접점 확대",
            evidence_quote="체험단 500명 동시 리뷰 전개",
            source_name="경쟁 리서치",
            is_quote_verified=True,
        ),
    ]
    sns_posts = [
        SnsTopPost(
            project_id=project.id,
            owner_type="OWN",
            brand_label="알파브랜드 협업",
            platform="INSTAGRAM",
            post_url="https://instagram.com/p/collab1",
            caption="크리에이터 아침 루틴 속 알파브랜드 수분 세럼 #협찬 #알파브랜드",
            published_at=datetime(2026, 10, 12),
            views=320_000,
            likes=2_400,
            comments=180,
            engagement_score=34_000.0,
            rank_order=1,
            is_creator_collab=True,
            media_asset_id="ma-own-1",
        ),
        SnsTopPost(
            project_id=project.id,
            owner_type="COMPETITOR",
            brand_label="베타브랜드",
            platform="INSTAGRAM",
            post_url="https://instagram.com/p/comp1",
            caption="베타브랜드 7일 진정 챌린지 릴스",
            published_at=datetime(2026, 10, 14),
            views=180_000,
            likes=1_900,
            comments=140,
            engagement_score=20_000.0,
            rank_order=1,
            is_creator_collab=False,
            media_asset_id="ma-comp-1",
        ),
    ]
    dl = [
        DataLabSeries(
            project_id=project.id,
            metric_type="SEARCH_TREND",
            group_label="알파브랜드",
            owner_type="OWN",
            period_start=date(2026, 9, 1),
            period_end=date(2026, 11, 25),
            points_json=[{"period": "2026-09-01", "ratio": 50.0}, {"period": "2026-11-01", "ratio": 58.0}],
            share_of_search_pct=55.0,
            growth_rate_pct=16.0,
            peak_date="2026-11-01",
            peak_value=58.0,
            methodology_note="출처: 네이버 데이터랩 테스트",
        )
    ]

    deck = build_deterministic_deck(
        project=project,
        sources=sources,
        facts=facts,
        datalab_series=dl,
        sns_posts=sns_posts,
        media_assets=media_assets,
        split_mode=SummarySplitMode.SPLIT_2,
    )
    by_type = {s.slide_type: s for s in deck}

    # OWN_NEW_PRODUCTS uses showcase cards; OWN_CREATOR_COLLABS uses TOP5-style thumbnail cards (#39)
    assert by_type["OWN_NEW_PRODUCTS"].visual_assets_json == []

    collab_slide = by_type["OWN_CREATOR_COLLABS"]
    assert collab_slide.table_json is None
    collab_asset = collab_slide.visual_assets_json[0]
    assert collab_asset["asset_type"] == "SNS_TOP5_CARD"
    assert collab_asset["local_path"] == str(card_own)
    assert collab_asset["metadata"]["is_highlight"] is True

    # CASE_STUDY_BOARD: only real captured frames, no hardcoded execution points or fake cuts (#39)
    comp_slide = by_type["COMPETITOR_MARKETING_DETAIL"]
    assert comp_slide.table_json is None
    comp_case = comp_slide.visual_assets_json[0]
    assert comp_case["asset_type"] == "CASE_STUDY_BOARD"
    assert len(comp_case["metadata"]["frames"]) == 1
    assert comp_case["metadata"]["frames"][0]["local_path"] == str(card_comp)
    assert all(not fr.get("is_fallback") for fr in comp_case["metadata"]["frames"])
    assert comp_case["metadata"]["execution_points"] == []
    assert len(comp_case["metadata"]["voc_bubbles"]) >= 1

    # 4-6·4-7 are merged into one benchmark slide
    assert "CONSUMER_BENCHMARK_DETAIL" not in by_type
    assert by_type["CONSUMER_BENCHMARKS"].table_json is None

    # _apply_synthesis fills the board's execution points from the LLM table, then the table itself is dropped
    DeckSynthesizer._apply_synthesis(
        deck,
        {
            "own_creator_collabs": {
                "headcopy": "크리에이터 아침 루틴 협업 릴스 32만 조회 달성",
                "bullets": [
                    {"claim": "실사용 숏폼 포맷이 초반 시선 이탈 방지에 기여함"},
                    {"claim": "조회 32만 대비 참여율 0.81%로 오가닉 반응 양호"},
                    {"claim": "해시태그 검색 유입 연계 캠페인 확대 필요"},
                ],
            },
            "own_new_products": {
                "headcopy": "저분자 보습 USP 강화로 핵심 타깃 전환 확대",
                "table": {
                    "headers": ["라인업", "USP", "타깃"],
                    "rows": [
                        ["2세대 세럼", "5중 히알루론산 속보습", "건성·민감 피부"],
                        ["미니 앰플", "휴대용 트래블 규격", "2030 첫 구매층"],
                    ],
                },
                "bullets": [{"claim": "보습 지속력 임상 근거 강조", "evidence_quote": "전면에 내세웠다."}],
            },
            "competitor_marketing_detail": {
                "headcopy": "경쟁사 숏폼 챌린지 기반 바이럴 성과 극대화",
                "table": {
                    "headers": ["마케팅 축", "실행 사례", "시사점"],
                    "rows": [
                        ["릴스 챌린지", "7일 피부 변화 인증 캠페인", "자사 참여형 포맷 도입 필요"],
                        ["샘플 시딩", "올리브영 기획팩 연동 증정", "체험 전환 경로 단축"],
                    ],
                },
                "bullets": [{"claim": "참여형 챌린지 결합 시 저장·공유 상승"}],
            },
        },
        SummarySplitMode.SPLIT_2,
        project,
    )
    from app.services.deck_sections import sanitize_slide_draft

    sanitize_slide_draft(by_type["OWN_NEW_PRODUCTS"])
    eq_cleaned = by_type["OWN_NEW_PRODUCTS"].bullets_json[0]["evidence_quote"] or ""
    assert not eq_cleaned.endswith("내세웠다.")

    synced_exec = by_type["COMPETITOR_MARKETING_DETAIL"].visual_assets_json[0]["metadata"]["execution_points"]
    assert any("릴스 챌린지" in pt for pt in synced_exec)
    sanitize_slide_draft(by_type["COMPETITOR_MARKETING_DETAIL"])
    assert by_type["COMPETITOR_MARKETING_DETAIL"].table_json is None

    # Render full PPTX including Showcase Cards + collab cards + CASE_STUDY_BOARD and verify 0 sub_9pt_runs
    out_pptx = tmp_path / "phase3_screen_and_case.pptx"
    rendered = PPTXRenderer().render(
        project=project,
        slides=deck,
        datalab_series=dl,
        output_path=out_pptx,
    )
    assert rendered == len(deck)
    assert out_pptx.exists()

    prs = Presentation(str(out_pptx))
    sub_9pt_runs = 0
    texts: list[str] = []
    for s in prs.slides:
        for sh in s.shapes:
            if getattr(sh, "has_text_frame", False):
                texts.append(sh.text)
            frames = (
                [c.text_frame for r in sh.table.rows for c in r.cells]
                if getattr(sh, "has_table", False)
                else ([sh.text_frame] if getattr(sh, "has_text_frame", False) else [])
            )
            for tf in frames:
                for p in tf.paragraphs:
                    ps = p.font.size.pt if (p.font and p.font.size) else None
                    if ps is not None and ps < 8.95:
                        sub_9pt_runs += 1
                    for r in p.runs:
                        rs = (r.font.size.pt if (r.font and r.font.size) else None) or ps
                        if rs is not None and rs < 8.95:
                            sub_9pt_runs += 1
    assert sub_9pt_runs == 0
    assert any(t.strip() for t in texts)


def test_hygiene_evidence_and_slide_style_persistence(tmp_path: Path) -> None:
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from app.schemas.review import SlideDraftUpdateRequest, SlideVisualAsset
    from app.services.review_service import ReviewService

    proj = _make_project()
    now = datetime(2026, 11, 20, 10, 0)
    long_pos = "세럼이 정말 촉촉하고 흡수가 빨라서 환절기 내내 당김 없이 하루 종일 보습이 유지되어 재구매 의사 백퍼센트입니다"
    sources = [
        RawSourceItem(
            id="news-1",
            project_id=proj.id,
            section_code=SectionCode.OWN.value,
            provider="APIFY",
            channel="naver_news",
            title="알파브랜드 수분 세럼 리뉴얼 출시",
            content="보습 라인 강화",
            evidence_quote="보습 라인 강화",
            source_url="https://news.example.com/1",
            published_at=now,
            sentiment="NEUTRAL",
        ),
        RawSourceItem(
            id="voc-long-pos",
            project_id=proj.id,
            section_code=SectionCode.CONSUMER.value,
            provider="APIFY",
            channel="naver_cafe",
            title="세럼 한 달 실사용 후기",
            content=long_pos,
            evidence_quote=long_pos,
            source_url="https://cafe.example.com/123",
            published_at=now,
            sentiment="POSITIVE",
        ),
    ]
    facts = [
        FactItem(
            id="f-own",
            project_id=proj.id,
            section_code=SectionCode.OWN.value,
            claim_text="주력 세럼 리뉴얼",
            evidence_quote="보습 라인 강화",
            source_name="네이버 뉴스",
            source_url="https://news.example.com/1",
        )
    ]

    deck = build_deterministic_deck(
        project=proj,
        facts=facts,
        sources=sources,
        datalab_series=[],
        sns_posts=[],
        media_assets=[],
        split_mode=SummarySplitMode.SPLIT_2,
    )
    by_type = {s.slide_type: s for s in deck}

    # 1. OWN_PRESS_ANALYSIS must not emit fake SCREEN_ANNOTATED
    press_slide = by_type["OWN_PRESS_ANALYSIS"]
    assert all(
        (a.get("asset_type") if isinstance(a, dict) else None) != "SCREEN_ANNOTATED"
        for a in (press_slide.visual_assets_json or [])
    )

    # 2. CONSUMER_VOC_VOICES emits EVIDENCE_INDEX and keeps >62 char quotes up to 110 chars
    voc_slide = by_type["CONSUMER_VOC_VOICES"]
    voc_assets = [a for a in (voc_slide.visual_assets_json or []) if isinstance(a, dict)]
    assert any(a.get("asset_type") == "EVIDENCE_INDEX" for a in voc_assets)
    ev_index = next(a for a in voc_assets if a.get("asset_type") == "EVIDENCE_INDEX")
    assert ev_index["metadata"]["items"][0]["source_url"] == "https://cafe.example.com/123"
    assert len(voc_slide.table_json["rows"][0][0]) > 65

    # 3. OWN_NEW_PRODUCTS drops hollow '-' USP rows in synthesis & omits '-' target footer in PPTX
    DeckSynthesizer._apply_synthesis(
        deck,
        {
            "own_new_products": {
                "headcopy": "유효 USP 보유 신제품 중심 포트폴리오 재편",
                "table": {
                    "headers": ["라인업", "핵심 스펙·차별점(USP)", "타깃·포지션"],
                    "rows": [
                        ["2세대 세럼", "5중 히알루론산 고보습 포뮬러", "-"],
                        ["미확인 라인", "-", "엔트리급"],
                    ],
                },
                "bullets": [{"claim": "검증된 USP 보유 라인 중심 집중"}],
            }
        },
        SummarySplitMode.SPLIT_2,
        proj,
    )
    prod_slide = by_type["OWN_NEW_PRODUCTS"]
    assert len(prod_slide.table_json["rows"]) == 1
    assert prod_slide.table_json["rows"][0][0] == "2세대 세럼"

    # 4. SlideDraftUpdateRequest accepts visual_assets and ReviewService.update_slide persists SLIDE_STYLE
    req = SlideDraftUpdateRequest(
        headcopy="편집된 헤드카피",
        visual_assets=[
            SlideVisualAsset(
                asset_type="SLIDE_STYLE",
                title="사용자 서식 오버라이드",
                metadata={
                    "styles": {
                        "headcopy": {"fontSize": 18, "bold": True, "color": "#E9501F"},
                        "footnote": {"fontSize": 8, "italic": True},
                    }
                },
            )
        ],
    )
    prod_slide.visual_assets_json = []

    mock_db = MagicMock()
    mock_db.commit = AsyncMock()
    svc = ReviewService(mock_db)
    svc.slide_repo.get_by_id = AsyncMock(return_value=prod_slide)  # type: ignore[method-assign]
    prod_slide.id = "slide-prod-1"
    prod_slide.review_status = "NEEDS_REVIEW"
    prod_slide.updated_at = now
    resp = asyncio.run(svc.update_slide(proj.id, "slide-prod-1", req))
    assert prod_slide.visual_assets_json[0]["asset_type"] == "SLIDE_STYLE"
    assert resp.visual_assets[0].asset_type == "SLIDE_STYLE"

    dividers = [s for s in deck if s.slide_type == "SECTION_DIVIDER"]
    assert len(dividers) >= 1
    assert all((d.kpi_cards_json or []) == [] and (d.bullets_json or []) == [] for d in dividers)

    out_pptx = tmp_path / "hygiene_and_style.pptx"
    rendered = PPTXRenderer().render(
        project=proj,
        slides=[dividers[0], prod_slide, voc_slide, press_slide],
        datalab_series=[],
        output_path=out_pptx,
    )
    assert rendered == 5
    prs = Presentation(str(out_pptx))
    sub_9pt = 0
    for s in prs.slides:
        for sh in s.shapes:
            if getattr(sh, "has_text_frame", False):
                for p in sh.text_frame.paragraphs:
                    ps = p.font.size.pt if (p.font and p.font.size) else None
                    if ps is not None and ps < 8.95:
                        sub_9pt += 1
                    for r in p.runs:
                        rs = (r.font.size.pt if (r.font and r.font.size) else None) or ps
                        if rs is not None and rs < 8.95:
                            sub_9pt += 1
    assert sub_9pt == 0


def test_issue83_charts_units_dates_and_channel_classification(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from app.integrations.apify_client import ApifyClient
    from app.services.ppt_renderer.chart_builder import (
        _normalize_unit_series,
        build_market_size_series_chart,
        build_positioning_map_chart,
        build_price_discount_chart,
        korean_number,
    )
    from app.services.press_relevance_service import extract_url_date, press_item_date

    # 1. Apify web URL channel classification (no legacy community_web bucket)
    assert ApifyClient._detect_channel_from_url("https://myblog.tistory.com/123") == "web_blog"
    assert ApifyClient._detect_channel_from_url("https://www.youtube.com/watch?v=abc") == "web_youtube"
    assert ApifyClient._detect_channel_from_url("https://www.mk.co.kr/news/123") == "web_news"
    assert ApifyClient._detect_channel_from_url("https://kin.naver.com/qna/detail.naver?d1id=1") == "naver_kin"
    assert ApifyClient._detect_channel_from_url("https://example.org/research/doc") == "web_document"

    # 2. URL date extraction fallback for press dates
    assert extract_url_date("https://news.example.com/2026/05/19/article") == "2026-05-19"
    assert extract_url_date("https://news.example.com/view?id=20260519001") == "2026-05-19"
    fake_item = SimpleNamespace(
        metadata_json={},
        content="브랜드 신제품 발표",
        published_at=None,
        source_url="https://news.example.com/2026/04/02/release",
    )
    assert press_item_date(fake_item) == "2026-04-02"

    # 3. KOSIS unit normalization: 58000 with '십억 원' -> 58조 원 (no double unit)
    norm_vals, base_unit = _normalize_unit_series([52000.0, 58000.0], "십억 원")
    assert base_unit == "원"
    assert korean_number(norm_vals[1]) == "58조"
    mkt_png = build_market_size_series_chart(
        items=[
            {"label": "2024", "value": 52000},
            {"label": "2025", "value": 58000, "highlight": True},
        ],
        unit="십억 원",
        output_path=tmp_path / "kosis_norm.png",
    )
    assert mkt_png is not None and mkt_png.exists()

    # 4. Low-price normalization in _apply_synthesis (< 1만원 -> 원) & chart render with equal list/sale
    proj = _make_project()
    deck = build_deterministic_deck(
        project=proj,
        facts=[],
        sources=[],
        datalab_series=[],
        sns_posts=[],
        media_assets=[],
        split_mode=SummarySplitMode.SPLIT_2,
    )
    DeckSynthesizer._apply_synthesis(
        deck,
        {
            "own_products_price": {
                "headcopy": "소용량 단품 기준 가격 구조",
                "table": {"headers": ["라인업", "포지션", "정가 → 실판매가"], "rows": [["샘플팩", "엔트리", "2,500원 → 2,500원"]]},
                "price_discount_items": [
                    {"label": "샘플팩 1입", "list_price": 0.25, "sale_price": 0.25, "discount_pct": 0},
                    {"label": "트라이얼", "list_price": 0.35, "sale_price": 0.28, "discount_pct": 20},
                ],
                "bullets": [{"claim": "소용량 단품 중심 진입 가격대 유지"}],
            }
        },
        SummarySplitMode.SPLIT_2,
        proj,
    )
    price_slide = next(s for s in deck if s.slide_type == "OWN_PRODUCTS_PRICE")
    price_asset = next(a for a in price_slide.visual_assets_json if a.get("asset_type") == "PRICE_DISCOUNT_BAR")
    assert price_asset["metadata"]["unit"] == "원"
    assert price_asset["metadata"]["items"][0]["list_price"] == 2500
    price_png = build_price_discount_chart(
        items=price_asset["metadata"]["items"],
        unit=price_asset["metadata"]["unit"],
        output_path=tmp_path / "price_won.png",
    )
    assert price_png is not None and price_png.exists()

    # 5. Positioning map with very close points renders cleanly
    pos_png = build_positioning_map_chart(
        points=[
            {"label": "알파브랜드", "sos": 31.2, "growth": 5.4, "is_own": True},
            {"label": "베타브랜드", "sos": 31.5, "growth": 5.6, "is_own": False},
            {"label": "감마브랜드", "sos": 18.0, "growth": -2.0, "is_own": False},
        ],
        output_path=tmp_path / "pos_map.png",
    )
    assert pos_png is not None and pos_png.exists()


def test_issue116_sns_long_url_handle_truncation_and_temp_charts_cleanup(tmp_path: Path) -> None:
    from app.schemas.project import SnsAccountInput

    # Long tracking URL (> 512 chars) and long percent-encoded path (> 120 chars) must succeed
    long_handle_seg = "a" * 180
    long_query = "utm_source=" + ("x" * 600)
    acc = SnsAccountInput(
        owner_type="OWN",
        brand_label="알파브랜드",
        account_url=f"https://www.youtube.com/@{long_handle_seg}?{long_query}",
    )
    assert len(acc.account_url) > 512
    assert len(acc.handle or "") == 120

    # PPTXRenderer cleans up temporary charts_* directories after saving
    proj = _make_project()
    deck = build_deterministic_deck(
        project=proj,
        facts=[],
        sources=[],
        datalab_series=[],
        sns_posts=[],
        media_assets=[],
        split_mode=SummarySplitMode.SPLIT_2,
    )
    out_pptx = tmp_path / "cleanup_test.pptx"
    rendered = PPTXRenderer().render(
        project=proj,
        slides=deck[:4],
        datalab_series=[],
        output_path=out_pptx,
    )
    assert rendered >= 4
    assert out_pptx.exists()
    leftover_chart_dirs = [p for p in tmp_path.iterdir() if p.is_dir() and p.name.startswith("charts_")]
    assert leftover_chart_dirs == []


