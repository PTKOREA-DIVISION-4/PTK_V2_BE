"""재시도 실패 메시지가 빈칸으로 남지 않는지 (#91)."""

import asyncio

import httpx
import pytest

from app.core.exceptions import ExternalApiError
from app.integrations import base_client
from app.integrations.base_client import BaseApiClient, _RetryableHttpError, describe_failure


def test_timeout_message_is_not_empty() -> None:
    assert str(httpx.ReadTimeout("")) == ""  # 원래 문제: 원인이 빈 문자열
    assert describe_failure(httpx.ReadTimeout(""), 45) == "응답 시간 초과(45초)"
    assert describe_failure(httpx.ConnectTimeout("handshake timed out"), 45) == (
        "연결 시간 초과(45초): handshake timed out"
    )


def test_http_status_is_shown() -> None:
    assert describe_failure(_RetryableHttpError(503, ""), 45) == "HTTP 503"
    assert describe_failure(_RetryableHttpError(429, "rate limited"), 45) == "HTTP 429 rate limited"


def test_request_json_reports_timeout_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_request(self, **kwargs):  # noqa: ANN001
        raise httpx.ReadTimeout("")

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(httpx.AsyncClient, "request", fake_request)
    monkeypatch.setattr(base_client.asyncio, "sleep", no_sleep)

    client = BaseApiClient(base_url="https://example.invalid", timeout_seconds=45)
    client.provider_name = "dummy"
    with pytest.raises(ExternalApiError) as info:
        asyncio.run(client.request_json("GET", "/x", force_refresh=True))
    assert info.value.message.endswith("3회 재시도 후 실패했습니다: 응답 시간 초과(45초)")
