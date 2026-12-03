"""재수집 시 채택·제외 유지, 단계 역행 방지, AI 배치 실패 노출 (#99)."""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from app.integrations.anthropic_client import AnthropicClient
from app.models.collection import RawSourceItem
from app.models.project import Project
from app.services.collection_orchestrator import replace_source_items
from app.services.deck_blueprint import build_deterministic_deck
from app.services.deck_synthesizer import DeckSynthesizer
from app.services.llm_structuring_service import LlmStructuringService

PROJECT_PAYLOAD = {
    "name": "알파브랜드 팩트북",
    "brand_name": "알파브랜드",
    "product_name": "주력 라인",
    "industry_category": "뷰티/화장품",
    "period_start": "2026-06-01",
    "period_end": "2026-11-25",
    "competitors": [{"brand_name": "베타브랜드", "product_name": "경쟁 라인"}],
    "sns_accounts": [],
    "keyword_groups": [],
}


def _src(project_id: str, url: str, status: str = "PENDING") -> RawSourceItem:
    return RawSourceItem(
        project_id=project_id,
        section_code="2_MARKET",
        provider="PERPLEXITY",
        channel="web",
        title=f"자료 {url}",
        content="시장 규모는 전년 대비 12% 성장했다.",
        source_url=url,
        review_status=status,
    )


@pytest.mark.asyncio
async def test_recollect_keeps_planner_decisions_by_url(test_session_factory) -> None:
    async with test_session_factory() as s:
        p = Project(
            name="알파", brand_name="알파브랜드", product_name="라인", industry_category="식품",
            period_start=date(2026, 1, 1), period_end=date(2026, 6, 30),
        )
        s.add(p)
        await s.flush()
        s.add_all([
            _src(p.id, "https://a.example/1", "APPROVED"),
            _src(p.id, "https://a.example/2", "REJECTED"),
            _src(p.id, "https://a.example/3", "PENDING"),
        ])
        await s.commit()
        pid = p.id

    async with test_session_factory() as s:
        await replace_source_items(
            s,
            RawSourceItem.project_id == pid,
            RawSourceItem.provider == "PERPLEXITY",
            new_items=[
                _src(pid, "https://a.example/1"),
                _src(pid, "https://a.example/2"),
                _src(pid, "https://a.example/3"),
                _src(pid, "https://a.example/new"),
            ],
        )
        await s.commit()

    async with test_session_factory() as s:
        rows = dict((await s.execute(select(RawSourceItem.source_url, RawSourceItem.review_status))).all())
    assert rows == {
        "https://a.example/1": "APPROVED",
        "https://a.example/2": "REJECTED",
        "https://a.example/3": "PENDING",
        "https://a.example/new": "PENDING",
    }


@pytest.mark.asyncio
async def test_recollect_does_not_move_review_stage_back(async_client, test_session_factory) -> None:
    res = await async_client.post("/api/v1/projects", json=PROJECT_PAYLOAD)
    pid = res.json()["id"]
    async with test_session_factory() as s:
        p = await s.get(Project, pid)
        p.current_stage = "REVIEW"
        await s.commit()

    retry = await async_client.post(
        f"/api/v1/projects/{pid}/collections/retry",
        json={"subtask_keys": ["kosis_stats"], "force_refresh": True},
    )
    assert retry.status_code == 202
    await async_client._transport.app.state.job_manager.wait_for_job(retry.json()["id"], timeout=15.0)

    summary = await async_client.get(f"/api/v1/projects/{pid}/summary")
    assert summary.json()["project"]["current_stage"] == "REVIEW"


@pytest.mark.asyncio
async def test_failed_ai_batch_is_reported_not_hidden(
    async_client, test_session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    res = await async_client.post("/api/v1/projects", json=PROJECT_PAYLOAD)
    pid = res.json()["id"]
    async with test_session_factory() as s:
        s.add(_src(pid, "https://a.example/market", "APPROVED"))
        await s.commit()

    monkeypatch.setattr(AnthropicClient, "is_configured", lambda self: True)

    async def keep_all(self, project, sources):
        return sources, {}

    monkeypatch.setattr(LlmStructuringService, "_select_relevant_sources", keep_all)

    async def fake_synthesize(self, *, on_blueprint_ready, on_batch_start, on_batch_complete, **kw):
        deck = build_deterministic_deck(**{k: kw[k] for k in (
            "project", "sources", "facts", "datalab_series", "sns_posts", "media_assets", "split_mode")})
        await on_blueprint_ready(deck)
        await on_batch_start("batch_market", "시장")
        await on_batch_complete("batch_market", "시장", deck, RuntimeError("anthropic 호출이 3회 재시도 후 실패했습니다"))
        await on_batch_complete("batch_overview_own", "자사", deck, None)
        return deck

    monkeypatch.setattr(DeckSynthesizer, "synthesize_deck", fake_synthesize)

    gen = await async_client.post(
        f"/api/v1/projects/{pid}/slides/generate-async",
        json={"summary_split_mode": "SPLIT_2", "use_approved_only": True},
    )
    job_id = gen.json()["id"]
    await async_client._transport.app.state.job_manager.wait_for_job(job_id, timeout=15.0)

    job = (await async_client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "PARTIAL_SUCCESS"
    subs = {s["subtask_key"]: s for s in job["subtasks"]}
    assert subs["batch_market"]["status"] == "FAILED"
    assert "기본 내용 유지" in subs["batch_market"]["error_message"]
    assert subs["batch_overview_own"]["status"] == "COMPLETED"
    slides = (await async_client.get(f"/api/v1/projects/{pid}/slides")).json()
    assert slides  # 실패해도 골격 장표는 남는다


@pytest.mark.asyncio
async def test_llm_cache_keys_include_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """모델을 바꾸면 예전 모델의 캐시 답을 다시 쓰지 않아야 한다."""
    from app.integrations.perplexity_client import PerplexityClient

    seen: list[dict] = []

    async def capture(self, method, path, **kwargs):
        seen.append(kwargs["cache_key_params"])
        if self.provider_name == "anthropic":
            return {"content": [{"type": "text", "text": "{}"}], "usage": {}}
        return {"choices": [{"message": {"content": "ok"}}]}

    monkeypatch.setattr(AnthropicClient, "request_json", capture)
    monkeypatch.setattr(PerplexityClient, "request_json", capture)

    claude = AnthropicClient()
    claude.api_key, claude.model = "k", "claude-model-a"
    await claude.complete_json(system_prompt="s", user_prompt="u")
    pplx = PerplexityClient()
    pplx.api_key, pplx.model = "k", "sonar-model-a"
    await pplx.research_topic(topic_title="t", query_prompt="q")

    assert seen[0]["model"] == "claude-model-a"
    assert seen[1]["model"] == "sonar-model-a"
