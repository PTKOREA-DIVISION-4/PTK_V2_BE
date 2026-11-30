from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.cache import ResponseCache
from app.core.exceptions import ExternalApiError
from app.integrations.kosis_client import KosisClient
from app.services import kosis_stats_service as ks
from app.services.api_cost_service import extract_cost

# 가짜 KOSIS 응답 (형태는 실제 OpenAPI 응답과 같게, 수치는 임의)
SEARCH = {
    "가방": [
        {"ORG_ID": "301", "TBL_ID": "OLD", "TBL_NM": "오래된 표", "END_PRD_DE": "2015", "REC_TBL_SE": "Y"},
        {"ORG_ID": "101", "TBL_ID": "DT_SHOP", "TBL_NM": "온라인쇼핑몰 상품군별거래액", "STAT_NM": "온라인쇼핑동향조사",
         "END_PRD_DE": "2026", "REC_TBL_SE": "Y", "LINK_URL": "http://kosis.kr/statHtml/statHtml.do?orgId=101&tblId=DT_SHOP"},
        {"ORG_ID": "380", "TBL_ID": "DT_NOISE", "TBL_NM": "산업분류별 안전 현황", "END_PRD_DE": "2025", "REC_TBL_SE": "N"},
    ],
    "캐리어": [],
}
META = {
    "DT_SHOP": [
        {"OBJ_ID": "ITEM", "ITM_ID": "T20", "ITM_NM": "거래액", "UNIT_NM": "백만원"},
        {"OBJ_ID": "A", "OBJ_NM": "상품군별", "ITM_ID": "000", "ITM_NM": "합계"},
        {"OBJ_ID": "A", "OBJ_NM": "상품군별", "ITM_ID": "007", "ITM_NM": "가방"},
        {"OBJ_ID": "B", "OBJ_NM": "범위별", "ITM_ID": "00", "ITM_NM": "계"},
        {"OBJ_ID": "B", "OBJ_NM": "범위별", "ITM_ID": "10", "ITM_NM": "종합몰"},
    ],
    "DT_NOISE": [
        {"OBJ_ID": "ITEM", "ITM_ID": "T1", "ITM_NM": "사업장수", "UNIT_NM": "개"},
        {"OBJ_ID": "A", "OBJ_NM": "산업별", "ITM_ID": "0", "ITM_NM": "전체"},
    ],
}
DATA_ROWS = [
    {"PRD_DE": "2024", "DT": "1000", "UNIT_NM": "백만원"},
    {"PRD_DE": "2025", "DT": "1100", "UNIT_NM": "백만원"},
]


class FakeKosis:
    def __init__(self) -> None:
        self.data_calls: list[dict[str, Any]] = []

    def is_configured(self) -> bool:
        return True

    async def search_tables(self, keyword: str, **_: Any) -> list[dict[str, Any]]:
        return SEARCH.get(keyword, [])

    async def table_items(self, org_id: str, tbl_id: str, **_: Any) -> list[dict[str, Any]]:
        return META.get(tbl_id, [])

    async def table_data(self, org_id: str, tbl_id: str, **kw: Any) -> list[dict[str, Any]]:
        self.data_calls.append({"tbl_id": tbl_id, **kw})
        return DATA_ROWS if kw["period_type"] == "Y" else []


class FakeClaude:
    def __init__(self, series: list[dict[str, Any]]) -> None:
        self.series = series
        self.calls = 0

    def is_configured(self) -> bool:
        return True

    async def complete_json(self, *, user_prompt: str, **_: Any) -> dict[str, Any]:
        self.calls += 1
        if "검색어" in user_prompt:
            return {"keywords": ["가방"]}
        return {"series": self.series}


def _project() -> SimpleNamespace:
    return SimpleNamespace(id="p1", brand_name="알파브랜드", product_name="알파브랜드 캐리어", industry_category="패션잡화")


def _run(claude: Any) -> tuple[list, list[str], FakeKosis]:
    logs: list[str] = []
    kosis = FakeKosis()

    async def log(msg: str) -> None:
        logs.append(msg)

    items = asyncio.run(
        ks.collect_kosis_items(_project(), kosis=kosis, claude=claude, log=log, current_year=2026)
    )
    return items, logs, kosis


def test_base_keywords_strip_brand_and_split_industry() -> None:
    p = SimpleNamespace(brand_name="알파브랜드", product_name="알파브랜드 캐리어", industry_category="패션잡화/여행용품")
    assert ks.base_search_keywords(p) == ["캐리어", "패션잡화", "여행용품"]


def test_rank_drops_stale_tables_and_prefers_recommended() -> None:
    tables = ks.rank_candidate_tables(SEARCH, current_year=2026)
    assert [t.tbl_id for t in tables] == ["DT_SHOP", "DT_NOISE"]
    assert tables[0].link_url.startswith("https://kosis.kr/")


def test_llm_choice_maps_product_to_statistics_class_and_builds_source() -> None:
    claude = FakeClaude([{"org_id": "101", "tbl_id": "DT_SHOP", "item_id": "T20", "codes": {"A": "007", "B": "00"}, "reason": "캐리어는 가방 상품군"}])
    items, logs, kosis = _run(claude)
    assert len(items) == 1
    it = items[0]
    assert it.provider == "KOSIS" and it.channel == "kosis_stats" and it.section_code == "2_MARKET"
    assert it.source_url == "https://kosis.kr/statHtml/statHtml.do?orgId=101&tblId=DT_SHOP"
    assert it.metadata_json["series"] == [{"period": "2024", "value": 1000.0}, {"period": "2025", "value": 1100.0}]
    assert it.metadata_json["growth_pct"] == 10.0
    assert it.evidence_quote == "2025 가방 거래액 1,100 백만원 (직전 기간 대비 +10.0%)"
    assert "통계청 KOSIS" in it.content and "상품군별=가방" in it.content
    assert kosis.data_calls[0]["object_codes"] == ["007", "00"]
    assert any("검색어" in m for m in logs)


def test_llm_choice_with_unknown_codes_is_rejected_then_keyword_fallback() -> None:
    claude = FakeClaude([{"org_id": "101", "tbl_id": "DT_SHOP", "item_id": "NOPE", "codes": {}}])
    items, _, kosis = _run(claude)
    # AI 가 없는 항목을 고르면 버리고, 분류 이름 일치('가방')로 대신 고른다
    assert len(items) == 1
    assert kosis.data_calls[0]["object_codes"] == ["007", "00"]


def test_no_related_classification_means_empty_not_error() -> None:
    claude = FakeClaude([])
    original = SEARCH["가방"]
    SEARCH["가방"] = [original[2]]  # 잡음 표만 남김
    try:
        items, logs, _ = _run(claude)
    finally:
        SEARCH["가방"] = original
    assert items == []
    assert any("맞는 통계 분류 없음" in m for m in logs)


def test_kosis_is_free_in_cost_tracking() -> None:
    entry = extract_cost("kosis", "/statisticsSearch.do", {"items": []})
    assert entry is not None and entry.cost_basis == "FREE" and entry.cost_usd == 0.0


def test_client_treats_no_data_as_empty_and_does_not_cache_auth_errors(monkeypatch, tmp_path) -> None:
    client = KosisClient()
    client.api_key = "test-key"
    client.cache = ResponseCache(cache_dir=tmp_path)
    responses = [{"err": "30", "errMsg": "데이터가 존재하지 않습니다."}, {"err": "11", "errMsg": "유효하지 않은 인증KEY입니다."}]
    sent: list[dict[str, Any]] = []

    async def fake_request_json(method, path, *, params=None, cache_key_params=None, **_):
        sent.append({"params": params, "cache": cache_key_params})
        data = responses.pop(0)
        client.cache.set(client.provider_name, path, cache_key_params, data)
        return data

    monkeypatch.setattr(client, "request_json", fake_request_json)
    assert asyncio.run(client.search_tables("가방")) == []
    with pytest.raises(ExternalApiError):
        asyncio.run(client.table_items("101", "DT_X"))
    # 인증키는 요청에는 들어가지만 캐시 키에는 들어가지 않는다
    assert sent[0]["params"]["apiKey"] == "test-key"
    assert "apiKey" not in str(sent[0]["cache"])
    # 인증 오류 응답은 캐시에서 지워져 다음 호출을 막지 않는다
    assert client.cache.get(client.provider_name, "/statisticsData.do", sent[1]["cache"]) is None


def test_market_prompt_includes_kosis_as_supporting_evidence() -> None:
    import inspect

    from app.services import deck_synthesizer

    src = inspect.getsource(deck_synthesizer.DeckSynthesizer._run_batch_market)
    assert "통계청 KOSIS" in src and "kosis_stats" in src


def test_same_numbers_from_sibling_tables_are_kept_once() -> None:
    META["DT_SHOP2"] = META["DT_SHOP"]
    SEARCH["가방"].append({"ORG_ID": "101", "TBL_ID": "DT_SHOP2", "TBL_NM": "온라인쇼핑몰 판매매체별 상품군별거래액", "END_PRD_DE": "2026", "REC_TBL_SE": "Y"})
    claude = FakeClaude([
        {"org_id": "101", "tbl_id": "DT_SHOP", "item_id": "T20", "codes": {"A": "007", "B": "00"}},
        {"org_id": "101", "tbl_id": "DT_SHOP2", "item_id": "T20", "codes": {"A": "007", "B": "00"}},
    ])
    try:
        items, logs, _ = _run(claude)
    finally:
        SEARCH["가방"].pop()
        META.pop("DT_SHOP2")
    assert len(items) == 1
    assert any("같은 수치라 제외" in m for m in logs)
