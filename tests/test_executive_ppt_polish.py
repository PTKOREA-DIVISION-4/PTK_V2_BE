from __future__ import annotations

from datetime import date

import pytest

from app.models.project import Project
from app.schemas.common import SummarySplitMode
from app.services.deck_blueprint import polish_korean_ppt_style
from app.services.deck_sections import find_verbal_nominal_endings
from app.services.deck_synthesizer import (
    DeckSynthesizer,
    PPT_STYLE_PROMPT_RULES,
    _extract_price_discount_from_table,
    _sanitize_table,
)


# AI 말투·내부 용어. 무엇으로 바꾸는지는 사전에서 바뀔 수 있으니 "남지 않는지"만 본다.
_AI_JARGON = ("단일 분석 타겟", "비교 경쟁 세트", "수집·검증 원천", "관찰된 특징")


def _assert_ppt_noun_ending(text: str) -> None:
    """PPT 문장은 '~다/~함/~음/~됨/~임/~큼/~바꿈' 없이 순수 체언(명사)으로 끝낸다."""
    assert text, "빈 문장"
    assert not text.rstrip(".").endswith("다"), text
    assert find_verbal_nominal_endings(text) == [], f"잔여 동명사 어미 발견: {text!r}"


def test_polish_korean_ppt_style_removes_ai_jargon_and_converts_endings() -> None:
    samples = [
        ("단일 분석 타겟: 테스트브랜드", "테스트브랜드"),
        ("비교 경쟁 세트 대비 관찰된 특징", None),
        ("수집·검증 원천 부족으로 판단이 불가하다.", None),
        ("검색 점유율 62.5%에 달한다.", "62.5%"),
        ("추가 수집이 필요하다.", None),
        ("신규 협업 콘텐츠 비중이 높다.", "협업 콘텐츠"),
    ]
    for raw, must_keep in samples:
        out = polish_korean_ppt_style(raw)
        assert not any(j in out for j in _AI_JARGON), out
        _assert_ppt_noun_ending(out)
        if must_keep:
            assert must_keep in out  # 내용·숫자는 그대로 남는다
    # URL 은 손대지 않는다
    assert polish_korean_ppt_style("https://example.com/test.html") == "https://example.com/test.html"


@pytest.mark.asyncio
async def test_deck_synthesizer_runs_all_8_batches_with_ppt_style_guard() -> None:
    class _FakeClaude:
        def __init__(self) -> None:
            self.prompts: list[str] = []

        async def complete_json(self, *, system_prompt: str, user_prompt: str, max_tokens: int = 4000):
            del system_prompt, max_tokens
            self.prompts.append(user_prompt)
            if "overview: Executive Summary" in user_prompt:
                return {
                    "overview": {
                        "headcopy": "브랜드A 검색 점유율 65% 우위를 유지하고 있다.",
                        "table": {
                            "headers": ["핵심 영역", "주요 현황 및 인사이트"],
                            "rows": [
                                ["1. 자사", "공식 유튜브 바이럴이 성장을 견인함"],
                                ["2. 시장", "온라인 중심 수요 재편이 가속화됨"],
                                ["3. 경쟁", "검색 점유율 격차 유지"],
                                ["4. 소비자", "경량성·내구성 긍정 발화 다수"],
                            ],
                        },
                        "bullets": [
                            {"claim": "숏폼 중심 크리에이티브 확장이 필요하다.", "evidence_quote": None, "source_name": "종합"}
                        ],
                    },
                    "summary_parts": [],
                    "as_is_to_be": {
                        "headcopy": "실사용 신뢰 기반 전환 전략이 필요하다.",
                        "as_is_points": ["조회수 대비 구매 전환 근거가 부족하다."],
                        "key_issues": ["가격 저항 완화가 시급하다."],
                        "to_be_directions": ["실사용 숏폼 시리즈를 강화한다."],
                    },
                    "data_gaps": {"headcopy": "오프라인 매출 데이터는 미확보 상태다."},
                }
            if "own_profile" in user_prompt:
                return {
                    "own_profile": {
                        "headcopy": "단일 분석 타겟: 브랜드A 점유율이 상승하고 있다.",
                        "kpi_cards": [
                            {"label": "분석 트랙", "value": "Track A"},
                            {"label": "자사 검색 점유율", "value": "65.0%", "delta": "+24.5%", "basis": "데이터랩"},
                        ],
                        "bullets": [
                            {"claim": "비교 경쟁 세트 대비 검색 모멘텀이 높다.", "evidence_quote": None, "source_name": "데이터랩"}
                        ],
                    }
                }
            return {}

    proj = Project(
        id="proj-synth-test",
        name="브랜드A 팩트북",
        brand_name="브랜드A",
        product_name="히어로모델",
        industry_category="소비재/리테일",
        analysis_track="REVIEW_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 25),
        summary_split_mode=SummarySplitMode.SPLIT_2.value,
    )
    proj.competitors = []

    fake_claude = _FakeClaude()
    deck = await DeckSynthesizer(fake_claude).synthesize_deck(  # type: ignore[arg-type]
        project=proj,
        sources=[],
        facts=[],
        datalab_series=[],
        sns_posts=[],
        media_assets=[],
        split_mode=SummarySplitMode.SPLIT_2,
    )

    # 몇 번에 나눠 부르는지는 구현 방식이라 보지 않는다. 모든 호출에 PPT 작성 규칙이 들어가는지만 본다.
    assert fake_claude.prompts
    assert all(PPT_STYLE_PROMPT_RULES in p for p in fake_claude.prompts)

    # AI 가 '~다' 문장과 내부 용어를 돌려줘도 장표에는 명사형·쉬운 말로 들어가고 내용은 남는다.
    overview = next(s for s in deck if s.slide_type == "OVERVIEW")
    assert "65%" in overview.headcopy
    _assert_ppt_noun_ending(overview.headcopy)
    assert "숏폼" in overview.bullets_json[0]["claim"]
    _assert_ppt_noun_ending(overview.bullets_json[0]["claim"])
    assert len((overview.table_json or {}).get("rows", [])) == 4

    own_prof = next(s for s in deck if s.slide_type == "OWN_PROFILE")
    assert not any(j in own_prof.headcopy for j in _AI_JARGON)
    _assert_ppt_noun_ending(own_prof.headcopy)
    assert all(k["label"] != "분석 트랙" for k in (own_prof.kpi_cards_json or []))
    claim = own_prof.bullets_json[0]["claim"]
    assert not any(j in claim for j in _AI_JARGON)
    _assert_ppt_noun_ending(claim)


def test_table_dedupe_and_price_chart_fallback_extraction() -> None:
    cleaned = _sanitize_table(
        {
            "headers": ["라인업", "포지션", "정가 → 실판매가", "출처"],
            "rows": [
                ["모델A (20인치 기내용)", "상시 고할인 주력", "59.8만 / 35.9만 (-40%)", "공식몰"],
                ["모델B (28인치 위탁용)", "신제품 정가 방어", "77.9만 → 54.5만", "공식몰"],
            ],
        },
        None,
    )
    assert cleaned is not None
    assert cleaned["headers"] == ["라인업", "포지션", "정가 → 실판매가"]
    assert len(cleaned["rows"][0]) == 3

    extracted = _extract_price_discount_from_table(cleaned)
    assert len(extracted) == 2
    assert extracted[0]["list_price"] == 59.8
    assert extracted[0]["sale_price"] == 35.9
    assert extracted[0]["discount_pct"] == 40.0
    assert extracted[1]["list_price"] == 77.9
    assert extracted[1]["sale_price"] == 54.5
    assert extracted[1]["discount_pct"] == 30.0


