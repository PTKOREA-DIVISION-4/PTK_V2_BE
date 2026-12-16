from __future__ import annotations

import pytest

from app.core.config import get_settings

TOKEN = "test-admin-token"


@pytest.fixture
def admin_token(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("ADMIN_TOKEN", TOKEN)
    get_settings.cache_clear()
    return TOKEN


@pytest.mark.asyncio
async def test_qa_feedback_create_list_delete_and_admin_export(
    async_client, admin_token
) -> None:
    proj_res = await async_client.post(
        "/api/v1/projects",
        json={
            "name": "알파브랜드 PoC 테스트",
            "brand_name": "알파브랜드",
            "product_name": "주력 에센스",
            "industry_category": "뷰티/스킨케어",
            "period_start": "2026-06-01",
            "period_end": "2026-12-01",
            "competitors": [],
        },
    )
    assert proj_res.status_code == 201
    project_id = proj_res.json()["id"]

    # Create slide-scoped feedback
    fb1_res = await async_client.post(
        f"/api/v1/projects/{project_id}/qa-feedbacks",
        json={
            "scope": "SLIDE",
            "stage": "REVIEW",
            "slide_id": "slide-1",
            "slide_order": 3,
            "slide_type": "OWN_PROFILE",
            "section_code": "1",
            "category": "FACT_ERROR",
            "content": "공식몰 할인가와 정가가 반대로 표기되어 있습니다.",
        },
    )
    assert fb1_res.status_code == 201
    fb1 = fb1_res.json()
    assert fb1["scope"] == "SLIDE"
    assert fb1["slide_order"] == 3
    assert fb1["status"] == "OPEN"

    # Create overall feedback (slide fields should be cleared when scope != SLIDE)
    fb2_res = await async_client.post(
        f"/api/v1/projects/{project_id}/qa-feedbacks",
        json={
            "scope": "OVERALL",
            "stage": "COLLECT",
            "slide_id": "ignored-slide",
            "slide_order": 99,
            "category": "UX_REQUEST",
            "content": "전체적으로 장표 글자 크기가 조금 더 크면 좋겠습니다.",
        },
    )
    assert fb2_res.status_code == 201
    fb2 = fb2_res.json()
    assert fb2["scope"] == "OVERALL"
    assert fb2["slide_id"] is None
    assert fb2["slide_order"] is None

    # List project feedbacks
    list_res = await async_client.get(f"/api/v1/projects/{project_id}/qa-feedbacks")
    assert list_res.status_code == 200
    assert len(list_res.json()) == 2

    # Admin list & filter
    admin_list = await async_client.get(
        "/api/v1/admin/monitor/qa-feedbacks",
        params={"category": "FACT_ERROR"},
        headers={"X-Admin-Token": TOKEN},
    )
    assert admin_list.status_code == 200
    assert len(admin_list.json()) == 1
    assert admin_list.json()[0]["id"] == fb1["id"]

    # Admin status update
    patch_res = await async_client.patch(
        f"/api/v1/admin/monitor/qa-feedbacks/{fb1['id']}",
        json={"status": "RESOLVED"},
        headers={"X-Admin-Token": TOKEN},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["status"] == "RESOLVED"

    # Admin CSV export
    csv_res = await async_client.get(
        "/api/v1/admin/monitor/qa-feedbacks/export.csv",
        headers={"X-Admin-Token": TOKEN},
    )
    assert csv_res.status_code == 200
    assert "text/csv" in csv_res.headers["content-type"]
    csv_text = csv_res.content.decode("utf-8-sig")
    assert "공식몰 할인가와 정가가 반대로 표기되어 있습니다." in csv_text
    assert "RESOLVED" in csv_text

    # Delete feedback
    del_res = await async_client.delete(
        f"/api/v1/projects/{project_id}/qa-feedbacks/{fb2['id']}"
    )
    assert del_res.status_code == 204
    after_list = await async_client.get(f"/api/v1/projects/{project_id}/qa-feedbacks")
    assert len(after_list.json()) == 1
