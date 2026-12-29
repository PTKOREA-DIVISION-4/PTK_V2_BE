"""글로벌 채널 1단계 마무리: 자사 틱톡·X·페이스북 장표, 해외 원문 한국어 번역 (#138).

브랜드·계정·수치는 모두 가상 값이다.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from app.models.collection import RawSourceItem, SnsTopPost
from app.models.project import CompetitorTarget, Project
from app.schemas.common import SectionCode, SummarySplitMode
from app.services.deck_sections import (
    build_consumer_section_slides,
    build_own_section_slides,
    voc_full_text,
    voc_quote_text,
)
from app.services.deck_synthesizer import DeckSynthesizer
from app.services.translation_service import (
    KO_QUOTE_KEY,
    needs_korean_translation,
    translate_quotes_to_korean,
)

BRAND = "Samplecos"
COMP = "Comparecos"
PID = "proj-global-02"


def _project() -> Project:
    proj = Project(
        id=PID,
        name="샘플 글로벌 팩트북",
        brand_name=BRAND,
        product_name="Sample Serum",
        product_category="세럼",
        industry_category="뷰티",
        analysis_track="MARKET_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 30),
        summary_split_mode=SummarySplitMode.SPLIT_2.value,
    )
    proj.competitors = [CompetitorTarget(project_id=PID, brand_name=COMP, product_name="Compare Serum", display_order=0)]
    return proj


def _post(platform: str, rank: int, views: int) -> SnsTopPost:
    return SnsTopPost(
        id=f"{platform}-{rank}",
        project_id=PID,
        owner_type="OWN",
        brand_label=BRAND,
        platform=platform,
        post_url=f"https://example.com/{platform.lower()}/{rank}",
        caption=f"{platform} launch post {rank} #SampleGlow",
        published_at=datetime(2026, 10, rank),
        views=views,
        likes=views // 20,
        comments=views // 400,
        engagement_score=float(views),
        rank_order=rank,
        is_creator_collab=False,
        key_takeaway="샘플 요약",
    )


def _profile(platform: str, followers: int) -> RawSourceItem:
    return RawSourceItem(
        project_id=PID,
        section_code=SectionCode.OWN.value,
        provider="SCRAPECREATORS",
        channel=f"{platform.lower()}_profile",
        title=f"[{BRAND}] 공식 {platform}",
        content="계정 규모",
        source_url=f"https://example.com/{platform.lower()}",
        sentiment="NEUTRAL",
        metadata_json={"followers": followers, "platform": platform, "owner_type": "OWN", "is_account_profile": True},
    )


def _own_slides(own_sns: list[SnsTopPost], profiles: list[RawSourceItem]):
    slides, _ = build_own_section_slides(
        project=_project(),
        sources=profiles,
        facts_by_sec={},
        own_dl=[],
        own_sns=own_sns,
        collab_sns=[],
        profile_sources=profiles,
        asset_by_id={},
        start_order=1,
    )
    return slides


def test_global_own_sns_slides_only_for_platforms_with_posts() -> None:
    own = [_post("INSTAGRAM", 1, 5000), _post("X", 1, 90000), _post("X", 2, 40000), _post("TIKTOK", 1, 300000)]
    slides = _own_slides(own, [_profile("X", 52000), _profile("TIKTOK", 8000)])
    types = [s.slide_type for s in slides]
    yt_idx = types.index("OWN_YOUTUBE_TOP5")
    global_slides = [s for s in slides if s.slide_type == "OWN_SNS_TOP5"]
    # 유튜브 다음에 틱톡·X 순서로, 게시물이 없는 페이스북 장표는 만들지 않는다
    assert types[yt_idx + 1 : yt_idx + 3] == ["OWN_SNS_TOP5", "OWN_SNS_TOP5"]
    assert [s.title for s in global_slides] == [
        "1-6. 자사 분석 — 공식 틱톡 기간 내 인기 게시물 TOP 5",
        "1-6. 자사 분석 — 공식 X 기간 내 인기 게시물 TOP 5",
    ]
    x_slide = global_slides[1]
    cards = [a for a in x_slide.visual_assets_json if a.get("asset_type") == "SNS_TOP5_CARD"]
    assert len(cards) == 2 and all(c["metadata"]["platform"] == "X" for c in cards)
    assert x_slide.footnote.startswith("기준: 설정 기간 내 자사 X 게시물")


def test_domestic_project_has_no_global_sns_slide() -> None:
    slides = _own_slides([_post("INSTAGRAM", 1, 5000), _post("YOUTUBE", 1, 7000)], [])
    assert not any(s.slide_type == "OWN_SNS_TOP5" for s in slides)


def test_apply_synthesis_fills_global_sns_slides_in_order() -> None:
    own = [_post("TIKTOK", 1, 300000), _post("X", 1, 90000)]
    deck = [s for s in _own_slides(own, []) if s.slide_type == "OWN_SNS_TOP5"]
    DeckSynthesizer._apply_synthesis(
        deck,
        {
            "own_global_sns_slides": [
                {"platform": "TIKTOK", "headcopy": "틱톡 챌린지 포맷 반응 집중", "cards": [{"rank": 1, "content_summary": "신제품 챌린지 영상", "why_trending": "참여형 해시태그 확산"}]},
                {"platform": "X", "headcopy": "X 출시 공지 리포스트 확산"},
            ]
        },
        SummarySplitMode.SPLIT_2,
        _project(),
    )
    assert deck[0].headcopy == "틱톡 챌린지 포맷 반응 집중"
    assert deck[1].headcopy == "X 출시 공지 리포스트 확산"
    card_meta = next(a for a in deck[0].visual_assets_json if a.get("asset_type") == "SNS_TOP5_CARD")["metadata"]
    assert "챌린지" in str(card_meta)


def test_needs_korean_translation() -> None:
    assert needs_korean_translation("This serum broke me out after two weeks")
    assert not needs_korean_translation("이 세럼 2주 쓰니 트러블 올라옴")
    assert not needs_korean_translation("Samplecos 세럼 후기, 보습은 좋은데 끈적임")  # 한국어 글 속 브랜드명
    assert not needs_korean_translation("#SampleGlow")


def _reddit(i: int, quote: str) -> RawSourceItem:
    return RawSourceItem(
        id=f"rd-{i}",
        project_id=PID,
        section_code=SectionCode.CONSUMER.value,
        provider="SCRAPECREATORS",
        channel="reddit",
        title=quote,
        content=quote,
        evidence_quote=quote,
        source_url=f"https://www.reddit.com/r/sample/comments/{i}/",
        sentiment="NEGATIVE" if i % 2 else "POSITIVE",
        metadata_json={"brand_name": BRAND},
    )


class _FakeClaude:
    def __init__(self, response=None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.prompts: list[str] = []

    async def complete_json(self, *, system_prompt, user_prompt, max_tokens=4096, force_refresh=False):
        self.prompts.append(user_prompt)
        if self.error:
            raise self.error
        return self.response


@pytest.mark.asyncio
async def test_translate_quotes_only_foreign_and_keeps_original() -> None:
    items = [
        _reddit(1, "Samplecos serum is way too sticky for oily skin"),
        _reddit(2, "Samplecos 보습은 좋은데 향이 강해요"),
        _reddit(3, "Love the texture of Samplecos, absorbs fast"),
    ]
    claude = _FakeClaude({"translations": [{"i": 0, "ko": "지성 피부엔 너무 끈적여요"}, {"i": 1, "ko": "제형이 좋고 흡수가 빨라요"}, {"i": 5, "ko": "범위 밖"}]})
    done = await translate_quotes_to_korean(items, claude)
    assert done == 2
    assert items[0].metadata_json[KO_QUOTE_KEY] == "지성 피부엔 너무 끈적여요"
    assert KO_QUOTE_KEY not in items[1].metadata_json  # 한국어 글은 번역하지 않는다
    assert items[2].metadata_json[KO_QUOTE_KEY] == "제형이 좋고 흡수가 빨라요"
    assert items[0].evidence_quote.startswith("Samplecos serum")  # 원문은 그대로
    assert items[0].metadata_json["brand_name"] == BRAND
    assert '"i": 1' in claude.prompts[0] and "향이 강해요" not in claude.prompts[0]


@pytest.mark.asyncio
async def test_translation_failure_does_not_raise() -> None:
    items = [_reddit(1, "Samplecos serum is way too sticky for oily skin")]
    assert await translate_quotes_to_korean(items, _FakeClaude(error=RuntimeError("no key"))) == 0
    assert KO_QUOTE_KEY not in items[0].metadata_json


def test_consumer_quotes_use_translation_with_mark() -> None:
    translated = _reddit(1, "Samplecos serum is way too sticky for oily skin")
    translated.metadata_json = {**translated.metadata_json, KO_QUOTE_KEY: "지성 피부엔 너무 끈적여요"}
    plain = _reddit(2, "Samplecos 보습은 좋은데 향이 강해요")
    assert voc_quote_text(translated) == "(번역) 지성 피부엔 너무 끈적여요"
    assert voc_quote_text(plain) == "Samplecos 보습은 좋은데 향이 강해요"
    assert voc_full_text(translated).endswith("(원문: Samplecos serum is way too sticky for oily skin)")

    slides, _ = build_consumer_section_slides(
        project=_project(),
        sources=[translated, plain],
        facts_by_sec={},
        start_order=1,
    )
    voices = next(s for s in slides if s.slide_type == "CONSUMER_VOC_VOICES")
    cells = " ".join(" ".join(r) for r in voices.table_json["rows"])
    assert "(번역) 지성 피부엔 너무 끈적여요" in cells
    assert "too sticky" not in cells
