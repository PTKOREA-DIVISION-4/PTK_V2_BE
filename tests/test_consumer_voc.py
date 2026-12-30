"""소비자 게시글 전체 감성 판정 · 반응 키워드 순위 · 대표 발화 선정 (#152)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pytest
from sqlalchemy import select

from app.models.collection import RawSourceItem
from app.models.project import CompetitorTarget, Project
from app.repositories.source_item_repo import SourceItemRepository
from app.schemas.common import SectionCode, SummarySplitMode
from app.services.consumer_voc_service import (
    VOC_BATCH_SIZE,
    label_consumer_voc,
    parse_classifications,
    parse_merge,
    pick_representative,
    rank_voc_keywords,
    voc_label,
    voc_theme,
)
from app.services.deck_sections import build_consumer_section_slides, voc_quote_text
from app.services.deck_synthesizer import VOC_FIXED_TABLE_TYPES, DeckSynthesizer

CONS = SectionCode.CONSUMER.value
PID = "proj-voc-01"
BRAND = "샘플홈"


def _project() -> Project:
    proj = Project(
        id=PID,
        name="샘플홈 팩트북",
        brand_name=BRAND,
        product_name="샘플 청소기",
        product_category="무선 청소기",
        industry_category="가전",
        analysis_track="MARKET_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 25),
        summary_split_mode=SummarySplitMode.SPLIT_2.value,
    )
    proj.competitors = [CompetitorTarget(project_id=PID, brand_name="비교홈", product_name="비교 청소기", display_order=0)]
    return proj


def _voc(
    i: int,
    *,
    sentiment: str = "NEUTRAL",
    label: dict[str, Any] | None = None,
    quote: str | None = None,
    day: int = 1,
) -> RawSourceItem:
    meta = {"voc": label} if label else {}
    return RawSourceItem(
        id=f"voc-{i}",
        project_id=PID,
        section_code=CONS,
        provider="APIFY",
        channel="naver_blog",
        title=f"{BRAND} 청소기 후기 {i}",
        content=f"{BRAND} 청소기 써본 후기 본문 {i}",
        evidence_quote=quote if quote is not None else f"{BRAND} 청소기를 한 달 써보니 느낀 점을 적어 봅니다 {i}",
        source_url=f"https://blog.example.com/{i}",
        sentiment=sentiment,
        published_at=datetime(2026, 11, day),
        metadata_json=meta,
    )


def _labeled(i: int, sentiment: str, theme: str, *, reaction: str | None = None, **kw: Any) -> RawSourceItem:
    """판정 완료 원문. reaction 을 안 주면 키워드가 든 반응 문장(검증 통과분)을 붙인다."""
    quote = reaction if reaction is not None else (f"{theme} 정말 만족해요 {i}" if theme else "")
    label = {"sentiment": sentiment, "keyword": theme, "theme": theme, "quote": quote}
    return _voc(i, sentiment=sentiment, label=label, **kw)


def _research() -> RawSourceItem:
    return RawSourceItem(
        id="res-1",
        project_id=PID,
        section_code=CONS,
        provider="PERPLEXITY",
        channel="perplexity_research",
        title="소비자 인식 리서치",
        content="리서치 보고서",
        source_url="https://research.example.org/1",
        sentiment="NEUTRAL",
        metadata_json={},
    )


class FakeClaude:
    """분류 요청이면 홀수 번째 글을 긍정·'흡입력 강함', 짝수 번째를 부정·'소음'으로 답한다."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def is_configured(self) -> bool:
        return True

    async def complete_json(self, *, system_prompt: str, user_prompt: str, max_tokens: int = 4096) -> dict[str, Any]:
        if '"map"' in user_prompt:
            self.calls.append("merge")
            return {"map": {"흡입력 강함": "흡입력", "소음": "소음"}}
        n = user_prompt.count('"i":') - 1  # 반환 형식 예시의 "i": 하나는 뺀다
        if "반응 문장을 하나씩" in user_prompt:
            self.calls.append("quote")
            return {"items": [{"i": i, "quote": "청소기를 한 달 써보니"} for i in range(n)]}
        self.calls.append("classify")
        return {
            "items": [
                {
                    "i": i,
                    "sentiment": "POSITIVE" if i % 2 == 0 else "NEGATIVE",
                    "keyword": "흡입력 강함" if i % 2 == 0 else "소음",
                    # 홀수 번째는 원문에 없는 문장 → 검증에서 버려진다
                    "quote": "청소기를 한 달 써보니" if i % 2 == 0 else "원문에 없는 지어낸 문장입니다",
                }
                for i in range(n)
            ]
        }


def test_parse_classifications_maps_index_and_drops_invalid() -> None:
    batch = [_voc(1), _voc(2), _voc(3)]
    res = {
        "items": [
            {"i": 0, "sentiment": "positive", "keyword": "흡입력", "quote": "“청소기를 한 달  써보니”"},
            {"i": 1, "sentiment": "NEUTRAL", "keyword": "정보"},  # 중립은 키워드 없음
            {"i": 2, "sentiment": "GOOD", "keyword": "x"},  # 잘못된 감성은 버림
            {"i": 9, "sentiment": "NEGATIVE", "keyword": "x"},  # 범위 밖
        ]
    }
    assert parse_classifications(res, batch) == {
        # 따옴표·공백 차이는 무시하고 원문 대조
        "voc-1": {"sentiment": "POSITIVE", "keyword": "흡입력", "quote": "청소기를 한 달 써보니"},
        "voc-2": {"sentiment": "NEUTRAL", "keyword": "", "quote": ""},
    }


def test_parse_merge_falls_back_to_original_keyword() -> None:
    assert parse_merge({"map": {"흡입력 강함": "흡입력"}}, ["흡입력 강함", "소음"]) == {"흡입력 강함": "흡입력", "소음": "소음"}
    assert parse_merge({}, ["소음"]) == {"소음": "소음"}


@pytest.mark.asyncio
async def test_label_consumer_voc_batches_all_and_skips_labeled() -> None:
    claude = FakeClaude()
    pending = [_voc(i) for i in range(1, VOC_BATCH_SIZE + 11)]  # 60건 → 분류 2회
    done = _voc(999, sentiment="POSITIVE", label={"sentiment": "POSITIVE", "keyword": "디자인", "theme": "디자인"})  # #154 이전 판정분
    sources = [*pending, done, _research()]

    changed = await label_consumer_voc(claude, _project(), sources)

    assert claude.calls.count("classify") == 2
    assert claude.calls.count("quote") == 1  # 이전 판정분은 반응 문장만 보충
    assert claude.calls.count("merge") == 1
    assert voc_label(done)["quote"] == "청소기를 한 달 써보니"
    assert voc_label(pending[0])["quote"] == "청소기를 한 달 써보니"
    assert voc_label(pending[1])["quote"] == ""  # 지어낸 문장은 버림
    assert all(voc_label(s) for s in pending)
    assert voc_label(_research()) is None and voc_label(sources[-1]) is None  # 리서치 보고서는 판정 대상이 아님
    assert {s.sentiment for s in pending} == {"POSITIVE", "NEGATIVE"}
    assert {voc_theme(s) for s in pending} == {"흡입력", "소음"}  # 같은 뜻 키워드를 대표 키워드로 묶음
    assert voc_theme(done) == "디자인"
    assert len(changed) == len(pending) + 1

    # 다시 생성해도 판정한 원문은 다시 보내지 않는다
    claude.calls.clear()
    assert await label_consumer_voc(claude, _project(), sources) == []
    assert claude.calls == []


def test_rank_counts_mixed_as_negative_and_excludes_neutral() -> None:
    sources = [
        _labeled(1, "POSITIVE", "흡입력"),
        _labeled(2, "POSITIVE", "흡입력"),
        _labeled(3, "POSITIVE", "디자인"),
        _labeled(4, "NEGATIVE", "소음"),
        _labeled(5, "MIXED", "소음"),
        _labeled(6, "NEUTRAL", ""),
        _voc(7, sentiment="POSITIVE"),  # 판정 전 원문은 집계하지 않는다
    ]
    ranking = rank_voc_keywords(sources)
    assert [(e["keyword"], e["count"], e["share_pct"]) for e in ranking["positive"]] == [("흡입력", 2, 66.7), ("디자인", 1, 33.3)]
    assert [(e["keyword"], e["count"]) for e in ranking["negative"]] == [("소음", 2)]
    assert (ranking["positive_total"], ranking["negative_total"]) == (3, 2)


def test_pick_representative_prefers_verified_reaction() -> None:
    no_reaction_recent = _labeled(1, "POSITIVE", "흡입력", reaction="", day=20)
    reaction_old = _labeled(2, "POSITIVE", "흡입력", day=2)
    reaction_recent = _labeled(3, "POSITIVE", "흡입력", day=10)
    assert pick_representative([no_reaction_recent, reaction_old, reaction_recent], voc_quote_text) is reaction_recent
    # 반응 문장도, 키워드가 든 인용문도 없으면 대표 발화를 두지 않는다
    assert pick_representative([no_reaction_recent], voc_quote_text) is None


def _deck(sources: list[RawSourceItem]) -> dict[str, Any]:
    slides, _ = build_consumer_section_slides(project=_project(), sources=sources, facts_by_sec={}, start_order=1)
    return {s.slide_type: s for s in slides}


def test_keyword_slide_and_voices_use_ranking() -> None:
    sources = [
        *[_labeled(i, "POSITIVE", "흡입력", day=i) for i in range(1, 6)],
        _labeled(6, "POSITIVE", "디자인"),
        _labeled(7, "NEGATIVE", "소음"),
        _labeled(10, "NEGATIVE", "소음"),
        _labeled(8, "MIXED", "무게"),
        _labeled(9, "NEUTRAL", ""),
        _research(),
    ]
    deck = _deck(sources)
    kw = deck["CONSUMER_VOC_KEYWORDS"]
    assert kw.title.startswith("4-3.")
    assert kw.table_json["rows"][0] == ["긍정", "흡입력", "5건", "83.3%"]
    assert ["아쉬움", "소음", "2건", "66.7%"] in kw.table_json["rows"]
    assert "'흡입력' 5건" in kw.headcopy
    assert kw.evidence_map_json[0]["data_type"] == "QUANT"

    voices = deck["CONSUMER_VOC_VOICES"]
    assert voices.title.startswith("4-4.")
    first_pos, first_neg = voices.table_json["rows"][0]
    # 1위 키워드의 가장 최근 게시글이 대표 발화
    assert first_pos.startswith("[흡입력 5건, ") and first_pos.endswith("흡입력 정말 만족해요 5")
    assert first_neg.startswith("[소음 2건, ")
    assert "선정 기준" in voices.footnote
    assert deck["OWN_SENTIMENT_DEEP_DIVE"].title.startswith("4-5.")
    assert deck["CONSUMER_BRAND_COMPARE"].title.startswith("4-6.")


def test_without_labels_no_keyword_slide() -> None:
    deck = _deck([_voc(1, sentiment="POSITIVE"), _voc(2, sentiment="NEGATIVE")])
    assert "CONSUMER_VOC_KEYWORDS" not in deck
    assert deck["CONSUMER_VOC_VOICES"].table_json["rows"]
    assert "선정 기준" not in deck["CONSUMER_VOC_VOICES"].footnote


def test_synthesis_does_not_overwrite_voc_tables() -> None:
    sources = [_labeled(1, "POSITIVE", "흡입력"), _labeled(2, "NEGATIVE", "소음")]
    deck = _deck(sources)
    before = deck["CONSUMER_VOC_VOICES"].table_json
    DeckSynthesizer._apply_synthesis(
        list(deck.values()),
        {
            "consumer_voc_voices": {
                "headcopy": "선택 이유와 이탈 요인",
                "table": {"headers": ["긍정", "부정"], "rows": [["AI 가 고른 예시", "AI 가 고른 예시"]]},
            }
        },
        SummarySplitMode.SPLIT_2,
        _project(),
    )
    assert "CONSUMER_VOC_VOICES" in VOC_FIXED_TABLE_TYPES
    assert deck["CONSUMER_VOC_VOICES"].table_json == before
    assert deck["CONSUMER_VOC_VOICES"].headcopy == "선택 이유와 이탈 요인"


@pytest.mark.asyncio
async def test_save_voc_labels_persists(test_session_factory) -> None:
    async with test_session_factory() as s:
        proj = _project()
        proj.competitors = []
        s.add(proj)
        s.add(_voc(1))
        await s.commit()

    # 진행 표시 경로처럼 닫힌 세션에서 읽은 객체를 바꾼 뒤 새 세션으로 저장
    async with test_session_factory() as s:
        src = (await s.execute(select(RawSourceItem).where(RawSourceItem.id == "voc-1"))).scalar_one()
    claude = FakeClaude()
    changed = await label_consumer_voc(claude, _project(), [src])
    async with test_session_factory() as s:
        await SourceItemRepository(s).save_voc_labels(changed)
        await s.commit()

    async with test_session_factory() as s:
        saved = (await s.execute(select(RawSourceItem).where(RawSourceItem.id == "voc-1"))).scalar_one()
        assert saved.sentiment == "POSITIVE"
        assert saved.metadata_json["voc"]["keyword"] == "흡입력 강함"


def test_pick_representative_prefers_quote_mentioning_keyword() -> None:
    recent_generic = _labeled(1, "POSITIVE", "흡입력", reaction="", day=20)
    older_direct = _labeled(
        2, "POSITIVE", "흡입력", reaction="", quote="카펫 위에서도 흡입력이 확실히 좋아서 만족스럽습니다", day=3
    )
    assert pick_representative([recent_generic, older_direct], voc_quote_text) is older_direct


def test_keyword_ranking_brief_for_synthesis() -> None:
    from app.services.deck_synthesizer import _keyword_ranking_brief

    brief = _keyword_ranking_brief([_labeled(1, "POSITIVE", "흡입력"), _labeled(2, "MIXED", "소음")])
    assert brief == {
        "positive": [{"keyword": "흡입력", "count": 1}],
        "negative_or_mixed": [{"keyword": "소음", "count": 1}],
        "positive_total": 1,
        "negative_or_mixed_total": 1,
    }
    assert _keyword_ranking_brief([_voc(1)]) == {}


def test_footnotes_keep_selection_rule_after_evidence_refresh() -> None:
    from app.services.evidence_map import refresh_evidence_map

    sources = [_labeled(1, "POSITIVE", "흡입력"), _labeled(2, "POSITIVE", "흡입력"), _labeled(3, "NEGATIVE", "소음")]
    deck = _deck(sources)
    refresh_evidence_map(list(deck.values()), sources, [])
    assert "선정: 상위 키워드별 반응 문장이 확인된 최근 발화 1건" in deck["CONSUMER_VOC_VOICES"].footnote
    assert "긍정 2건, 아쉬움(부정, 혼합) 1건 중 2건 이상 언급된 반응 키워드" in deck["CONSUMER_VOC_KEYWORDS"].footnote


def test_small_sample_and_no_repeated_keyword() -> None:
    sources = [
        _labeled(1, "POSITIVE", "착용감"),
        _labeled(2, "POSITIVE", "착용감"),
        _labeled(3, "POSITIVE", "컬러"),
        _labeled(4, "NEGATIVE", "사이즈"),
        _labeled(5, "MIXED", "디자인"),
    ]
    deck = _deck(sources)
    kw = deck["CONSUMER_VOC_KEYWORDS"]
    # 1건 키워드는 순위에서 빠진다
    assert kw.table_json["rows"] == [["긍정", "착용감", "2건", "66.7%"]]
    assert "아쉬움은 반복 언급 없음 (아쉬움 발화 2건)" in kw.headcopy
    claims = [b["claim"] for b in kw.bullets_json]
    assert claims[0].endswith("(표본 적음)")
    assert claims[1] == "아쉬움: 2건 이상 반복 언급된 키워드 없음 (아쉬움 발화 2건) (표본 적음)"
    assert "표본이 적어 순위는 참고용" in claims[2]
    # 실발화 장표는 1건 키워드도 건수를 붙여 보여준다
    neg_cells = [r[1] for r in deck["CONSUMER_VOC_VOICES"].table_json["rows"] if r[1]]
    assert any(c.startswith("[사이즈 1건, ") for c in neg_cells)


def test_no_keyword_slide_without_repeated_keywords() -> None:
    deck = _deck([_labeled(1, "POSITIVE", "착용감"), _labeled(2, "NEGATIVE", "사이즈")])
    assert "CONSUMER_VOC_KEYWORDS" not in deck
    assert deck["CONSUMER_VOC_VOICES"].table_json["rows"]


def test_verify_reaction_quote_rejects_fabrication() -> None:
    from app.services.consumer_voc_service import verify_reaction_quote

    text = "가죽 패널도 군더더기 없이 잘 마감되어 있고, 색상 분배가 균형 잡혀 있어요"
    assert verify_reaction_quote("가죽 패널도 군더더기 없이 잘 마감되어 있고", text) == "가죽 패널도 군더더기 없이 잘 마감되어 있고"
    assert verify_reaction_quote("마감이 훌륭하다는 평가", text) == ""
    assert verify_reaction_quote("좋아요", "좋아요 좋아요") == ""  # 너무 짧음


def test_blog_chrome_removed_from_quotes() -> None:
    from app.services.deck_sections import voc_reaction_text

    src = _labeled(1, "POSITIVE", "소재", reaction="", quote="카테고리 이동 홍길동의 패션 블로그 · 소재가 부드럽고 신을수록 편안해요")
    assert voc_quote_text(src) == "소재가 부드럽고 신을수록 편안해요"
    assert voc_reaction_text(src) == "소재가 부드럽고 신을수록 편안해요"


def test_translated_source_uses_translation_not_reaction() -> None:
    from app.services.deck_sections import voc_reaction_text

    src = _labeled(1, "NEGATIVE", "브랜드 이미지", reaction="Is the brand losing its cool status")
    src.metadata_json = {**src.metadata_json, "ko_quote": "브랜드가 쿨한 자리를 잃고 있나요"}
    assert voc_reaction_text(src).endswith("브랜드가 쿨한 자리를 잃고 있나요")


def test_translated_reaction_source_can_be_representative() -> None:
    from app.services.deck_sections import voc_reaction_text

    src = _labeled(1, "NEGATIVE", "브랜드 이미지", reaction="Is the brand losing its cool status")
    src.metadata_json = {**src.metadata_json, "ko_quote": "브랜드가 쿨한 자리를 잃고 있나요"}
    assert pick_representative([src], voc_quote_text) is src
    assert "브랜드가 쿨한 자리를 잃고 있나요" in voc_reaction_text(src)
