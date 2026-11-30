from __future__ import annotations

import json
from datetime import date

import pytest

from app.models.factbook import SlideDraft
from app.models.project import CompetitorTarget, Project
from app.services.collection_orchestrator import thin_brands
from app.services.deck_sections import normalize_missing_cell
from app.services.gap_fill_service import fill_gaps, find_gaps


def _project() -> Project:
    p = Project(
        id="p1",
        name="알파브랜드 캐리어 팩트북",
        brand_name="알파브랜드",
        product_name="캐리어",
        industry_category="여행용품",
        period_start=date(2026, 1, 1),
        period_end=date(2026, 11, 30),
    )
    p.competitors = [CompetitorTarget(brand_name="베타브랜드", product_name="캐리어")]
    return p


def _compare_slide() -> SlideDraft:
    return SlideDraft(
        id="s1",
        project_id="p1",
        section_code="4_CONSUMER",
        slide_order=1,
        slide_type="CONSUMER_BRAND_COMPARE",
        title="브랜드별 소비자 인식 비교",
        headcopy="h",
        table_json={
            "headers": ["브랜드", "좋다는 점", "우려", "자사 시사점"],
            "rows": [
                ["알파브랜드", "내구성", "확인 못 함", "-"],
                ["베타브랜드", "-", "", "-"],
            ],
        },
        kpi_cards_json=[],
    )


def test_gaps_are_value_cells_only_not_judgement_columns() -> None:
    gaps = find_gaps([_compare_slide()])
    assert {(g.row_label, g.header) for g in gaps} == {
        ("알파브랜드", "우려"),
        ("베타브랜드", "좋다는 점"),
        ("베타브랜드", "우려"),
    }


@pytest.mark.asyncio
async def test_only_cited_answers_fill_and_the_rest_stay_dash() -> None:
    slide = _compare_slide()

    async def fake_research(**_: object) -> dict:
        answers = [
            # 출처가 검색 결과에 있고 숫자가 원문과 맞음 → 채움
            {"id": "g1", "value": "무게 4.2kg 부담", "source_url": "https://blog.example.com/a", "quote": "무게가 4.2kg이라 부담된다"},
            # 출처가 검색 결과에 없음 → 버림
            {"id": "g2", "value": "가성비", "source_url": "https://made-up.example.com", "quote": "가성비가 좋다"},
            # 숫자가 원문에 없음 → 버림
            {"id": "g3", "value": "불만 37%", "source_url": "https://blog.example.com/a", "quote": "불만이 많다"},
        ]
        return {"content": json.dumps({"answers": answers}), "citations": ["https://blog.example.com/a"]}

    result = await fill_gaps(project=_project(), slides=[slide], research=fake_research)

    rows = slide.table_json["rows"]
    assert rows[0][2] == "무게 4.2kg 부담"
    assert [normalize_missing_cell(c) for c in rows[1][1:3]] == ["-", "-"]
    assert (result.attempted, result.filled, result.left_blank) == (3, 1, 2)
    assert [e.source_url for e in result.evidence] == ["https://blog.example.com/a"]


@pytest.mark.asyncio
async def test_search_failure_leaves_cells_blank() -> None:
    slide = _compare_slide()

    async def broken_research(**_: object) -> dict:
        raise RuntimeError("timeout")

    result = await fill_gaps(project=_project(), slides=[slide], research=broken_research)
    assert result.filled == 0
    assert normalize_missing_cell(slide.table_json["rows"][0][2]) == "-"


def test_brands_with_few_results_get_a_follow_up_search() -> None:
    rows = [{"brand_name": "알파브랜드"}] * 5 + [{"brand_name": "베타브랜드"}]
    assert thin_brands(rows, ["알파브랜드", "베타브랜드", "감마브랜드"], minimum=3) == ["베타브랜드", "감마브랜드"]
