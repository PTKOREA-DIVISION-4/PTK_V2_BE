"""#86 — 언론 기사 관련성·보도일, 채널 재분류, 부록 출처 자료명 (가명·합성 데이터)."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pytest

from app.models.collection import RawSourceItem
from app.models.project import CompetitorTarget, Project
from app.schemas.common import SectionCode, SummarySplitMode
from app.services.deck_blueprint import build_deterministic_deck
from app.services.localization import channel_label, classify_web_url, refine_channel
from app.services.ppt_renderer.channel_icons import normalize_channel_key
from app.services.press_metrics_service import PressMetricsService
from app.services.press_relevance_service import (
    brand_only_as_event_name,
    filter_relevant_press,
    is_listing_page,
    normalize_press_date,
    split_snippet_date,
)


def _project() -> Project:
    proj = Project(
        id="proj-86",
        name="알파브랜드 팩트북",
        brand_name="알파브랜드",
        product_name="알파면",
        industry_category="식품",
        analysis_track="MARKET_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 25),
        summary_split_mode=SummarySplitMode.SPLIT_2.value,
    )
    proj.competitors = [
        CompetitorTarget(project_id="proj-86", brand_name="베타브랜드", product_name="베타면", display_order=0)
    ]
    proj.sns_accounts = []
    return proj


def _news(title: str, content: str, url: str, brand: str = "알파브랜드", **meta: Any) -> RawSourceItem:
    return RawSourceItem(
        id=f"n-{abs(hash(url)) % 10_000}",
        project_id="proj-86",
        section_code=SectionCode.OWN.value,
        provider="APIFY",
        channel="news_press",
        title=title,
        content=content,
        source_url=url,
        published_at=datetime(2026, 11, 20, 9, 0),
        review_status="PENDING",
        metadata_json={"brand_name": brand, **meta},
    )


def test_snippet_date_is_read_as_press_date() -> None:
    assert split_snippet_date("2025. 5. 19. — 알파브랜드가 신제품을 선보였다") == (
        "2025-05-19",
        "알파브랜드가 신제품을 선보였다",
    )
    # 상대 날짜는 기준 시각(수집 시각)이 있을 때만 날짜로 바꾼다
    assert split_snippet_date("3일 전 — 본문", reference=datetime(2026, 11, 20))[0] == "2026-11-17"
    assert split_snippet_date("3일 전 — 본문")[0] is None
    assert normalize_press_date("2026-02-03T10:00:00Z") == "2026-02-03"
    assert normalize_press_date("날짜 없음") is None


def test_press_table_shows_dates_from_snippet_even_for_old_data() -> None:
    items = [
        _news("알파브랜드 알파면 신제품 출시", "2026. 10. 2. — 알파브랜드가 알파면 신제품을 출시했다", "https://news.example.com/a"),
        _news("알파브랜드 팝업스토어 오픈", "알파브랜드가 팝업스토어를 열었다", "https://news.example.com/b"),
    ]
    summary = PressMetricsService.summarize_press(sources=items, brand_names=["알파브랜드"])
    assert summary["sample_rows"][0][0] == "2026.10.02"  # 최근 보도가 먼저, 날짜 표기
    assert summary["sample_rows"][1][0] == "-"  # 원문에 날짜가 없으면 '-'
    assert summary["monthly_items"] == [{"label": "2026-10", "value": 1, "highlight": False}]


def test_rule_filter_drops_event_name_only_and_listing_pages() -> None:
    assert brand_only_as_event_name("제5회 알파브랜드배 세계바둑최강전 결승 대국", ["알파브랜드"])
    assert not brand_only_as_event_name("알파브랜드배 바둑 후원 이어 알파브랜드 신제품 출시", ["알파브랜드"])
    assert is_listing_page("사이트맵 매거진", "https://magazine.example.com/sitemap/2025/05/19")
    assert is_listing_page("경제팀 기자 - 매거진", "https://magazine.example.com/x")

    items = [
        _news("알파브랜드 알파면 신제품 출시", "알파브랜드가 알파면 신제품을 출시했다", "https://news.example.com/a"),
        _news("알파브랜드배 바둑 결승", "알파브랜드배 세계바둑최강전에서 우승했다", "https://news.example.com/go"),
    ]
    summary = PressMetricsService.summarize_press(sources=items, brand_names=["알파브랜드"])
    assert summary["total_articles"] == 1
    assert "바둑" not in str(summary["sample_rows"])


class _FakeClaude:
    def __init__(self, off_topic: list[int]) -> None:
        self.off_topic = off_topic
        self.calls = 0

    def is_configured(self) -> bool:
        return True

    async def complete_json(self, **_: Any) -> dict[str, Any]:
        self.calls += 1
        return {"off_topic": self.off_topic}


@pytest.mark.asyncio
async def test_llm_relevance_filter_removes_off_topic_articles_in_one_call() -> None:
    on_topic = _news("알파브랜드 신제품 출시", "알파브랜드가 신제품을 출시했다", "https://news.example.com/a")
    other_company = _news("감마은행 여행 서비스 출시", "감마은행이 서비스를 내놓고 알파브랜드 제품을 경품으로 준다", "https://news.example.com/c")
    event_only = _news("알파브랜드배 바둑 결승", "알파브랜드배 바둑 대회 결과", "https://news.example.com/go")
    voc = RawSourceItem(
        id="voc-1", project_id="proj-86", section_code=SectionCode.CONSUMER.value, provider="APIFY",
        channel="naver_blog", title="알파면 후기", content="맛있다", source_url="https://blog.naver.com/x/1",
    )
    claude = _FakeClaude(off_topic=[1])  # 규칙 통과분 [on_topic, other_company] 중 1번
    kept = await filter_relevant_press(
        claude,
        brand_names=["알파브랜드"],
        product_name="알파면",
        industry="식품",
        sources=[on_topic, other_company, event_only, voc],
    )
    assert kept == [on_topic, voc]
    assert claude.calls == 1


def test_web_results_are_reclassified_by_domain_and_shown_in_korean() -> None:
    assert classify_web_url("https://someone.tistory.com/12") == "web_blog"
    assert classify_web_url("https://www.youtube.com/watch?v=1") == "web_youtube"
    assert classify_web_url("https://kin.naver.com/qna/detail.naver?d1id=1") == "naver_kin"
    assert classify_web_url("https://www.reddit.com/r/x") == "web_community"
    assert classify_web_url("https://www.mk.co.kr/news/1") == "web_news"
    assert classify_web_url("https://example.org/page") == "web_document"
    assert refine_channel("community_web", "https://brunch.co.kr/@a/1") == "web_blog"
    assert refine_channel("naver_blog", "https://blog.naver.com/a") == "naver_blog"
    assert channel_label("naver_blog") == "네이버 블로그"
    assert channel_label("community_web") == "웹 문서"
    assert channel_label("instagram") == "인스타그램"
    assert channel_label("unknown_key") == "웹 문서"
    # 모르는 채널을 '공식'으로 표시하지 않는다
    assert normalize_channel_key("community_web") == "web_document"
    assert normalize_channel_key("블로그") == "web_blog"
    assert normalize_channel_key("네이버 블로그") == "naver_blog"
    assert normalize_channel_key("네이버 지식iN") == "naver_kin"


def test_appendix_rows_use_citation_titles_not_repeated_report_title() -> None:
    project = _project()
    research = RawSourceItem(
        id="r-1", project_id="proj-86", section_code=SectionCode.MARKET.value, provider="PERPLEXITY",
        channel="perplexity_research", title="시장 규모 리서치", content="시장 규모는 커지고 있다.",
        source_url="https://a.example.com/report",
        metadata_json={
            "citations": ["https://a.example.com/report", "https://www.mk.co.kr/news/2", "https://b.example.net/x"],
            "citation_titles": {"https://a.example.com/report": "식품 시장 보고서 2026"},
        },
    )
    blog = RawSourceItem(
        id="v-1", project_id="proj-86", section_code=SectionCode.CONSUMER.value, provider="APIFY",
        channel="community_web", title="알파면 솔직 후기", content="좋다", source_url="https://x.tistory.com/1",
    )
    deck = build_deterministic_deck(
        project=project, sources=[research, blog], facts=[], datalab_series=[], sns_posts=[],
        media_assets=[], split_mode=SummarySplitMode.SPLIT_2,
    )
    rows = next(s for s in deck if s.slide_type == "APPENDIX_SOURCES").table_json["rows"]
    by_url = {r[-1]: r for r in rows}
    assert by_url["https://a.example.com/report"][2] == "식품 시장 보고서 2026"
    assert by_url["https://www.mk.co.kr/news/2"][2] == "매일경제"
    assert by_url["https://www.mk.co.kr/news/2"][1] == "언론 보도"
    assert by_url["https://b.example.net/x"][2] == "b.example.net"
    assert by_url["https://x.tistory.com/1"][1] == "블로그"
    titles = [r[2] for r in rows]
    assert "시장 규모 리서치" not in titles
