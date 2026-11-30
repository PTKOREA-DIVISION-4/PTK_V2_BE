import asyncio
import inspect

from app.services import collection_orchestrator as co


class _FakeCtx:
    def __init__(self) -> None:
        self.logs: list[tuple[str, str | None]] = []

    async def update_subtask(self, key: str, **kw) -> None:
        self.logs.append((key, kw.get("log_message")))


def test_heartbeat_logs_while_a_long_call_is_pending() -> None:
    """#57 외부 API 한 번이 오래 걸려도 그 사이 로그가 쌓여야 한다 (완료 때만 몰려 나오지 않게)."""

    async def run() -> _FakeCtx:
        ctx = _FakeCtx()
        async with co.heartbeat(ctx, "news_press", "검색 결과 대기 중", interval=0.02):
            await asyncio.sleep(0.11)
        n = len(ctx.logs)
        await asyncio.sleep(0.06)  # 블록을 벗어나면 더 이상 남기지 않는다
        assert len(ctx.logs) == n
        return ctx

    ctx = asyncio.run(run())
    assert len(ctx.logs) >= 3
    assert all(k == "news_press" and m and "검색 결과 대기 중" in m and "초 경과" in m for k, m in ctx.logs)


def test_heartbeat_stops_when_the_call_fails() -> None:
    async def run() -> _FakeCtx:
        ctx = _FakeCtx()
        try:
            async with co.heartbeat(ctx, "k", "대기", interval=0.01):
                raise RuntimeError("boom")
        except RuntimeError:
            pass
        await asyncio.sleep(0.05)
        return ctx

    assert asyncio.run(run()).logs == []


def test_each_collection_step_is_defined_once() -> None:
    """같은 이름의 메서드가 여러 번 정의되면 마지막 것만 실행돼, 앞쪽을 고쳐도 반영되지 않는다."""
    src = inspect.getsource(co)
    for name in ("_run_perplexity", "_run_news_press", "_run_community_voc", "_run_sns_official_top5", "_run_creator_collab"):
        assert src.count(f"async def {name}(") == 1, name
