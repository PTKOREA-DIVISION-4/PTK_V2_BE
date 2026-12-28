"""제품 카테고리(product_category) 입력이 시장·카테고리 문구와 리서치 질의에 쓰이는지 검증한다 (#128).

가명·합성 데이터만 쓴다: 브랜드 '샘플식품', 제품 '샘플면 골드', 카테고리 '비빔 라면'.
"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import create_engine, inspect, text

from app.core.database import _ensure_project_columns
from app.models.project import CompetitorTarget, Project
from app.schemas.common import SectionCode, SummarySplitMode
from app.schemas.project import KeywordRecommendRequest
from app.services.deck_blueprint import build_deterministic_deck
from app.services.deck_synthesizer import _target_label
from app.services.project_labels import market_label
from app.services.project_service import ProjectService
from app.services.research_query_planner import build_perplexity_queries

BRAND = "샘플식품"
PRODUCT = "샘플면 골드"
CATEGORY = "비빔 라면"


def _project(category: str | None = CATEGORY) -> Project:
    proj = Project(
        id="proj-category-01",
        name="샘플식품 팩트북",
        brand_name=BRAND,
        product_name=PRODUCT,
        product_category=category,
        industry_category="F&B",
        analysis_track="MARKET_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 25),
        summary_split_mode=SummarySplitMode.SPLIT_2.value,
    )
    proj.competitors = [
        CompetitorTarget(project_id=proj.id, brand_name="비교식품", product_name="비교면", display_order=0),
    ]
    return proj


def _deck_text(project: Project, section: str) -> str:
    deck = build_deterministic_deck(
        project=project,
        sources=[],
        facts=[],
        datalab_series=[],
        sns_posts=[],
        media_assets=[],
        split_mode=SummarySplitMode.SPLIT_2,
    )
    parts: list[str] = []
    for s in deck:
        if s.section_code != section:
            continue
        parts += [s.title or "", s.headcopy or "", s.footnote or ""]
        parts += [str(s.visual_assets_json or ""), str(s.bullets_json or ""), str(s.table_json or "")]
    return "\n".join(parts)


def test_market_label_prefers_category_and_falls_back_to_product() -> None:
    assert market_label(_project()) == CATEGORY
    assert market_label(_project(category=None)) == PRODUCT
    assert market_label(_project(category="   ")) == PRODUCT


def test_market_slides_name_the_category_not_the_product() -> None:
    text_ = _deck_text(_project(), SectionCode.MARKET.value)
    assert f"국내 {CATEGORY} 시장" in text_
    assert f"{CATEGORY} 카테고리" in text_
    assert f"국내 {PRODUCT} 시장" not in text_
    assert f"{PRODUCT} 카테고리" not in text_


def test_market_slides_keep_old_wording_without_category() -> None:
    # 카테고리를 입력받기 전 프로젝트는 지금까지처럼 제품명으로 동작한다
    text_ = _deck_text(_project(category=None), SectionCode.MARKET.value)
    assert f"국내 {PRODUCT} 시장" in text_


def test_research_queries_use_category_for_market_and_product_for_own() -> None:
    queries = build_perplexity_queries(_project())
    market = [q for q in queries if q.section_code == SectionCode.MARKET.value]
    assert market and all(CATEGORY in q.prompt for q in market)
    assert not any(f"'{PRODUCT}' 카테고리" in q.prompt or f"'{PRODUCT}' 시장" in q.prompt for q in queries)
    # 자사 제품 자체를 묻는 질의는 제품명을 유지한다
    own = [q for q in queries if q.section_code == SectionCode.OWN.value]
    assert own and all(PRODUCT in q.prompt for q in own)


def test_keyword_recommend_uses_category_for_market_and_competitor_groups() -> None:
    req = KeywordRecommendRequest(
        brand_name=BRAND,
        product_name=PRODUCT,
        product_category=CATEGORY,
        industry_category="F&B",
        competitor_brands=["비교식품"],
    )
    groups = {g.group_type.value: g for g in ProjectService.recommend_keywords(req).recommended_groups}
    assert CATEGORY in groups["INDUSTRY"].keywords
    assert groups["INDUSTRY"].label == f"{CATEGORY} 시장 키워드"
    assert f"비교식품 {CATEGORY}" in groups["COMPETITOR"].keywords
    assert f"{BRAND} {PRODUCT}" in groups["OWN"].keywords
    assert CATEGORY not in groups["OWN"].keywords


def test_claude_target_label_carries_category_only_when_given() -> None:
    assert f"제품 카테고리: {CATEGORY}" in _target_label(_project())
    assert "제품 카테고리" not in _target_label(_project(category=None))


def test_existing_projects_table_gets_product_category_column() -> None:
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE projects (id VARCHAR(36) PRIMARY KEY, product_name VARCHAR(150))"))
        _ensure_project_columns(conn)
        _ensure_project_columns(conn)  # 두 번 돌아도 안전해야 한다
        cols = {c["name"] for c in inspect(conn).get_columns("projects")}
    assert "product_category" in cols


@pytest.mark.asyncio
async def test_project_api_saves_and_updates_category(async_client) -> None:
    res = await async_client.post(
        "/api/v1/projects",
        json={
            "name": "샘플식품 샘플면 팩트북",
            "brand_name": BRAND,
            "product_name": PRODUCT,
            "product_category": f"  {CATEGORY} ",
            "industry_category": "F&B",
            "period_start": "2026-09-01",
            "period_end": "2026-11-25",
        },
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["product_category"] == CATEGORY
    industry_group = next(g for g in body["keyword_groups"] if g["group_type"] == "INDUSTRY")
    assert CATEGORY in industry_group["keywords"]

    patched = await async_client.patch(f"/api/v1/projects/{body['id']}", json={"product_category": "볶음 라면"})
    assert patched.status_code == 200
    assert patched.json()["product_category"] == "볶음 라면"

    cleared = await async_client.patch(f"/api/v1/projects/{body['id']}", json={"product_category": ""})
    assert cleared.json()["product_category"] is None
