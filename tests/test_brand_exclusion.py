"""분석에서 제외할 브랜드 (#156) — 이름이 비슷한 계열 브랜드 원문이 자사 원문으로 섞이지 않게 한다."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pytest
from sqlalchemy import create_engine, inspect, text

from app.core.database import _ensure_project_columns
from app.models.collection import RawSourceItem
from app.models.project import CompetitorTarget, Project
from app.models.factbook import SlideDraft
from app.schemas.common import SectionCode, SummarySplitMode
from app.services.brand_exclusion import (
    EXCLUSION_META_KEY,
    append_datalab_overlap_note,
    apply_brand_exclusion,
    clean_excluded_brands,
    datalab_overlap_note,
    exclusion_prompt_note,
    filter_excluded_posts,
    is_excluded,
    parse_judgements,
    rule_verdict,
    strip_excluded,
)
from app.services.brand_name_guard import build_brand_whitelist_prompt_block
from app.services.deck_sections import _filter_brand_sources

PID = "proj-excl-01"
BRAND = "샘플백"
SISTER = "샘플백 레드"
COMP = "비교백"


def _project(excluded: list[str] | None = None) -> Project:
    proj = Project(
        id=PID,
        name="샘플백 팩트북",
        brand_name=BRAND,
        product_name="샘플 캐리어",
        product_category="캐리어",
        industry_category="패션",
        analysis_track="MARKET_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 25),
        summary_split_mode=SummarySplitMode.SPLIT_2.value,
        excluded_brands=[SISTER] if excluded is None else excluded,
        benchmark_brands=[],
    )
    proj.competitors = [CompetitorTarget(project_id=PID, brand_name=COMP, product_name="비교 캐리어", display_order=0)]
    return proj


def _src(i: int, body: str, meta: dict[str, Any] | None = None) -> RawSourceItem:
    return RawSourceItem(
        id=f"s-{i}",
        project_id=PID,
        section_code=SectionCode.CONSUMER.value,
        provider="APIFY",
        channel="naver_blog",
        title=f"후기 {i}",
        content=body,
        evidence_quote="",
        source_url=f"https://blog.example.com/{i}",
        sentiment="NEUTRAL",
        published_at=datetime(2026, 11, 1),
        metadata_json=dict(meta or {}),
    )


class FakeJudge:
    """혼재 원문 판정. 본문에 '매장' 이 있으면 계열 브랜드 글(false)로 답한다."""

    def __init__(self, fail: bool = False) -> None:
        self.calls = 0
        self.fail = fail

    def is_configured(self) -> bool:
        return True

    async def complete_json(self, *, system_prompt: str, user_prompt: str, max_tokens: int = 4096) -> dict[str, Any]:
        self.calls += 1
        if self.fail:
            raise RuntimeError("boom")
        import json
        import re

        items = json.loads(re.search(r"게시글:\n(\[.*\])\n\n", user_prompt, re.S).group(1))
        return {"items": [{"id": it["id"], "about_target": "매장" not in it["text"], "reason": "근거"} for it in items]}


def test_clean_excluded_brands_dedupes_and_drops_own_brand() -> None:
    assert clean_excluded_brands(["  샘플백  레드 ", "샘플백레드", "샘플백", "", "기타백"], BRAND) == ["샘플백 레드", "기타백"]
    assert len(clean_excluded_brands([f"브랜드{i}" for i in range(10)], BRAND)) == 6


def test_strip_excluded_ignores_spacing_and_case() -> None:
    assert BRAND not in strip_excluded("샘플백레드 신상 캐리어", [SISTER])
    assert "Red" not in strip_excluded("SAMPLE red 신상", ["Sample Red"])
    # 자사명만 쓴 부분은 남는다
    assert BRAND in strip_excluded("샘플백 레드 말고 샘플백 캐리어", [SISTER])


def test_rule_verdict_three_ways() -> None:
    proj = _project()
    assert rule_verdict(proj, _src(1, "샘플백 캐리어 바퀴가 튼튼"), [SISTER]) == "KEEP"
    assert rule_verdict(proj, _src(2, "샘플백 레드 백팩 신상 후기"), [SISTER]) == "EXCLUDE"
    assert rule_verdict(proj, _src(3, "샘플백 레드 백팩이랑 비교백 백팩 비교"), [SISTER]) == "KEEP"
    assert rule_verdict(proj, _src(4, "샘플백 레드 매장 옆 샘플백 캐리어"), [SISTER]) is None  # 혼재 → AI


def test_own_product_or_keyword_in_other_script_counts_as_own_mention() -> None:
    """브랜드명은 영문인데 본문은 한글 표기일 때 자사 제품 글을 규칙으로 빼지 않는다."""
    from app.models.project import KeywordGroup

    proj = _project(excluded=["샘플 러닝"])
    proj.brand_name = "Sample"
    proj.keyword_groups = [KeywordGroup(project_id=PID, group_type="OWN", label="자사", keywords=["샘플 페가", "페가 41"], hashtags=[])]
    # 제품 키워드가 남으면 혼재 → AI 판정
    assert rule_verdict(proj, _src(1, "샘플 러닝화 페가41 후기"), ["샘플 러닝"]) is None
    assert rule_verdict(proj, _src(2, "샘플 캐리어 후기 샘플 러닝 크루"), ["샘플 러닝"]) is None  # 제품명 '샘플 캐리어'
    assert rule_verdict(proj, _src(3, "샘플 러닝 크루 모집"), ["샘플 러닝"]) == "EXCLUDE"


@pytest.mark.asyncio
async def test_apply_drops_sister_brand_and_judges_mixed() -> None:
    proj = _project()
    sources = [
        _src(1, "샘플백 캐리어 바퀴가 튼튼"),
        _src(2, "샘플백 레드 백팩 신상 후기"),
        _src(3, "샘플백 레드 매장 방문, 샘플백 언급만"),
        _src(4, "샘플백 레드 말고 샘플백 캐리어 정말 좋아요"),
    ]
    judge = FakeJudge()
    kept, changed = await apply_brand_exclusion(judge, proj, sources)
    assert [s.id for s in kept] == ["s-1", "s-4"]
    assert judge.calls == 1
    assert {s.id for s in changed} == {"s-1", "s-2", "s-3", "s-4"}
    assert sources[2].metadata_json[EXCLUSION_META_KEY]["by"] == "AI"
    assert sources[1].metadata_json[EXCLUSION_META_KEY]["by"] == "RULE"

    # 같은 목록으로 다시 돌리면 판정을 재사용한다 (AI 재호출 없음)
    kept2, changed2 = await apply_brand_exclusion(judge, proj, sources)
    assert [s.id for s in kept2] == ["s-1", "s-4"] and not changed2 and judge.calls == 1


@pytest.mark.asyncio
async def test_list_change_rejudges_and_empty_list_restores() -> None:
    sources = [_src(2, "샘플백 레드 백팩 신상 후기")]
    await apply_brand_exclusion(FakeJudge(), _project(), sources)
    assert is_excluded(sources[0], [SISTER])
    # 목록이 바뀌면 이전 판정은 효력이 없다
    assert not is_excluded(sources[0], ["기타백"])

    kept, changed = await apply_brand_exclusion(FakeJudge(), _project(excluded=[]), sources)
    assert kept == sources and changed == sources
    assert EXCLUSION_META_KEY not in sources[0].metadata_json


@pytest.mark.asyncio
async def test_judge_failure_keeps_mixed_source_for_next_time() -> None:
    sources = [_src(3, "샘플백 레드 매장 방문, 샘플백 언급만")]
    kept, changed = await apply_brand_exclusion(FakeJudge(fail=True), _project(), sources)
    assert kept == sources and not changed


def test_parse_judgements_ignores_unknown_and_non_bool() -> None:
    batch = [_src(1, "a"), _src(2, "b")]
    res = {"items": [{"id": "s-1", "about_target": False}, {"id": "s-2", "about_target": "no"}, {"id": "x", "about_target": True}]}
    assert parse_judgements(res, batch) == {"s-1": ("EXCLUDE", "")}


def test_brand_filter_does_not_count_sister_brand_as_own() -> None:
    sources = [_src(1, "샘플백 레드 백팩이랑 비교백 비교"), _src(2, "샘플백 캐리어 후기")]
    assert [s.id for s in _filter_brand_sources(sources, BRAND)] == ["s-1", "s-2"]
    assert [s.id for s in _filter_brand_sources(sources, BRAND, excluded=[SISTER])] == ["s-2"]


def test_prompt_notes_mention_excluded_brand_only_when_set() -> None:
    assert SISTER in exclusion_prompt_note(_project())
    assert exclusion_prompt_note(_project(excluded=[])) == ""
    assert SISTER in build_brand_whitelist_prompt_block(_project())
    assert "분석 제외 브랜드" not in build_brand_whitelist_prompt_block(_project(excluded=[]))


def test_datalab_note_only_when_excluded_contains_own_name() -> None:
    assert SISTER in datalab_overlap_note(_project())
    assert datalab_overlap_note(_project(excluded=["기타백"])) == ""

    chart = SlideDraft(id="sl-1", project_id=PID, footnote="출처: 네이버 데이터랩", visual_assets_json=[])
    other = SlideDraft(id="sl-2", project_id=PID, footnote="출처: 언론 보도", visual_assets_json=[])
    assert append_datalab_overlap_note(_project(), [chart, other]) == 1
    assert "계열 브랜드" in chart.footnote and other.footnote == "출처: 언론 보도"
    assert append_datalab_overlap_note(_project(), [chart]) == 0  # 두 번 붙지 않는다


def test_keyword_posts_about_sister_brand_are_dropped() -> None:
    class Post:
        def __init__(self, kind: str, caption: str) -> None:
            self.rank_kind, self.caption, self.brand_label = kind, caption, ""

    posts = [Post("TOP", "샘플백 레드 콜라보"), Post("KEYWORD", "샘플백 레드 신상"), Post("KEYWORD", "샘플백 캐리어")]
    assert [p.caption for p in filter_excluded_posts(_project(), posts)] == ["샘플백 레드 콜라보", "샘플백 캐리어"]


def test_existing_projects_table_gets_excluded_brands_column() -> None:
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE projects (id VARCHAR(36) PRIMARY KEY)"))
        _ensure_project_columns(conn)
        _ensure_project_columns(conn)
        cols = {c["name"] for c in inspect(conn).get_columns("projects")}
    assert "excluded_brands" in cols


@pytest.mark.asyncio
async def test_project_api_saves_and_updates_excluded_brands(async_client) -> None:
    res = await async_client.post(
        "/api/v1/projects",
        json={
            "name": "샘플백 팩트북",
            "brand_name": BRAND,
            "product_name": "샘플 캐리어",
            "industry_category": "패션",
            "period_start": "2026-09-01",
            "period_end": "2026-11-25",
            "excluded_brands": [" 샘플백 레드 ", "샘플백"],
        },
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["excluded_brands"] == [SISTER]

    patched = await async_client.patch(f"/api/v1/projects/{body['id']}", json={"excluded_brands": []})
    assert patched.status_code == 200
    assert patched.json()["excluded_brands"] == []
