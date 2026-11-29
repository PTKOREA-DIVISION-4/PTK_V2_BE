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

    # Verify OWN_NEW_PRODUCTS does NOT emit SCREEN_ANNOTATED (uses showcase cards),
    # while OWN_CREATOR_COLLABS emits zone-anchored SCREEN_ANNOTATED
    assert by_type["OWN_NEW_PRODUCTS"].visual_assets_json == []

    collab_asset = by_type["OWN_CREATOR_COLLABS"].visual_assets_json[0]
    assert collab_asset["asset_type"] == "SCREEN_ANNOTATED"
    assert collab_asset["local_path"] == str(card_own)
    assert [a.get("zone") for a in collab_asset["metadata"]["annotations"]] == ["visual", "metrics", "caption"]

    # Verify CASE_STUDY_BOARD emitted on COMPETITOR_MARKETING_DETAIL & CONSUMER_BENCHMARK_DETAIL
    comp_case = by_type["COMPETITOR_MARKETING_DETAIL"].visual_assets_json[0]
    assert comp_case["asset_type"] == "CASE_STUDY_BOARD"
    assert len(comp_case["metadata"]["frames"]) == 3
    assert comp_case["metadata"]["frames"][0]["local_path"] == str(card_comp)
    assert len(comp_case["metadata"]["voc_bubbles"]) >= 1

    bench_case = by_type["CONSUMER_BENCHMARK_DETAIL"].visual_assets_json[0]
    assert bench_case["asset_type"] == "CASE_STUDY_BOARD"
    assert len(bench_case["metadata"]["execution_points"]) == 3

    # Verify _apply_synthesis preserves zone-anchored labels for SCREEN_ANNOTATED and syncs CASE_STUDY_BOARD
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

    synced_ann = by_type["OWN_CREATOR_COLLABS"].visual_assets_json[0]["metadata"]["annotations"]
    assert synced_ann[0]["zone"] == "visual"
    assert synced_ann[0]["label"] == "① 콘텐츠·포맷"
    assert "실사용 숏폼 포맷" in synced_ann[0]["detail"]

    synced_exec = by_type["COMPETITOR_MARKETING_DETAIL"].visual_assets_json[0]["metadata"]["execution_points"]
    assert any("릴스 챌린지" in pt for pt in synced_exec)

    # Render full PPTX including Showcase Cards + SCREEN_ANNOTATED + CASE_STUDY_BOARD and verify 0 sub_9pt_runs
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
    joined = "\n".join(texts)
    assert "핵심 USP" in joined
    assert "타깃·포지션" in joined
    assert "진행 방식" in joined
    assert "소비자 반응 (VOC)" in joined
