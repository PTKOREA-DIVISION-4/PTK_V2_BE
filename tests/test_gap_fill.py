from __future__ import annotations

import json
from datetime import date

import pytest

from app.models.factbook import SlideDraft
from app.models.project import CompetitorTarget, Project, SnsAccount
from app.services.collection_orchestrator import thin_brands
from app.services.deck_sections import normalize_missing_cell
from app.services.gap_fill_service import R_NO_ROW_TOPIC, R_NO_SUBJECT, R_UNSUPPORTED, fill_gaps, find_gaps

URL_A = "https://blog.example.com/a"
URL_B = "https://review.example.com/b"
URL_TIRE = "https://tire-maker.example.com/press/1"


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
    p.sns_accounts = [
        SnsAccount(owner_type="COMPETITOR", brand_label="베타브랜드", platform="INSTAGRAM", handle="betabrand_official", account_url="https://instagram.com/betabrand_official")
    ]
    return p


def _slide(slide_type: str, headers: list[str], rows: list[list[str]]) -> SlideDraft:
    return SlideDraft(
        id=slide_type, project_id="p1", section_code="4_CONSUMER", slide_order=1, slide_type=slide_type,
        title=f"{slide_type} 장표", headcopy="h", table_json={"headers": headers, "rows": rows}, kpi_cards_json=[],
    )


def _compare_slide() -> SlideDraft:
    return _slide(
        "CONSUMER_BRAND_COMPARE",
        ["브랜드", "좋다는 점", "우려", "자사 시사점"],
        [["알파브랜드", "내구성", "확인 못 함", "-"], ["베타브랜드", "-", "", "-"]],
    )


def _research(*responses: dict):
    calls: list[str] = []

    async def fake(**kwargs: object) -> dict:
        calls.append(str(kwargs.get("topic_title")))
        return responses[min(len(calls), len(responses)) - 1]

    return fake, calls


def _resp(answers: list[dict], citations: list[str]) -> dict:
    return {"content": json.dumps({"answers": answers}), "citations": citations}


def test_gaps_are_value_cells_only_not_judgement_columns() -> None:
    gaps = find_gaps([_compare_slide()], project=_project())
    assert {(g.row_label, g.header) for g in gaps} == {
        ("알파브랜드", "우려"),
        ("베타브랜드", "좋다는 점"),
        ("베타브랜드", "우려"),
    }
    beta = next(g for g in gaps if g.row_label == "베타브랜드")
    assert "betabrand" in beta.subjects  # SNS 핸들의 영문 표기도 대상 표기로 인정


@pytest.mark.asyncio
async def test_quote_must_name_the_row_brand_and_numbers_must_match() -> None:
    slide = _compare_slide()
    fake, _ = _research(
        _resp(
            [
                {"id": "g1", "candidates": [
                    # 원문에 알파브랜드가 없음 → 탈락, 다음 후보로
                    {"value": "무게 부담", "source_url": URL_A, "quote": "캐리어가 무거워 부담된다"},
                    {"value": "무게 4.2kg 부담", "source_url": URL_A, "quote": "알파브랜드 캐리어는 무게가 4.2kg이라 부담된다"},
                ]},
                # 영문 핸들 표기로 브랜드가 확인됨 → 채움
                {"id": "g2", "candidates": [{"value": "가벼움", "source_url": URL_B, "quote": "BetaBrand 캐리어는 가벼움이 장점"}]},
                # 숫자가 원문에 없음 → 탈락
                {"id": "g3", "candidates": [{"value": "불만 37%", "source_url": URL_B, "quote": "베타브랜드 불만이 많다"}]},
            ],
            [URL_A, URL_B],
        ),
        _resp([], [URL_A]),  # 재질의도 못 찾음
    )
    result = await fill_gaps(project=_project(), slides=[slide], research=fake)

    rows = slide.table_json["rows"]
    assert rows[0][2] == "무게 4.2kg 부담"
    assert rows[1][1] == "가벼움"
    assert normalize_missing_cell(rows[1][2]) == "-"
    assert (result.attempted, result.filled, result.left_blank) == (3, 2, 1)
    assert result.rejections[R_NO_SUBJECT] == 1


@pytest.mark.asyncio
async def test_quote_naming_the_brand_must_also_support_the_value() -> None:
    """브랜드는 나오지만 값 내용(소재·내구성)이 원문에 없으면 채우지 않는다."""
    slide = _slide("CONSUMER_BRAND_COMPARE", ["브랜드", "우려"], [["베타브랜드", "-"]])
    cand = {"value": "ABS 소재·충격 내구성 한계", "source_url": URL_B, "quote": "베타브랜드 캐리어는 리뷰 10,619개에 별점 4.79점"}
    fake, _ = _research(_resp([{"id": "g1", "candidates": [cand]}], [URL_B]))
    result = await fill_gaps(project=_project(), slides=[slide], research=fake)
    assert result.filled == 0
    assert result.rejections[R_UNSUPPORTED] == 2  # 1차 + 재질의


@pytest.mark.asyncio
async def test_unrelated_source_cannot_fill_a_non_brand_row() -> None:
    """타이어 회사 보도자료가 캐리어를 언급해도, 행 주제('가성비 신흥')가 원문에 없으면 채우지 않는다."""
    slide = _slide("MARKET_PLAYERS", ["유형", "주 채널"], [["가성비 신흥", "-"]])
    tire = {"value": "온라인 판매 채널", "source_url": URL_TIRE, "quote": "타이어 회사가 베타브랜드와 협업해 캐리어 바퀴를 온라인으로 판매한다"}
    fake, calls = _research(
        _resp([{"id": "g1", "candidates": [tire]}], [URL_TIRE]),
        _resp([{"id": "g1", "candidates": [tire]}], [URL_TIRE]),
    )
    result = await fill_gaps(project=_project(), slides=[slide], research=fake)

    assert normalize_missing_cell(slide.table_json["rows"][0][1]) == "-"
    assert result.filled == 0
    assert result.rejections[R_NO_ROW_TOPIC] == 2
    assert len(calls) == 2  # 1차 + 탈락 칸 재질의 1회


@pytest.mark.asyncio
async def test_only_missed_cells_are_retried_and_can_fill_on_retry() -> None:
    slide = _compare_slide()
    first = _resp(
        [{"id": "g1", "candidates": [{"value": "바퀴 소음", "source_url": URL_A, "quote": "알파브랜드 바퀴 소음이 크다"}]}],
        [URL_A],
    )
    retry = _resp(
        [{"id": "g2", "candidates": [{"value": "가벼움", "source_url": URL_B, "quote": "베타브랜드 캐리어는 가벼움이 장점"}]}],
        [URL_B],
    )
    fake, calls = _research(first, retry)
    result = await fill_gaps(project=_project(), slides=[slide], research=fake)

    assert len(calls) == 2 and calls[1].startswith("[재검색]")
    assert result.filled == 2 and result.filled_on_retry == 1
    assert slide.table_json["rows"][1][1] == "가벼움"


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
