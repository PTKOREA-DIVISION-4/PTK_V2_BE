import asyncio
from datetime import date

import httpx
import pytest
from sqlalchemy import select

from app.core.usage_scope import UsageScope, current_usage_scope
from app.integrations.base_client import BaseApiClient
from app.models.api_usage import ApiUsageEvent
from app.models.project import Project
from app.services import api_cost_service as cost
from app.services.api_cost_service import FxRateProvider, extract_cost, summarize_project_costs


def test_anthropic_cost_uses_tokens_and_price_table() -> None:
    e = extract_cost(
        "anthropic",
        "/v1/messages",
        {
            "model": "claude-sonnet-5-5",
            "usage": {
                "input_tokens": 1_000_000,
                "output_tokens": 100_000,
                "cache_read_input_tokens": 1_000_000,
                "cache_creation": {"ephemeral_5m_input_tokens": 1_000_000, "ephemeral_1h_input_tokens": 0},
            },
        },
    )
    assert e.cost_basis == "PRICE_TABLE"
    assert e.cost_usd == pytest.approx(2.0 + 1.0 + 0.2 + 2.5)


def test_unknown_model_is_not_guessed() -> None:
    e = extract_cost("anthropic", "/v1/messages", {"model": "claude-unknown", "usage": {"input_tokens": 10}})
    assert e.cost_basis == "UNKNOWN" and e.cost_usd is None


def test_perplexity_and_apify_use_reported_charges() -> None:
    p = extract_cost("perplexity", "/chat/completions", {"model": "sonar-pro", "usage": {"total_tokens": 697, "cost": {"total_cost": 0.0054}}})
    assert (p.cost_basis, p.cost_usd) == ("REPORTED", 0.0054)
    assert extract_cost("perplexity", "/chat/completions", {"usage": {}}).cost_usd is None

    running = {"data": {"status": "RUNNING", "usageTotalUsd": 0.001}}
    done = {"data": {"status": "SUCCEEDED", "usageTotalUsd": 0.00755, "chargedEventCounts": {"search-page-scraped": 3}}}
    assert extract_cost("apify", "/actor-runs/abc", running) is None  # 진행 중 조회는 기록 안 함
    assert extract_cost("apify", "/acts/x~y/runs", done) is None  # 시작 요청도 기록 안 함
    a = extract_cost("apify", "/actor-runs/abc", done)
    assert (a.cost_basis, a.cost_usd, a.quantity) == ("REPORTED", 0.00755, 3)


def test_scrapecreators_credits_and_free_datalab() -> None:
    s = extract_cost("scrapecreators", "/v1/instagram/profile", {"credits_charged": 2, "credits_remaining": 10})
    assert s.cost_basis == "PRICE_TABLE" and s.cost_usd == pytest.approx(2 * 0.00188)
    assert extract_cost("naver_datalab", "/v1/datalab/search", {}).cost_usd == 0.0


class _Client(BaseApiClient):
    provider_name = "perplexity"


def test_real_call_is_recorded_in_krw_and_cache_hit_is_not(test_session_factory, monkeypatch, tmp_path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={"model": "sonar-pro", "usage": {"cost": {"total_cost": 0.01}}})

    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "app.integrations.base_client.httpx.AsyncClient",
        lambda **kw: real_async_client(transport=httpx.MockTransport(handler), **kw),
    )

    async def fake_fx():
        return (1400.0, "2026-11-27")

    monkeypatch.setattr(FxRateProvider, "usd_krw", staticmethod(fake_fx))

    async def run():
        async with test_session_factory() as s:
            s.add(Project(id="p-1", name="알파브랜드 팩트북", brand_name="알파브랜드", product_name="캐리어",
                          industry_category="패션/어패럴", analysis_track="PRODUCT",
                          period_start=date(2026, 1, 1), period_end=date(2026, 6, 30)))
            await s.commit()
        client = _Client(base_url="https://example.invalid")
        token = current_usage_scope.set(UsageScope(project_id="p-1", job_id="j-1", job_type="COLLECTION",
                                                   session_factory=test_session_factory))
        try:
            await client.request_json("POST", "/chat/completions", json_body={"q": 1})
            await client.request_json("POST", "/chat/completions", json_body={"q": 1})  # 캐시 재사용
        finally:
            current_usage_scope.reset(token)
        await client.request_json("POST", "/chat/completions", json_body={"q": 2})  # 팩트북 문맥 밖: 기록 안 함
        async with test_session_factory() as s:
            rows = list((await s.execute(select(ApiUsageEvent))).scalars())
            summary = await summarize_project_costs(s, "p-1")
        return rows, summary

    rows, summary = asyncio.run(run())
    assert calls["n"] == 2
    assert len(rows) == 1
    r = rows[0]
    assert (r.cost_usd, r.usd_krw_rate, r.fx_date, r.cost_krw) == (0.01, 1400.0, "2026-11-27", pytest.approx(14.0))
    assert summary["total"]["cost_krw"] == pytest.approx(14.0)
    assert summary["by_stage"][0]["stage"] == "데이터 수집"


def test_missing_fx_rate_keeps_krw_unknown(test_session_factory, monkeypatch) -> None:
    async def no_fx():
        return None

    monkeypatch.setattr(FxRateProvider, "usd_krw", staticmethod(no_fx))

    async def run():
        async with test_session_factory() as s:
            s.add(Project(id="p-2", name="베타", brand_name="베타브랜드", product_name="캐리어",
                          industry_category="패션/어패럴", analysis_track="PRODUCT",
                          period_start=date(2026, 1, 1), period_end=date(2026, 6, 30)))
            await s.commit()
        token = current_usage_scope.set(UsageScope(project_id="p-2", session_factory=test_session_factory))
        try:
            await cost.record_api_usage("perplexity", "/chat/completions", {"usage": {"cost": {"total_cost": 0.02}}})
        finally:
            current_usage_scope.reset(token)
        async with test_session_factory() as s:
            return await summarize_project_costs(s, "p-2")

    summary = asyncio.run(run())
    assert summary["total"]["unknown_calls"] == 1  # 환율이 없으면 원화를 지어내지 않는다
    assert summary["total"]["cost_krw"] == 0.0
