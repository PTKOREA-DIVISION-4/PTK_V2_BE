from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from app.integrations.web_image_extractor import (
    WebDocumentImageExtractor,
    _is_safe_public_url,
    extract_image_urls_from_html,
)
from app.models.collection import MediaAsset, RawSourceItem, SnsTopPost
from app.models.factbook import FactItem, SlideDraft
from app.models.project import CompetitorTarget, Project
from app.schemas.common import SectionCode, SummarySplitMode
from app.services.brand_name_guard import (
    apply_brand_name_guard,
    detect_sns_brand_mismatches,
    normalize_brand_typos,
)
from app.services.collection_orchestrator import discover_competitor_sns_targets
from app.services.deck_blueprint import build_deterministic_deck
from app.services.deck_synthesizer import DeckSynthesizer
from app.services.ppt_renderer.renderer import PPTXRenderer


def _sample_project() -> Project:
    proj = Project(
        id="proj-feedback-1",
        name="테스트 팩트북",
        brand_name="알파브랜드",
        product_name="대표라인",
        industry_category="패션/잡화",
        analysis_track="REVIEW_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 30),
        target_audience="2030 여성",
        benchmark_brands=["참고브랜드A", "참고브랜드B"],
        brief_note="인플루언서 협업 사례 중심 분석 요청",
    )
    proj.competitors = [
        CompetitorTarget(brand_name="베타볼트", product_name="라인B", display_order=0),
        CompetitorTarget(brand_name="감마기어", product_name="라인C", display_order=1),
        CompetitorTarget(brand_name="델타트립", product_name="라인D", display_order=2),
    ]
    return proj


def test_brand_typo_normalization_and_sns_mismatch_guard() -> None:
    proj = _sample_project()
    fixed, corr = normalize_brand_typos("베타볼드 인스타그램 캠페인과 알파브랜트 비교", ["알파브랜드", "베타볼트"])
    assert "베타볼트" in fixed
    assert "알파브랜드" in fixed
    assert len(corr) >= 2

    mismatch_slide = SlideDraft(
        project_id=proj.id,
        section_code=SectionCode.COMPETITOR.value,
        slide_order=10,
        slide_type="COMPETITOR_SNS_TOP5",
        title="3-4. 경쟁사 분석 — 경쟁사 공식 SNS",
        headcopy="베타볼드 인스타그램 릴스 고성과 패턴",
        visual_assets_json=[
            {
                "asset_type": "SNS_TOP5_CARD",
                "title": "TOP 1 | 감마기어",
                "metadata": {"brand_label": "감마기어", "platform": "INSTAGRAM"},
            }
        ],
    )
    apply_brand_name_guard([mismatch_slide], proj)
    assert "감마기어" in mismatch_slide.headcopy
    assert "베타볼드" not in mismatch_slide.headcopy
    assert detect_sns_brand_mismatches([mismatch_slide], ["알파브랜드", "베타볼트", "감마기어", "델타트립"]) == []


def test_multi_competitor_sns_split_and_brand_marketing_details_and_trend_section(tmp_path: Path) -> None:
    proj = _sample_project()
    sns_posts = [
        SnsTopPost(
            project_id=proj.id,
            owner_type="COMPETITOR",
            brand_label="베타볼트",
            platform="INSTAGRAM",
            post_url="https://instagram.com/p/b1",
            caption="베타볼트 인기 게시물 1",
            published_at=datetime(2026, 10, 1),
            views=50000,
            likes=1200,
            comments=30,
            engagement_score=100.0,
            rank_order=1,
        ),
        SnsTopPost(
            project_id=proj.id,
            owner_type="COMPETITOR",
            brand_label="감마기어",
            platform="INSTAGRAM",
            post_url="https://instagram.com/p/g1",
            caption="감마기어 인기 게시물 1",
            published_at=datetime(2026, 10, 2),
            views=40000,
            likes=900,
            comments=20,
            engagement_score=90.0,
            rank_order=1,
        ),
    ]
    sources = [
        RawSourceItem(
            project_id=proj.id,
            section_code=SectionCode.COMPETITOR.value,
            provider="PERPLEXITY",
            channel="perplexity_research",
            title="베타볼트 디지털 캠페인 및 인플루언서 협업 분석",
            content="베타볼트는 공식 계정 https://www.instagram.com/betavolt_kr/ 에서 인플루언서 협업을 전개함.",
            source_url="https://example.com/betavolt",
            evidence_quote="베타볼트 인플루언서 릴스 캠페인 진행",
        ),
        RawSourceItem(
            project_id=proj.id,
            section_code=SectionCode.CONSUMER.value,
            provider="APIFY",
            channel="naver_blog",
            title="알파브랜드 대표라인 6개월 사용 후기",
            content="알파브랜드 대표라인은 가볍고 튼튼해서 만족도가 높음.",
            source_url="https://blog.naver.com/example/1",
            evidence_quote="알파브랜드 대표라인은 가볍고 튼튼해서 만족도가 높음",
            sentiment="POSITIVE",
        ),
        RawSourceItem(
            project_id=proj.id,
            section_code=SectionCode.CONSUMER.value,
            provider="APIFY",
            channel="naver_cafe",
            title="알파브랜드 가격 부담 후기",
            content="알파브랜드는 정가가 높아서 할인할 때만 구매하게 됨.",
            source_url="https://cafe.naver.com/example/2",
            evidence_quote="알파브랜드는 정가가 높아서 할인할 때만 구매하게 됨",
            sentiment="NEGATIVE",
        ),
    ]
    facts = [
        FactItem(
            project_id=proj.id,
            section_code=SectionCode.TREND_BENCHMARK.value,
            category_tag="TREND",
            claim_text="참고브랜드A의 2030 타겟 참여형 디지털 캠페인 성과 확인",
            evidence_quote="참여형 챌린지 확산",
            source_name="리서치",
            source_url="https://example.com/trend1",
        )
    ]

    # Auto-discovery finds unregistered competitor SNS handle
    discovered = discover_competitor_sns_targets(proj, sources, existing_brands={"감마기어"})
    assert any(d["brand_label"] == "베타볼트" and d["handle"] == "betavolt_kr" for d in discovered)

    deck = build_deterministic_deck(
        project=proj,
        sources=sources,
        facts=facts,
        datalab_series=[],
        sns_posts=sns_posts,
        media_assets=[],
        split_mode=SummarySplitMode.SPLIT_2,
    )

    # 1) Competitor collab posts must NOT leak into OWN_CREATOR_COLLABS
    comp_collab_post = SnsTopPost(
        project_id=proj.id,
        owner_type="COMPETITOR",
        brand_label="베타볼트",
        platform="INSTAGRAM",
        post_url="https://instagram.com/p/b_collab",
        caption="베타볼트 × 외부브랜드 협업",
        published_at=datetime(2026, 10, 3),
        views=80000,
        likes=1500,
        comments=10,
        engagement_score=120.0,
        rank_order=2,
        is_creator_collab=True,
    )
    own_collab_post = SnsTopPost(
        project_id=proj.id,
        owner_type="OWN",
        brand_label="알파브랜드",
        platform="INSTAGRAM",
        post_url="https://instagram.com/p/own_collab",
        caption="#광고 알파브랜드 크리에이터 협업",
        published_at=datetime(2026, 10, 4),
        views=60000,
        likes=1100,
        comments=15,
        engagement_score=110.0,
        rank_order=1,
        is_creator_collab=True,
    )
    deck_with_collabs = build_deterministic_deck(
        project=proj,
        sources=sources,
        facts=facts,
        datalab_series=[],
        sns_posts=[*sns_posts, comp_collab_post, own_collab_post],
        media_assets=[],
        split_mode=SummarySplitMode.SPLIT_2,
    )
    own_collab_slide = next(s for s in deck_with_collabs if s.slide_type == "OWN_CREATOR_COLLABS")
    own_collab_brands = [
        (a.get("metadata") or {}).get("brand_label")
        for a in (own_collab_slide.visual_assets_json or [])
        if a.get("asset_type") == "SNS_TOP5_CARD"
    ]
    assert own_collab_brands == ["알파브랜드"]

    # 2) Both competitors get their own COMPETITOR_SNS_TOP5 slide (no [:5] truncation!)
    comp_sns_slides = [s for s in deck if s.slide_type == "COMPETITOR_SNS_TOP5"]
    assert len(comp_sns_slides) == 2
    assert any("베타볼트" in s.title for s in comp_sns_slides)
    assert any("감마기어" in s.title for s in comp_sns_slides)

    # 2) Brand-by-brand marketing 6-axis detail slides (own + 3 competitors = 4 slides)
    brand_mkt_slides = [s for s in deck if s.slide_type == "COMPETITOR_MARKETING_BRAND_DETAIL"]
    assert len(brand_mkt_slides) == 4
    assert all(len((s.table_json or {}).get("rows") or []) == 6 for s in brand_mkt_slides)

    # Sync heatmap score into brand detail slide
    hm_slide = next(s for s in deck if s.slide_type == "COMPETITOR_MARKETING_6")
    hm_rows = hm_slide.visual_assets_json[0]["metadata"]["rows"]
    hm_rows[0]["scores"][1]["score"] = 5  # 베타볼트 디지털 캠페인 = 5점 최상
    DeckSynthesizer._sync_heatmap_and_brand_details(deck)
    beta_detail = next(s for s in brand_mkt_slides if "베타볼트" in s.title)
    assert beta_detail.table_json["rows"][0][1] == "5점 (최상)"

    # 3) Own-brand positive/negative cause deep-dive slide exists
    own_sent = next(s for s in deck if s.slide_type == "OWN_SENTIMENT_DEEP_DIVE")
    assert own_sent.table_json is not None
    assert len(own_sent.table_json["rows"]) == 2

    # 4) Trend section (PART 5) comes after CONSUMER (PART 4) and before SUMMARY (PART 6)
    sec_sequence = []
    for s in deck:
        if not sec_sequence or sec_sequence[-1] != s.section_code:
            sec_sequence.append(s.section_code)
    assert sec_sequence.index(SectionCode.CONSUMER.value) < sec_sequence.index(SectionCode.TREND_BENCHMARK.value)
    assert sec_sequence.index(SectionCode.TREND_BENCHMARK.value) < sec_sequence.index(SectionCode.SUMMARY_CONCLUSION.value)

    # Part 5 includes 4 dedicated brand-by-brand deep-dive case detail slides
    trend_case_slides = [s for s in deck if s.slide_type == "TREND_BENCHMARK_CASE_DETAIL"]
    assert len(trend_case_slides) == 4
    assert all(len((s.table_json or {}).get("rows") or []) == 4 for s in trend_case_slides)
    # Attach a real temp PNG photo to verify PPTX image rendering on TREND_BENCHMARK_CASE_DETAIL
    from PIL import Image
    sample_png = tmp_path / "sample_trend.png"
    Image.new("RGB", (400, 240), color=(30, 80, 140)).save(sample_png)
    trend_case_slides[0].visual_assets_json[0]["metadata"]["reference_images"] = [
        {"local_path": str(sample_png), "caption": "참고 브랜드 캠페인 사례", "channel": "언론 보도"}
    ]

    # Conclusion slide numbering matches summary split mode (SPLIT_2 -> 6-3, SPLIT_4 -> 6-5)
    concl_2 = next(s for s in deck if s.slide_type == "CONCLUSION_ASIS_TOBE")
    assert concl_2.title.startswith("6-3.")
    deck_split4 = build_deterministic_deck(
        project=proj,
        sources=sources,
        facts=facts,
        datalab_series=[],
        sns_posts=sns_posts,
        media_assets=[],
        split_mode=SummarySplitMode.SPLIT_4,
    )
    concl_4 = next(s for s in deck_split4 if s.slide_type == "CONCLUSION_ASIS_TOBE")
    assert concl_4.title.startswith("6-5.")

    # 5) PPTX renders cleanly with all new slide types & sections
    out_pptx = tmp_path / "feedback_test.pptx"
    count = PPTXRenderer().render(project=proj, slides=deck, datalab_series=[], output_path=out_pptx)
    assert count == len(deck)
    assert out_pptx.exists() and out_pptx.stat().st_size > 10_000


def test_web_document_image_extractor_parsing_and_ssrf_guard() -> None:
    html = """
    <html>
      <head>
        <meta property="og:image" content="/images/hero-campaign.jpg" />
        <meta name="twitter:image" content="https://cdn.example.com/tw-banner.png" />
      </head>
      <body>
        <img src="/assets/logo.png" width="40" height="40" />
        <img src="https://cdn.example.com/article-photo-1.jpg" />
        <img data-src="/media/inline-chart.webp" />
      </body>
    </html>
    """
    urls = extract_image_urls_from_html(html, "https://news.example.com/post/123", limit=4)
    assert urls[0] == "https://news.example.com/images/hero-campaign.jpg"
    assert "https://cdn.example.com/article-photo-1.jpg" in urls
    assert "https://news.example.com/media/inline-chart.webp" in urls
    assert all("logo.png" not in u for u in urls)

    # SSRF guard blocks local/private targets
    assert _is_safe_public_url("http://127.0.0.1/secret.png") is False
    assert _is_safe_public_url("http://localhost:8000/img.png") is False
    assert _is_safe_public_url("http://192.168.1.10/img.png") is False
    assert _is_safe_public_url("file:///etc/passwd") is False

    # Naver Blog URL mobile rewrite & high-res upgrade
    assert (
        WebDocumentImageExtractor._normalize_page_url("https://blog.naver.com/sampleid/224178432347")
        == "https://m.blog.naver.com/sampleid/224178432347"
    )
    assert (
        WebDocumentImageExtractor._upgrade_image_url("https://blogthumb.pstatic.net/img.png?type=w2")
        == "https://blogthumb.pstatic.net/img.png?type=w800"
    )


def test_sanitize_source_url_strips_tracking_and_url_columns_are_text() -> None:
    from sqlalchemy import Text
    from app.models.collection import MediaAsset, RawSourceItem, SnsTopPost
    from app.models.factbook import FactItem
    from app.services.text_cleanup import sanitize_source_url

    # Long commerce URL with tracking query (utparam-url / utm_*) shrinks to clean canonical URL
    bloated = (
        "https://m.example-mall.co.kr/vi/product/123456"
        "?utparam-url=" + ("x" * 1400) + "&utm_source=search&item_id=123456"
    )
    cleaned = sanitize_source_url(bloated)
    assert cleaned == "https://m.example-mall.co.kr/vi/product/123456?item_id=123456"

    # Non-tracking mega query still gets bounded safely
    mega = "https://example.com/path/article?payload=" + ("a" * 3000)
    bounded = sanitize_source_url(mega, max_len=2048)
    assert bounded == "https://example.com/path/article"

    # All DB URL columns use Text so MySQL never fails with 1406 Data too long
    for col in (
        RawSourceItem.__table__.c.source_url,
        MediaAsset.__table__.c.original_url,
        SnsTopPost.__table__.c.post_url,
        FactItem.__table__.c.source_url,
    ):
        assert isinstance(col.type, Text)
