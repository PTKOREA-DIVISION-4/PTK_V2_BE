from __future__ import annotations

from typing import Any

from app.core.config import get_settings
from app.core.exceptions import ExternalApiError
from app.integrations.base_client import BaseApiClient

# KOSIS 오류 코드 중 '결과 없음'은 정상 응답으로 본다. 나머지(인증키 오류 등)는 캐시에 남기면 안 된다.
KOSIS_NO_DATA_CODES = {"30"}


class KosisClient(BaseApiClient):
    """통계청 KOSIS 공유서비스(OpenAPI) 클라이언트: 통계표 검색 · 항목 메타 · 수치 조회.

    인증키는 쿼리 파라미터(apiKey)로만 보내고, 캐시 키에는 넣지 않는다.
    목록 응답은 BaseApiClient 가 {"items": [...]} 로 감싼다. 오류는 {"err": "..", "errMsg": ".."} 객체로 온다.
    """

    provider_name = "kosis"

    def __init__(self) -> None:
        settings = get_settings()
        super().__init__(base_url=settings.KOSIS_BASE_URL, max_concurrency=settings.MAX_CONCURRENT_KOSIS)
        self.api_key = settings.KOSIS_API_KEY.strip()

    def is_configured(self) -> bool:
        return bool(self.api_key)

    async def _get_list(self, path: str, params: dict[str, Any], *, force_refresh: bool) -> list[dict[str, Any]]:
        if not self.api_key:
            raise ExternalApiError(
                provider=self.provider_name,
                code="API_KEY_NOT_CONFIGURED",
                message="KOSIS 인증키(KOSIS_API_KEY)가 설정되지 않았습니다.",
                user_action_hint="backend/.env 에 KOSIS 공유서비스 인증키를 입력해 주세요.",
                retryable=False,
            )
        query = {**params, "format": "json", "jsonVD": "Y"}
        cache_params = {"path": path, "params": query}
        data = await self.request_json(
            "GET",
            path,
            params={**query, "apiKey": self.api_key},
            cache_key_params=cache_params,
            force_refresh=force_refresh,
        )
        err = str(data.get("err") or "").strip()
        if err:
            if err in KOSIS_NO_DATA_CODES:
                return []
            self.cache.delete(self.provider_name, path, cache_params)
            raise ExternalApiError(
                provider=self.provider_name,
                code=f"KOSIS_ERR_{err}",
                message=f"KOSIS 오류 {err}: {data.get('errMsg') or ''}".strip(),
                retryable=False,
            )
        items = data.get("items")
        return [r for r in items if isinstance(r, dict)] if isinstance(items, list) else []

    async def search_tables(self, keyword: str, *, result_count: int = 20, force_refresh: bool = False) -> list[dict[str, Any]]:
        """통합 검색: 키워드가 들어간 통계표 목록 (ORG_ID, TBL_ID, TBL_NM, STAT_NM, END_PRD_DE, REC_TBL_SE, LINK_URL …)."""
        return await self._get_list(
            "/statisticsSearch.do",
            {"method": "getList", "searchNm": keyword, "resultCount": result_count, "startCount": 1},
            force_refresh=force_refresh,
        )

    async def table_items(self, org_id: str, tbl_id: str, *, force_refresh: bool = False) -> list[dict[str, Any]]:
        """통계표 분류·항목 메타 (OBJ_ID, OBJ_NM, ITM_ID, ITM_NM, UP_ITM_ID, UNIT_NM). OBJ_ID='ITEM' 이 항목."""
        return await self._get_list(
            "/statisticsData.do",
            {"method": "getMeta", "type": "ITM", "orgId": org_id, "tblId": tbl_id},
            force_refresh=force_refresh,
        )

    async def table_data(
        self,
        org_id: str,
        tbl_id: str,
        *,
        item_id: str,
        object_codes: list[str],
        period_type: str,
        latest_count: int,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """선택한 항목·분류 한 줄의 최근 N개 기간 수치. object_codes 는 분류 순서(objL1, objL2 …)대로."""
        params: dict[str, Any] = {
            "method": "getList",
            "orgId": org_id,
            "tblId": tbl_id,
            "itmId": item_id,
            "prdSe": period_type,
            "newEstPrdCnt": latest_count,
        }
        for idx, code in enumerate(object_codes[:8], start=1):
            params[f"objL{idx}"] = code
        return await self._get_list("/Param/statisticsParameterData.do", params, force_refresh=force_refresh)
