import sys
from pathlib import Path
from types import SimpleNamespace

from pptx import Presentation

from app.services.plain_language import find_jargon, plain_slide_fields, to_plain_korean

sys.path.insert(0, str(Path(__file__).parent))
from test_slide_layout_policy import _deck  # noqa: E402


def test_terms_become_plain_korean_with_matching_particles() -> None:
    """#67 대체할 말이 있는 전문 용어는 쉬운 말로, 조사는 받침에 맞게."""
    assert to_plain_korean("USP는 경량") == "차별점은 경량"
    assert to_plain_korean("VOC를 보면") == "소비자 반응을 보면"
    assert to_plain_korean("바이럴로 확산") == "입소문으로 확산"
    assert to_plain_korean("0. Executive Summary") == "0. 핵심 요약"
    assert to_plain_korean("INDEX") == "목차"  # 예전에 만든 팩트북의 목차 제목
    assert to_plain_korean("검색 점유율(SoS) 비교") == "검색 점유율 비교"  # 괄호 속 약어 중복 제거
    assert to_plain_korean("제품 포트폴리오 점검") == "제품 구성 점검"
    assert to_plain_korean("출처: Apify 국내 뉴스 검색 및 PressMetricsService 정량 집계") == "출처: 국내 뉴스 검색 및 보도 건수 집계"


def test_names_urls_and_everyday_words_are_kept() -> None:
    for text in ["알파브랜드 PRO 모델", "SAMSONITE RED 출시", "https://x.com/PR?VOC=1", "SNS TOP 5", "MZ 세대 트렌드", "AS 기간"]:
        assert to_plain_korean(text) == text


def test_quotes_and_raw_posts_are_not_rewritten() -> None:
    slide = SimpleNamespace(
        title="VOC 분석",
        headcopy="USP 중심",
        footnote=None,
        slide_type="CONSUMER_VOC",
        bullets_json=[{"claim": "바이럴 확산", "evidence_quote": "바이럴 덕분에 샀어요"}],
        kpi_cards_json=[],
        table_json={"headers": ["VOC 원문"], "rows": [["[네이버 블로그] 바이럴 보고 샀음"], ["바이럴 비중 높음"]]},
        as_is_to_be_json=None,
        visual_assets_json=[{"asset_type": "SNS_TOP5_CARD", "title": "TOP 1", "caption": "#바이럴 이벤트"}],
    )
    p = plain_slide_fields(slide)
    assert p["title"] == "소비자 반응 분석"
    assert p["bullets_json"][0]["claim"] == "입소문 확산"
    assert p["bullets_json"][0]["evidence_quote"] == "바이럴 덕분에 샀어요"  # 근거 원문은 그대로
    assert p["table_json"]["rows"][0][0] == "[네이버 블로그] 바이럴 보고 샀음"  # 출처 태그가 붙은 인용
    assert p["table_json"]["rows"][1][0] == "입소문 비중 높음"
    assert p["visual_assets_json"][0]["caption"] == "#바이럴 이벤트"  # SNS 게시물 원문
    assert slide.title == "VOC 분석"  # 입력 객체는 바꾸지 않음 (DB 원본 보존)


def test_whole_rendered_deck_has_no_replaceable_jargon(tmp_path: Path) -> None:
    from app.services.deck_sections import sanitize_slide_draft
    from app.services.ppt_renderer.renderer import PPTXRenderer

    project, deck, dl = _deck()
    deck = [sanitize_slide_draft(s) for s in deck]
    out = tmp_path / "plain.pptx"
    PPTXRenderer().render(project=project, slides=deck, datalab_series=dl, output_path=out)
    leftovers = []
    for i, s in enumerate(Presentation(str(out)).slides, 1):
        for sh in s.shapes:
            texts = [sh.text_frame.text] if getattr(sh, "has_text_frame", False) else []
            if getattr(sh, "has_table", False):
                texts += [c.text for r in sh.table.rows for c in r.cells]
            for t in texts:
                leftovers += [(i, term, t[:40]) for term in find_jargon(t)]
                assert "news_press" not in t, (i, t)  # 내부 채널 키가 그대로 보이면 안 됨
    assert leftovers == []
