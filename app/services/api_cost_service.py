"""팩트북(프로젝트)별 외부 API 비용 기록·집계.

- 실제 네트워크 호출 1건마다 비용을 계산해 `api_usage_events` 에 남긴다 (캐시 재사용은 비용 0 이라 기록하지 않음).
- 금액은 API 가 청구액을 직접 알려주면 그 값을 쓰고(Perplexity·Apify), 사용량만 알려주면 공시 단가로 환산한다
  (Anthropic 토큰, ScrapeCreators 크레딧). 어느 쪽도 안 되면 금액을 지어내지 않고 UNKNOWN 으로 둔다.
- 원화는 호출 시점의 USD/KRW 기준환율(ECB 고시, frankfurter)로 환산해 함께 저장한다.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.usage_scope import current_usage_scope
from app.models.api_usage import ApiUsageEvent

logger = logging.getLogger(__name__)

PROVIDER_LABELS: dict[str, str] = {
    "anthropic": "Claude (장표 생성·윤문)",
    "perplexity": "Perplexity (심층 리서치)",
    "apify": "Apify (언론·커뮤니티 검색)",
    "scrapecreators": "ScrapeCreators (SNS)",
    "naver_datalab": "네이버 데이터랩",
    "kosis": "통계청 KOSIS",
}

# Anthropic 공시 단가 (USD / 100만 토큰, 2026-10 기준). 캐시 쓰기는 입력 단가의 1.25배(5분)·2배(1시간).
# 표에 없는 모델은 금액을 추정하지 않는다.
ANTHROPIC_PRICES_PER_MTOK: dict[str, dict[str, float]] = {
    "claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_read": 0.20},
    "claude-sonnet-5-5": {"input": 2.0, "output": 10.0, "cache_read": 0.20},
    "claude-sonnet-5": {"input": 2.0, "output": 10.0, "cache_read": 0.20},
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_read": 0.01},
}
APIFY_TERMINAL_STATUSES = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT", "TIMED_OUT"}


@dataclass(frozen=True)
class CostEntry:
    operation: str
    cost_basis: str  # REPORTED | PRICE_TABLE | FREE | UNKNOWN
    cost_usd: float | None
    quantity: float | None = None
    unit: str | None = None
    pricing_note: str | None = None


def _num(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _anthropic_cost(data: dict[str, Any]) -> CostEntry:
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    model = str(data.get("model") or "")
    inp = _num(usage.get("input_tokens"))
    out = _num(usage.get("output_tokens"))
    cache_read = _num(usage.get("cache_read_input_tokens"))
    creation = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
    write_5m = _num(creation.get("ephemeral_5m_input_tokens"))
    write_1h = _num(creation.get("ephemeral_1h_input_tokens"))
    if not creation:
        write_5m = _num(usage.get("cache_creation_input_tokens"))
    tokens = inp + out + cache_read + write_5m + write_1h
    price = ANTHROPIC_PRICES_PER_MTOK.get(model)
    if not price:
        return CostEntry("messages", "UNKNOWN", None, tokens, "tokens", f"{model or '모델 미상'} 단가 미등록")
    cost = (
        inp * price["input"]
        + out * price["output"]
        + cache_read * price["cache_read"]
        + write_5m * price["input"] * 1.25
        + write_1h * price["input"] * 2.0
    ) / 1_000_000
    note = f"{model} 입력 ${price['input']:g}·출력 ${price['output']:g} /100만 토큰"
    return CostEntry("messages", "PRICE_TABLE", cost, tokens, "tokens", note)


def _perplexity_cost(data: dict[str, Any]) -> CostEntry:
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    tokens = _num(usage.get("total_tokens")) or None
    cost = usage.get("cost") if isinstance(usage.get("cost"), dict) else {}
    model = str(data.get("model") or "")
    if cost.get("total_cost") is not None:
        return CostEntry("chat/completions", "REPORTED", _num(cost["total_cost"]), tokens, "tokens", f"{model} 청구액(API 응답)")
    return CostEntry("chat/completions", "UNKNOWN", None, tokens, "tokens", f"{model} 응답에 청구액 없음")


def _apify_cost(path: str, data: dict[str, Any]) -> CostEntry | None:
    # 실행 상태 조회 응답 중 '끝난 실행' 1건에만 최종 청구액(usageTotalUsd)이 확정된다
    if not path.startswith("/actor-runs/"):
        return None
    run = data.get("data") if isinstance(data.get("data"), dict) else data
    if str(run.get("status") or "") not in APIFY_TERMINAL_STATUSES:
        return None
    events = run.get("chargedEventCounts") if isinstance(run.get("chargedEventCounts"), dict) else {}
    pages = _num(events.get("search-page-scraped")) or None
    if run.get("usageTotalUsd") is None:
        return CostEntry("actor-run", "UNKNOWN", None, pages, "pages", "실행 결과에 청구액 없음")
    return CostEntry("actor-run", "REPORTED", _num(run["usageTotalUsd"]), pages, "pages", "Apify 실행 청구액(usageTotalUsd)")


def _scrapecreators_cost(path: str, data: dict[str, Any]) -> CostEntry:
    per_credit = get_settings().SCRAPECREATORS_USD_PER_CREDIT
    raw = data.get("credits_charged", data.get("creditsCharged"))
    if raw is None:
        return CostEntry(path[:120], "UNKNOWN", None, None, "credits", "응답에 사용 크레딧 없음")
    credits = _num(raw)
    note = f"크레딧 {credits:g}개 × ${per_credit:g} (구매 플랜 단가)"
    return CostEntry(path[:120], "PRICE_TABLE", credits * per_credit, credits, "credits", note)


def extract_cost(provider: str, path: str, data: dict[str, Any]) -> CostEntry | None:
    """실제 호출 응답에서 비용을 계산한다. None 은 '비용이 생기지 않는 보조 호출'(기록 안 함)."""
    if provider == "anthropic":
        return _anthropic_cost(data)
    if provider == "perplexity":
        return _perplexity_cost(data)
    if provider == "apify":
        return _apify_cost(path, data)
    if provider == "scrapecreators":
        return _scrapecreators_cost(path, data)
    if provider in {"naver_datalab", "kosis"}:
        return CostEntry(path[:120], "FREE", 0.0, 1, "calls", "무료 API")
    return None


class FxRateProvider:
    """USD/KRW 기준환율을 하루 단위로 캐시한다. 조회 실패 시 마지막 값을 쓰고, 한 번도 못 받았으면 None."""

    _cached: tuple[float, str] | None = None
    _fetched_at: float = 0.0
    _lock = asyncio.Lock()
    TTL_SECONDS = 6 * 3600

    @classmethod
    async def usd_krw(cls) -> tuple[float, str] | None:
        if cls._cached and time.time() - cls._fetched_at < cls.TTL_SECONDS:
            return cls._cached
        async with cls._lock:
            if cls._cached and time.time() - cls._fetched_at < cls.TTL_SECONDS:
                return cls._cached
            try:
                async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
                    res = await client.get(get_settings().FX_RATE_URL)
                    res.raise_for_status()
                    body = res.json()
                rate = float(body["rates"]["KRW"])
                cls._cached = (rate, str(body.get("date") or ""))
                cls._fetched_at = time.time()
            except Exception as exc:  # 환율 조회 실패가 수집을 막지 않게 한다
                logger.warning("USD/KRW rate fetch failed: %s", exc)
            return cls._cached


async def record_api_usage(provider: str, path: str, data: dict[str, Any]) -> None:
    """현재 실행 문맥의 팩트북에 비용 1건을 기록한다. 실패해도 원래 API 호출 결과에는 영향을 주지 않는다."""
    settings = get_settings()
    scope = current_usage_scope.get()
    if not settings.API_COST_TRACKING_ENABLED or scope is None:
        return
    try:
        entry = extract_cost(provider, path, data)
        if entry is None:
            return
        fx = await FxRateProvider.usd_krw() if entry.cost_usd else None
        krw = 0.0 if entry.cost_usd == 0 else (entry.cost_usd * fx[0] if fx and entry.cost_usd is not None else None)
        from app.core.database import AsyncSessionLocal

        async with (scope.session_factory or AsyncSessionLocal)() as session:
            session.add(
                ApiUsageEvent(
                    project_id=scope.project_id,
                    job_id=scope.job_id,
                    job_type=scope.job_type,
                    provider=provider,
                    operation=entry.operation,
                    quantity=entry.quantity,
                    unit=entry.unit,
                    cost_basis=entry.cost_basis,
                    cost_usd=entry.cost_usd,
                    pricing_note=(entry.pricing_note or "")[:255] or None,
                    usd_krw_rate=fx[0] if fx else None,
                    fx_date=fx[1] if fx else None,
                    cost_krw=krw,
                )
            )
            await session.commit()
    except Exception as exc:
        logger.warning("API cost record failed (%s %s): %s", provider, path, exc)


def _stage_label(job_type: str | None) -> str:
    return {
        "COLLECTION": "데이터 수집",
        "SLIDE_GENERATION": "장표 생성",
        "EXPORT": "PPTX 내보내기",
    }.get(job_type or "", "편집·기타")


async def summarize_project_costs(session: AsyncSession, project_id: str) -> dict[str, Any]:
    rows = list(
        (
            await session.execute(
                select(ApiUsageEvent)
                .where(ApiUsageEvent.project_id == project_id)
                .order_by(ApiUsageEvent.created_at)
            )
        )
        .scalars()
        .all()
    )

    def bucket() -> dict[str, Any]:
        return {"calls": 0, "cost_usd": 0.0, "cost_krw": 0.0, "unknown_calls": 0}

    def add(b: dict[str, Any], r: ApiUsageEvent) -> None:
        b["calls"] += 1
        if r.cost_usd is None or r.cost_krw is None:
            b["unknown_calls"] += 1
        if r.cost_usd is not None:
            b["cost_usd"] += r.cost_usd
        if r.cost_krw is not None:
            b["cost_krw"] += r.cost_krw

    total = bucket()
    by_provider: dict[str, dict[str, Any]] = {}
    by_stage: dict[str, dict[str, Any]] = {}
    bases: dict[str, set[str]] = {}
    for r in rows:
        add(total, r)
        add(by_provider.setdefault(r.provider, bucket()), r)
        add(by_stage.setdefault(_stage_label(r.job_type), bucket()), r)
        bases.setdefault(r.provider, set()).add(r.cost_basis)

    rates = [r.usd_krw_rate for r in rows if r.usd_krw_rate]
    return {
        "project_id": project_id,
        "has_records": bool(rows),
        "total": total,
        "by_provider": [
            {
                "provider": p,
                "label": PROVIDER_LABELS.get(p, p),
                "basis": sorted(bases.get(p, set())),
                **v,
            }
            for p, v in sorted(by_provider.items(), key=lambda kv: -kv[1]["cost_krw"])
        ],
        "by_stage": [{"stage": k, **v} for k, v in by_stage.items()],
        "first_call_at": rows[0].created_at if rows else None,
        "last_call_at": rows[-1].created_at if rows else None,
        "fx_rate_min": min(rates) if rates else None,
        "fx_rate_max": max(rates) if rates else None,
    }


async def project_cost_totals(session: AsyncSession) -> dict[str, dict[str, Any]]:
    """프로젝트 목록 카드용: 프로젝트별 원화 합계와 금액 미확인 호출 수."""
    rows = (
        await session.execute(
            select(ApiUsageEvent.project_id, ApiUsageEvent.cost_krw, ApiUsageEvent.cost_usd)
        )
    ).all()
    out: dict[str, dict[str, Any]] = {}
    for pid, krw, usd in rows:
        b = out.setdefault(pid, {"cost_krw": 0.0, "calls": 0, "unknown_calls": 0})
        b["calls"] += 1
        if krw is None or usd is None:
            b["unknown_calls"] += 1
        else:
            b["cost_krw"] += krw
    return out
