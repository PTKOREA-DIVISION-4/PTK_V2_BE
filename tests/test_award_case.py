"""광고제 수상작·우수 캠페인 Case Study (#148).

실제 고객사·실측 수치 없이 가명 브랜드와 임의 URL 만 쓴다.
"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from app.integrations.anthropic_client import AnthropicClient
from app.integrations.media_downloader import MediaDownloader
from app.integrations.perplexity_client import PerplexityClient
from app.integrations.scrapecreators_client import ScrapeCreatorsClient
from app.integrations.web_image_extractor import WebDocumentImageExtractor
from app.models.collection import AwardCaseStudy, RawSourceItem
from app.models.project import Project
from app.schemas.common import SummarySplitMode
from app.services.award_case_service import (
    AWARD_CASE_CHANNEL,
    AWARD_ITEM_KEYS,
    NO_PUBLIC_DATA,
    build_deep_dive_query,
    build_discovery_queries,
    find_case_film_url,
    sanitize_case,
    sanitize_selection,
    youtube_thumbnail_url,
)
from app.services.collection_orchestrator import CollectionOrchestrator
from app.services.deck_sections import build_award_case_slides
from app.services.slide_pagination import paginate_slide

PID = "proj-award-01"
FILM = "https://www.youtube.com/watch?v=AbCdEfGhIj1"


def _project() -> Project:
    proj = Project(
        id=PID,
        name="샘플 수상작 팩트북",
        brand_name="Samplecos",
        product_name="Sample Serum",
        product_category="세럼",
        industry_category="뷰티",
        analysis_track="MARKET_CENTRIC",
        period_start=date(2026, 10, 1),
        period_end=date(2026, 12, 31),
        summary_split_mode=SummarySplitMode.SPLIT_2.value,
    )
    proj.keyword_groups = []
    proj.competitors = []
    proj.sns_accounts = []
    return proj


def _items(source: object = 1) -> dict:
    return {k: {"text": f"{k} 내용", "source": source} for k in AWARD_ITEM_KEYS}


def _case_dict(idx: int) -> dict:
    return {
        "rank_order": idx,
        "brand": f"Brand {idx}",
        "campaign": f"캠페인 {idx}",
        "award": "샘플 광고제 2025 금상",
        "headline": f"사례 {idx} 핵심",
        "items": {k: {"text": f"{k} 내용 {idx}", "source_url": f"https://news.example.com/{idx}"} for k in AWARD_ITEM_KEYS},
        "case_film_url": None,
        "images": [],
        "sources": [f"https://news.example.com/{idx}"],
    }


# ── 질의·선정·정리 ───────────────────────────────────────────────────────


def test_discovery_queries_cover_three_award_groups() -> None:
    qs = build_discovery_queries(_project())
    assert len(qs) == 3
    assert "칸 라이언즈" in qs[0].prompt and "에피" in qs[1].prompt and "대한민국광고대상" in qs[2].prompt
    deep = build_deep_dive_query({"brand": "Brand A", "campaign": "겨울 캠페인", "award": "샘플 광고제"})
    assert "Consumer Insight" in deep.prompt and "Implication" in deep.prompt


def test_sanitize_selection_requires_cited_award_source() -> None:
    raw = {
        "cases": [
            {"brand": "Brand A", "campaign": "겨울 캠페인", "award": "금상", "source_url": "https://a.example.com/1"},
            {"brand": "Brand A", "campaign": "겨울 캠페인", "award": "중복", "source_url": "https://a.example.com/1"},
            {"brand": "Brand B", "campaign": "지어낸 캠페인", "source_url": "https://fake.example.com"},
            {"brand": "", "campaign": "브랜드 없음", "source_url": "https://a.example.com/1"},
            {"brand": "Brand C", "campaign": "봄 캠페인", "source_url": "https://a.example.com/2"},
        ]
    }
    out = sanitize_selection(raw, {"https://a.example.com/1", "https://a.example.com/2"})
    assert [c["brand"] for c in out] == ["Brand A", "Brand C"]
    assert len(sanitize_selection(raw, {"https://a.example.com/1", "https://a.example.com/2"}, limit=1)) == 1


def test_case_film_detection_and_thumbnail() -> None:
    assert find_case_film_url("케이스 필름: https://youtu.be/AbCdEfGhIj1 참고", []) == FILM
    assert find_case_film_url("", ["https://news.example.com", "https://www.youtube.com/shorts/AbCdEfGhIj1"]) == FILM
    assert find_case_film_url("링크 없음", ["https://news.example.com"]) is None
    assert youtube_thumbnail_url(FILM) == "https://i.ytimg.com/vi/AbCdEfGhIj1/hqdefault.jpg"
    assert youtube_thumbnail_url(None) is None


def test_sanitize_case_maps_sources_and_blanks_unsourced_items() -> None:
    items = _items(2)
    items["storytelling"] = {"text": "도입 장면 반전 구성", "source": "film"}
    items["usp"] = {"text": "근거 없는 주장", "source": 9}
    items["performance"] = {"text": "", "source": 1}
    case = {"brand": "Brand A", "campaign": "겨울 캠페인", "award": "금상"}
    cites = ["https://a.example.com/1", "https://a.example.com/2"]
    out = sanitize_case({"headline": "반전 서사", "award": "샘플 광고제 2025", "items": items}, case, cites, FILM)
    assert out is not None
    assert out["items"]["background"] == {"text": "background 내용", "source_url": "https://a.example.com/2"}
    assert out["items"]["storytelling"]["source_url"] == FILM
    assert out["items"]["usp"] == {"text": NO_PUBLIC_DATA, "source_url": None}
    assert out["items"]["performance"]["text"] == NO_PUBLIC_DATA
    assert out["sources"] == ["https://a.example.com/2", FILM]
    # 수상 근거(Why) 출처가 없으면 사례를 버린다
    no_why = _items(1)
    no_why["why"] = {"text": "수상", "source": None}
    assert sanitize_case({"items": no_why}, case, cites, None) is None
    # 자막 출처는 케이스 필름이 있을 때만 인정
    film_only = _items("film")
    assert sanitize_case({"items": film_only}, case, cites, None) is None


# ── 장표 ────────────────────────────────────────────────────────────────


def test_award_slides_overview_and_two_pages_per_case() -> None:
    slides = build_award_case_slides(project=_project(), order=10, award_cases=[_case_dict(1), _case_dict(2)])
    assert [s.slide_type for s in slides] == ["AWARD_CASE_OVERVIEW"] + ["AWARD_CASE_DETAIL"] * 4
    assert [s.slide_order for s in slides] == [10, 11, 12, 13, 14]
    overview = slides[0]
    assert overview.table_json["rows"][0][:2] == ["Brand 1 '캠페인 1'", "샘플 광고제 2025 금상"]
    assert overview.bullets_json[0]["source_url"] == "https://news.example.com/1"
    first, second = slides[1], slides[2]
    assert [r[0] for r in first.table_json["rows"]] == [
        "Campaign Background", "Objective", "Consumer Insight", "Creative Idea", "Unique Selling Point",
    ]
    assert [r[0] for r in second.table_json["rows"]] == [
        "Storytelling", "Visual & Production", "Differentiation", "Why", "Performance", "Implication",
    ]
    assert first.headcopy == "사례 1 핵심" and second.headcopy.startswith("선정 이유:")
    meta = first.visual_assets_json[0]["metadata"]
    assert meta["is_award_case"] is True and meta["item_sources"]["usp"] == "https://news.example.com/1"
    assert "news.example.com" in first.footnote
    # 항목 수가 정해진 전용 레이아웃 — 나누지 않는다
    assert len(paginate_slide(second)) == 1
    assert build_award_case_slides(project=_project(), order=1, award_cases=[]) == []


# ── 수집 단계 ───────────────────────────────────────────────────────────


class _Ctx:
    def __init__(self) -> None:
        self.logs: list[str] = []
        self.status: dict[str, str] = {}

    async def update_subtask(self, key: str, **kw) -> None:
        if kw.get("status"):
            self.status[key] = kw["status"]
        if kw.get("log_message"):
            self.logs.append(kw["log_message"])


@pytest.mark.asyncio
async def test_award_step_selects_researches_structures_and_saves(
    test_session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _project()
    async with test_session_factory() as session:
        session.add(proj)
        await session.commit()

    async def fake_research(self, *, topic_title, query_prompt, recency_filter="year", force_refresh=False, return_images=False):
        assert recency_filter is None
        if "심층 분석" in topic_title:
            n = 1 if "Brand A" in topic_title else 2
            return {"content": f"{topic_title} 상세 {FILM if n == 1 else ''}", "citations": [f"https://deep.example.com/{n}"], "search_results": []}
        return {"content": "수상작 목록", "citations": ["https://list.example.com/a", "https://list.example.com/b"], "search_results": []}

    calls: list[str] = []

    async def fake_complete(self, *, system_prompt, user_prompt, max_tokens=4096, force_refresh=False, user_content=None):
        if "골라" in user_prompt:
            calls.append("select")
            return {
                "cases": [
                    {"brand": "Brand A", "campaign": "겨울 캠페인", "award": "금상", "source_url": "https://list.example.com/a"},
                    {"brand": "Brand B", "campaign": "봄 캠페인", "award": "은상", "source_url": "https://list.example.com/b"},
                ]
            }
        calls.append("structure")
        if "Brand A" in user_prompt:
            assert "케이스 필름 자막" in user_prompt
            items = _items(1)
            items["storytelling"] = {"text": "반전 결말", "source": "film"}
            return {"headline": "A 핵심", "award": "샘플 광고제 2025 금상", "items": items}
        items = _items(1)
        items["why"] = {"text": "수상", "source": 99}  # 출처 확인 불가 → 사례 제외
        return {"headline": "B", "items": items}

    async def fake_transcript(self, *, video_url, force_refresh=False, max_chars=800):
        assert max_chars == 3000
        return "오프닝 장면 대사"

    async def fake_download(self, *, project_id, image_url, prefix="img"):
        return {"local_path": f"/tmp/{prefix}.jpg", "width": 480, "height": 360}

    async def fake_extract(self, *, project_id, page_url, max_images=1):
        return [{"local_path": "/tmp/doc.jpg", "width": 800, "height": 600}]

    monkeypatch.setattr(AnthropicClient, "is_configured", lambda self: True)
    monkeypatch.setattr(AnthropicClient, "complete_json", fake_complete)
    monkeypatch.setattr(PerplexityClient, "research_topic", fake_research)
    monkeypatch.setattr(ScrapeCreatorsClient, "fetch_youtube_transcript", fake_transcript)
    monkeypatch.setattr(MediaDownloader, "download_image", fake_download)
    monkeypatch.setattr(WebDocumentImageExtractor, "extract_and_download", fake_extract)
    orch = CollectionOrchestrator(test_session_factory, job_manager=None)  # type: ignore[arg-type]
    ctx = _Ctx()
    await orch._run_award_case_study(ctx, proj, force_refresh=False)

    assert ctx.status["award_case_study"] == "COMPLETED"
    assert calls == ["select", "structure", "structure"]
    async with test_session_factory() as session:
        cases = (await session.execute(select(AwardCaseStudy))).scalars().all()
        raws = (await session.execute(select(RawSourceItem))).scalars().all()
    assert [c.brand for c in cases] == ["Brand A"]
    a = cases[0]
    assert a.case_film_url == FILM and a.items["storytelling"]["source_url"] == FILM
    assert [img["caption"] for img in a.images] == ["케이스 필름", "deep.example.com"]
    # 저장되는 원문은 채택된 사례의 심층 리서치만 (후보 리서치·제외 사례는 저장 안 함)
    assert len(raws) == 1 and raws[0].channel == AWARD_CASE_CHANNEL
    assert "https://list.example.com/a" in raws[0].metadata_json["citations"]
    assert any("수상 근거 출처 확인 불가" in log for log in ctx.logs)
    assert "1/2건 저장" in ctx.logs[-1]


@pytest.mark.asyncio
async def test_award_step_fails_without_claude_key(test_session_factory, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(AnthropicClient, "is_configured", lambda self: False)
    orch = CollectionOrchestrator(test_session_factory, job_manager=None)  # type: ignore[arg-type]
    ctx = _Ctx()
    await orch._run_award_case_study(ctx, _project(), force_refresh=False)
    assert ctx.status["award_case_study"] == "FAILED"


@pytest.mark.asyncio
async def test_award_cases_api(async_client, test_session_factory) -> None:
    c = _case_dict(1)
    async with test_session_factory() as session:
        session.add(_project())
        session.add(
            AwardCaseStudy(
                project_id=PID, rank_order=1, brand=c["brand"], campaign=c["campaign"], award=c["award"],
                headline=c["headline"], items=c["items"], case_film_url=FILM,
                images=[{"local_path": "/tmp/a.jpg", "caption": "케이스 필름", "source_url": FILM}], sources=c["sources"],
            )
        )
        await session.commit()
    res = await async_client.get(f"/api/v1/projects/{PID}/award-cases")
    body = res.json()
    assert res.status_code == 200
    assert body["cases"][0]["brand"] == "Brand 1"
    assert body["cases"][0]["items"]["why"]["source_url"] == "https://news.example.com/1"
    assert body["cases"][0]["images"][0]["caption"] == "케이스 필름"
