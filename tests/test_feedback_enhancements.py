from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

from pptx import Presentation

from app.models.collection import SnsTopPost
from app.models.factbook import SlideDraft
from app.models.project import Project
from app.schemas.common import SectionCode
from app.services.deck_linebreak_polisher import (
    apply_nominal_polish_updates,
    balance_korean_lines,
    collect_slides_needing_nominal_polish,
    format_multisection_prose,
    polish_deck_linebreaks,
)
from app.services.deck_sections import (
    _sns_cards_for_posts,
    enforce_nominal_ending,
    find_verbal_nominal_endings,
    polish_korean_ppt_style,
)
from app.services.ppt_renderer.renderer import PPTXRenderer
from app.services.ppt_renderer.theme import (
    TYPO_ACTION_TITLE_LONG,
    TYPO_BODY,
    TYPO_INSIGHT,
    TYPO_TABLE_CELL,
)
from app.services.sns_ranking_service import SnsRankingService


def test_pure_noun_endings_remove_verbal_nominal_forms() -> None:
    cases = [
        ("자사 검색 비중이 경쟁사보다 더 큼.", "큼"),
        ("숏폼 중심으로 커뮤니케이션 포지션을 바꿈", "바꿈"),
        ("공식 유튜브 바이럴이 성장을 견인함", "견인함"),
        ("온라인 중심 수요 재편이 가속화됨", "가속화됨"),
        ("체험형 팝업 운영을 통해 인식을 전환보임", "보임"),
        ("신규 협업 콘텐츠 비중이 높음", "높음"),
        ("오프라인 접점 확대가 필요함", "필요함"),
    ]
    for raw, forbidden in cases:
        out = enforce_nominal_ending(raw)
        assert not out.endswith(forbidden), f"{raw!r} -> {out!r}"
        assert find_verbal_nominal_endings(out) == [], f"{raw!r} -> {out!r}"

    # 진짜 명사는 보존 (경험, 포함, 흐름, 쏠림)
    for noun_phrase in [
        "오프라인 체험 및 제품 경험",
        "숏폼 중심 채널 쏠림",
        "하반기 수요 상승 흐름",
        "핵심 경쟁사 3개 포함",
    ]:
        out = polish_korean_ppt_style(noun_phrase)
        assert find_verbal_nominal_endings(out) == [], out
        assert out == noun_phrase


def test_balance_korean_lines_and_multisection_prose() -> None:
    long_hc = "알파브랜드 수분크림 검색 점유율 62.5% 기록 및 숏폼 전환 필요"
    balanced = balance_korean_lines(long_hc, max_width_px=640.0, font_px=26.0, max_lines=2)
    assert "\n" in balanced
    left, right = balanced.split("\n", 1)
    assert len(left.replace(" ", "")) >= 4
    assert len(right.replace(" ", "")) >= 4
    # 숫자+단위가 찢어지지 않아야 함
    assert not left.endswith("62.5") or not right.startswith("%")

    # 다문장 복문 셀은 문장 단위 줄바꿈 + 명사 종결
    prose = "2026년 4월 2030 타겟 참여형 팝업 캠페인을 운영함. 오프라인 체험 후 숏폼 리뷰 확산을 유도함."
    formatted = format_multisection_prose(prose)
    assert "\n" in formatted
    assert find_verbal_nominal_endings(formatted) == []


def test_collect_and_apply_nominal_polish_updates() -> None:
    slide = SlideDraft(
        id="s-1",
        project_id="p-1",
        section_code=SectionCode.OWN.value,
        slide_order=1,
        slide_type="OWN_PROFILE",
        title="1-1. 자사 프로필",
        headcopy="공식몰 비중이 경쟁사보다 큼",
        bullets_json=[{"claim": "소통 포지션을 전면 바꿈"}],
        table_json={"headers": ["항목", "내용"], "rows": [["전략", "숏폼 확장 중심"]]},
    )
    targets = collect_slides_needing_nominal_polish([slide])
    assert len(targets) == 2
    assert {t["path"] for t in targets} == {"headcopy", "bullet.0"}

    applied = apply_nominal_polish_updates(
        [slide],
        [
            {"slide_id": "s-1", "path": "headcopy", "revised": "공식몰 비중 경쟁사 대비 우위"},
            {"slide_id": "s-1", "path": "bullet.0", "revised": "소통 포지션 전면 전환"},
        ],
    )
    assert applied == 2
    polish_deck_linebreaks([slide])
    assert slide.headcopy == "공식몰 비중 경쟁사 대비 우위"
    assert slide.bullets_json[0]["claim"] == "소통 포지션 전면 전환"


def test_sns_post_summary_and_why_trending_flow(tmp_path: Path) -> None:
    post = SnsTopPost(
        project_id="p-1",
        owner_type="OWN",
        brand_label="알파브랜드",
        platform="YOUTUBE",
        rank_order=1,
        caption="여름 한정 미니 키트 개봉기 및 실사용 루틴 공유 #언박싱 #여름수분",
        post_url="https://youtube.com/watch?v=alpha123",
        views=185000,
        likes=5200,
        comments=340,
        is_creator_collab=True,
    )
    summary_dict = SnsRankingService.summarize_post_fallback(
        post,
        followers=20000,
        transcript="가볍게 발리고 하루 종일 촉촉해서 여름 여행 파우치에 꼭 넣는 필수템 리뷰",
    )
    assert summary_dict["content_summary"]
    assert summary_dict["why_trending"]
    assert find_verbal_nominal_endings(summary_dict["content_summary"]) == []
    assert find_verbal_nominal_endings(summary_dict["why_trending"]) == []

    cards = _sns_cards_for_posts(
        [post],
        {},
        follower_count=20000,
        transcript_by_url={"https://youtube.com/watch?v=alpha123": "가볍게 발리고 촉촉한 여행 루틴"},
    )
    assert len(cards) == 1
    meta = cards[0]["metadata"]
    assert meta["content_summary"]
    assert meta["why_trending"]
    assert cards[0]["annotation_text"] == meta["content_summary"]

    # Render PPTX and verify card renders without sub-9pt or hierarchy breakage
    assert TYPO_ACTION_TITLE_LONG.pt > TYPO_INSIGHT.pt > TYPO_BODY.pt > TYPO_TABLE_CELL.pt
    proj = Project(
        id="p-1",
        name="알파브랜드 팩트북",
        brand_name="알파브랜드",
        product_name="수분크림",
        industry_category="뷰티",
        analysis_track="REVIEW_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 25),
    )
    proj.competitors = []
    sns_slide = SlideDraft(
        project_id="p-1",
        section_code=SectionCode.OWN.value,
        slide_order=1,
        slide_type="OWN_YOUTUBE_TOP5",
        title="1-4. 자사 유튜브 TOP 5",
        headcopy="크리에이터 협업 언박싱 숏폼 고조회 견인",
        visual_assets_json=cards,
        bullets_json=[{"claim": "크리에이터 협업 영상 중심\n높은 조회수 확보"}],
    )
    out_pptx = tmp_path / "sns_summary.pptx"
    rendered = PPTXRenderer().render(project=proj, slides=[sns_slide], datalab_series=[], output_path=out_pptx)
    assert rendered == 2
    prs = Presentation(str(out_pptx))
    slide_text = "\n".join(sh.text for s in prs.slides for sh in s.shapes if getattr(sh, "has_text_frame", False))
    assert "흥행 요인:" in slide_text
