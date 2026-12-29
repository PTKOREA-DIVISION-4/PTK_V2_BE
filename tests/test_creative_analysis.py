"""SNS 콘텐츠 크리에이티브 5기준 분석·시즌·밈 우수 사례 (#146).

실제 고객사·실측 수치 없이 가명 브랜드와 임의 수치만 쓴다.
"""

from __future__ import annotations

import base64
from datetime import date, datetime

import pytest
from sqlalchemy import select

from app.integrations.anthropic_client import AnthropicClient
from app.integrations.perplexity_client import PerplexityClient
from app.models.collection import CreativeInsight, MediaAsset, RawSourceItem, SnsCreativeAnalysis, SnsTopPost
from app.models.project import Project
from app.schemas.common import SummarySplitMode
from app.services.collection_orchestrator import CollectionOrchestrator
from app.services.creative_analysis_service import (
    CREATIVE_CRITERIA_KEYS,
    KEYWORD_GROUP_LABEL,
    SEASON_MEME_CHANNEL,
    aggregate_scores,
    build_batch_content,
    build_season_meme_queries,
    encode_thumbnail,
    parse_batch_result,
    sanitize_insight,
    select_posts_for_analysis,
)
from app.services.deck_sections import build_creative_analysis_slide, build_season_meme_slide

PID = "proj-creative-01"
BRAND = "Samplecos"


def _project() -> Project:
    proj = Project(
        id=PID,
        name="샘플 크리에이티브 팩트북",
        brand_name=BRAND,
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


def _post(idx: int, owner: str, brand: str, kind: str = "TOP", *, rank: int = 1, vpd: float = 100.0) -> SnsTopPost:
    return SnsTopPost(
        id=f"post-{idx}",
        project_id=PID,
        owner_type=owner,
        brand_label=brand,
        platform="TIKTOK",
        post_url=f"https://example.com/p/{idx}",
        caption=f"샘플 게시물 {idx} #세럼",
        published_at=datetime(2026, 12, 1),
        views=1000 * idx,
        likes=10 * idx,
        comments=idx,
        shares=0,
        engagement_score=0.0,
        rank_order=rank,
        is_creator_collab=False,
        views_per_day=vpd,
        rank_kind=kind,
    )


def _scores(base: int) -> dict:
    return {k: {"score": base, "reason": f"{k} 근거"} for k in CREATIVE_CRITERIA_KEYS}


# ── 응답 파싱·대상 선정 ─────────────────────────────────────────────────


def test_parse_batch_result_clamps_and_drops_incomplete() -> None:
    raw = {
        "posts": [
            {"index": 1, "scores": {**_scores(3), "visual": {"score": 9, "reason": "고화질 제품 클로즈업"}}, "summary": "제품 클로즈업"},
            {"index": 2, "scores": {"visual": {"score": 4, "reason": "x"}}, "summary": "기준 빠짐"},
            {"index": 7, "scores": _scores(2), "summary": "범위 밖 번호"},
            "잘못된 항목",
        ]
    }
    parsed = parse_batch_result(raw, batch_size=3)
    assert list(parsed) == [1]
    assert parsed[1]["scores"]["visual"] == {"score": 5, "reason": "고화질 제품 클로즈업"}
    assert parsed[1]["summary"] == "제품 클로즈업"


def test_select_posts_prefers_keyword_and_breakout_and_dedupes() -> None:
    top = _post(1, "OWN", BRAND, rank=1)
    dup_breakout = _post(1, "OWN", BRAND, "BREAKOUT", rank=1)
    kw = _post(2, "INDUSTRY", "세럼", "KEYWORD", rank=1)
    top2 = _post(3, "COMPETITOR", "Rivalco", rank=2)
    picked = select_posts_for_analysis([top, top2, dup_breakout, kw])
    assert [p.post_url.rsplit("/", 1)[1] for p in picked] == ["2", "1", "3"]
    assert len(select_posts_for_analysis([top, top2, kw], limit=2)) == 2


def test_encode_thumbnail_and_batch_content(tmp_path) -> None:
    from PIL import Image

    img_path = tmp_path / "thumb.png"
    Image.new("RGB", (1600, 900), (200, 80, 40)).save(img_path)
    block = encode_thumbnail(str(img_path))
    assert block is not None and block["source"]["media_type"] == "image/jpeg"
    from io import BytesIO

    with Image.open(BytesIO(base64.b64decode(block["source"]["data"]))) as small:
        assert max(small.size) == 768
    assert encode_thumbnail(str(tmp_path / "missing.png")) is None
    assert encode_thumbnail(None) is None

    content = build_batch_content([(_post(1, "OWN", BRAND), BRAND, block), (_post(2, "COMPETITOR", "Rivalco"), "Rivalco", None)])
    types = [b["type"] for b in content]
    assert types == ["text", "text", "image", "text"]
    assert "[게시물 1]" in content[1]["text"] and "Samplecos" in content[1]["text"]
    assert "썸네일 없음" in content[3]["text"]


def test_season_meme_queries_cover_four_angles() -> None:
    qs = build_season_meme_queries(_project())
    assert len(qs) == 4
    assert "10월~12월" in qs[0].prompt
    assert all("출처" in q.prompt for q in qs)


# ── 집계·종합 정리 ───────────────────────────────────────────────────────


def test_aggregate_scores_groups_and_best() -> None:
    posts = [
        _post(1, "OWN", BRAND),
        _post(2, "OWN", f"{BRAND} 협업"),
        _post(3, "COMPETITOR", "Rivalco"),
        _post(4, "INDUSTRY", "세럼", "KEYWORD", vpd=900.0),
        _post(5, "COMPETITOR", "Rivalco"),  # 평가 없음
    ]
    analyses = {
        posts[0].post_url: {"scores": _scores(2)},
        posts[1].post_url: {"scores": _scores(3)},
        posts[2].post_url: {"scores": _scores(4)},
        posts[3].post_url: {"scores": _scores(4)},
    }
    agg = aggregate_scores(posts, analyses, brand_name=BRAND, thumbnail_by_url={posts[3].post_url: "/tmp/t.png"})
    assert agg["groups"] == [BRAND, "Rivalco", KEYWORD_GROUP_LABEL]
    assert agg["group_counts"] == {BRAND: 2, "Rivalco": 1, KEYWORD_GROUP_LABEL: 1}
    visual = agg["rows"][0]
    assert visual["axis"] == "비주얼·연출"
    own_cell = next(c for c in visual["scores"] if c["brand"] == BRAND)
    assert own_cell["avg"] == 2.5 and own_cell["score"] in (2, 3)
    # 동점(4점)이면 하루 평균 조회가 큰 키워드 발굴 게시물이 최고 사례
    assert agg["best"][0]["group"] == KEYWORD_GROUP_LABEL
    kw_cell = next(c for c in visual["scores"] if c["brand"] == KEYWORD_GROUP_LABEL)
    assert kw_cell["evidence"][0]["thumbnail_path"] == "/tmp/t.png"
    assert agg["analyzed"] == 4


def test_sanitize_insight_drops_cases_without_cited_source() -> None:
    raw = {
        "headcopy": "자사 밈 활용 공백",
        "patterns": ["패턴 1", "", "패턴 2", "패턴 3", "패턴 4"],
        "cases": [
            {"brand": "Brand A", "campaign": "겨울 캠페인", "season_context": "연말", "meme_usage": "챌린지", "performance": "", "implication": "적용", "source_url": "https://news.example.com/a"},
            {"brand": "Brand B", "campaign": "지어낸 사례", "source_url": "https://unknown.example.com/b"},
            {"brand": "", "campaign": "브랜드 없음", "source_url": "https://news.example.com/a"},
        ],
    }
    out = sanitize_insight(raw, {"https://news.example.com/a"})
    assert out["patterns"] == ["패턴 1", "패턴 2", "패턴 3"]
    assert sanitize_insight({"patterns": ["시즌 2.8점·밈 2.2점"]}, set())["patterns"] == ["시즌 2.8점, 밈 2.2점"]
    assert [c["brand"] for c in out["cases"]] == ["Brand A"]
    assert out["cases"][0]["performance"] == "공개 수치 없음"


# ── 장표 ────────────────────────────────────────────────────────────────


def test_creative_slide_heatmap_table_and_fallback_headcopy() -> None:
    posts = [_post(1, "OWN", BRAND), _post(2, "COMPETITOR", "Rivalco"), _post(3, "INDUSTRY", "세럼", "KEYWORD")]
    creative = {
        "analyses": {
            posts[0].post_url: {"scores": _scores(2)},
            posts[1].post_url: {"scores": _scores(4)},
            posts[2].post_url: {"scores": _scores(3)},
        },
        "insight": {},
    }
    slide = build_creative_analysis_slide(project=_project(), order=1, posts=posts, creative=creative, asset_by_id={})
    assert slide is not None and slide.slide_type == "SNS_CREATIVE_ANALYSIS"
    heat = next(a for a in slide.visual_assets_json if a["asset_type"] == "MARKETING_HEATMAP")
    assert heat["metadata"]["brands"] == [BRAND, "Rivalco", KEYWORD_GROUP_LABEL]
    assert len(slide.table_json["rows"]) == 5
    assert slide.table_json["rows"][0][1].endswith("4점")
    assert "Rivalco" in slide.headcopy and "2.0점" in slide.headcopy
    assert "평가 3건" in slide.footnote


def test_creative_slide_uses_insight_and_skips_when_too_few() -> None:
    posts = [_post(1, "OWN", BRAND), _post(2, "COMPETITOR", "Rivalco"), _post(3, "COMPETITOR", "Rivalco")]
    analyses = {p.post_url: {"scores": _scores(3)} for p in posts}
    slide = build_creative_analysis_slide(
        project=_project(), order=1, posts=posts,
        creative={"analyses": analyses, "insight": {"headcopy": "종합 헤드카피", "patterns": ["패턴 가", "패턴 나"]}},
        asset_by_id={},
    )
    assert slide.headcopy == "종합 헤드카피"
    assert [b["claim"] for b in slide.bullets_json] == ["패턴 가", "패턴 나"]
    few = {posts[0].post_url: {"scores": _scores(3)}}
    assert build_creative_analysis_slide(project=_project(), order=1, posts=posts, creative={"analyses": few}, asset_by_id={}) is None
    assert build_creative_analysis_slide(project=_project(), order=1, posts=posts, creative=None, asset_by_id={}) is None


def test_season_meme_slide_table_and_sources() -> None:
    cases = [
        {"brand": "Brand A", "campaign": "겨울 캠페인", "season_context": "연말", "meme_usage": "챌린지", "performance": "조회 100만", "implication": "연말 챌린지 적용", "source_url": "https://news.example.com/a"},
        {"brand": "Brand B", "campaign": "밈 패러디", "season_context": "명절", "meme_usage": "밈 변형", "performance": "공개 수치 없음", "implication": "밈 변형 적용", "source_url": "https://www.mag.example.org/b"},
    ]
    slide = build_season_meme_slide(project=_project(), order=1, creative={"insight": {"cases": cases}})
    assert slide is not None and slide.slide_type == "SEASON_MEME_CASES"
    assert slide.table_json["rows"][0][0] == "Brand A '겨울 캠페인'"
    assert [b["source_url"] for b in slide.bullets_json] == ["https://news.example.com/a", "https://www.mag.example.org/b"]
    assert "news.example.com, mag.example.org" in slide.footnote
    assert build_season_meme_slide(project=_project(), order=1, creative={"insight": {"cases": cases[:1]}}) is None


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
async def test_creative_step_scores_posts_researches_and_reuses(
    test_session_factory, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from PIL import Image

    img = tmp_path / "t.png"
    Image.new("RGB", (400, 300), (10, 20, 30)).save(img)
    proj = _project()
    posts = [_post(1, "OWN", BRAND), _post(2, "COMPETITOR", "Rivalco"), _post(3, "INDUSTRY", "세럼", "KEYWORD")]
    posts[0].media_asset_id = "asset-1"
    async with test_session_factory() as session:
        session.add(proj)
        session.add(MediaAsset(id="asset-1", project_id=PID, asset_type="SNS_THUMBNAIL", local_path=str(img)))
        session.add_all(posts)
        await session.commit()

    calls: list[dict] = []

    async def fake_complete(self, *, system_prompt, user_prompt, max_tokens=4096, force_refresh=False, user_content=None):
        calls.append({"user_content": user_content, "user_prompt": user_prompt})
        if user_content:
            n = sum(1 for b in user_content if b["type"] == "text" and b["text"].startswith("[게시물"))
            return {"posts": [{"index": i, "scores": _scores(3), "summary": f"요약 {i}"} for i in range(1, n + 1)]}
        return {
            "headcopy": "자사 밈 활용 공백",
            "patterns": ["패턴 1", "패턴 2", "패턴 3"],
            "cases": [
                {"brand": "Brand A", "campaign": "겨울 캠페인", "source_url": "https://news.example.com/a"},
                {"brand": "Brand B", "campaign": "가짜", "source_url": "https://fake.example.com/x"},
            ],
        }

    async def fake_research(self, *, topic_title, query_prompt, recency_filter="year", force_refresh=False, return_images=False):
        return {"topic_title": topic_title, "content": f"{topic_title} 사례 정리", "citations": ["https://news.example.com/a"], "search_results": []}

    monkeypatch.setattr(AnthropicClient, "is_configured", lambda self: True)
    monkeypatch.setattr(AnthropicClient, "complete_json", fake_complete)
    monkeypatch.setattr(PerplexityClient, "research_topic", fake_research)
    orch = CollectionOrchestrator(test_session_factory, job_manager=None)  # type: ignore[arg-type]

    ctx = _Ctx()
    await orch._run_creative_analysis(ctx, proj, force_refresh=False)
    assert ctx.status["creative_analysis"] == "COMPLETED"
    # 평가 1회(3건) + 종합 1회
    assert len(calls) == 2
    image_blocks = [b for b in calls[0]["user_content"] if b["type"] == "image"]
    assert len(image_blocks) == 1  # 썸네일이 있는 게시물만 이미지를 보낸다

    async with test_session_factory() as session:
        rows = (await session.execute(select(SnsCreativeAnalysis))).scalars().all()
        raws = (await session.execute(select(RawSourceItem))).scalars().all()
        insight = (await session.execute(select(CreativeInsight))).scalar_one()
    assert len(rows) == 3
    assert sum(1 for r in rows if r.used_image) == 1
    assert len(raws) == 4 and {r.channel for r in raws} == {SEASON_MEME_CHANNEL}
    assert {r.section_code for r in raws} == {"5_TREND_BENCHMARK"}
    assert [c["brand"] for c in insight.payload["cases"]] == ["Brand A"]
    assert "게시물 3/3건" in ctx.logs[-1]

    # 두 번째 수집: 이미 평가한 게시물은 다시 평가하지 않는다 (종합만 1회)
    calls.clear()
    ctx2 = _Ctx()
    await orch._run_creative_analysis(ctx2, proj, force_refresh=True)
    assert len(calls) == 1 and calls[0]["user_content"] is None
    async with test_session_factory() as session:
        assert len((await session.execute(select(SnsCreativeAnalysis))).scalars().all()) == 3
        assert len((await session.execute(select(CreativeInsight))).scalars().all()) == 1
        assert len((await session.execute(select(RawSourceItem))).scalars().all()) == 4


@pytest.mark.asyncio
async def test_creative_step_fails_without_claude_key(test_session_factory, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(AnthropicClient, "is_configured", lambda self: False)
    orch = CollectionOrchestrator(test_session_factory, job_manager=None)  # type: ignore[arg-type]
    ctx = _Ctx()
    await orch._run_creative_analysis(ctx, _project(), force_refresh=False)
    assert ctx.status["creative_analysis"] == "FAILED"


@pytest.mark.asyncio
async def test_sns_api_returns_creative_scores_and_summary(async_client, test_session_factory) -> None:
    async with test_session_factory() as session:
        session.add(_project())
        session.add(_post(1, "OWN", BRAND))
        session.add(
            SnsCreativeAnalysis(
                project_id=PID, post_url="https://example.com/p/1", platform="TIKTOK", scores=_scores(4),
                summary="제품 클로즈업", used_image=True, model="m", analyzed_at=datetime(2026, 12, 2),
            )
        )
        session.add(
            CreativeInsight(
                project_id=PID,
                payload={"headcopy": "h", "patterns": ["p"], "cases": [{"brand": "Brand A", "campaign": "c", "source_url": "https://news.example.com/a"}]},
            )
        )
        await session.commit()
    body = (await async_client.get(f"/api/v1/projects/{PID}/sns-top5")).json()
    post = body["own_top_posts"][0]
    assert post["creative"]["scores"]["visual"]["score"] == 4
    assert post["creative"]["used_image"] is True
    assert body["creative_summary"]["cases"][0]["brand"] == "Brand A"
