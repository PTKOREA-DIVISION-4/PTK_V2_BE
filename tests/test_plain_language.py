from types import SimpleNamespace

from pptx import Presentation

from app.services.plain_language import (
    find_jargon,
    find_middle_dots,
    plain_slide_fields,
    strip_middle_dots,
    to_plain_korean,
)


def _has_batchim(ch: str) -> bool:
    return "가" <= ch <= "힣" and (ord(ch) - 0xAC00) % 28 != 0


def _particle_fits(text: str, particle_pair: tuple[str, str]) -> bool:
    """'X는/은', 'X를/을' 처럼 앞 글자 받침에 맞는 조사가 붙었는지 (ㄹ 받침 + 로 는 예외 처리)."""
    no_batchim, with_batchim = particle_pair
    for p in (with_batchim, no_batchim):  # '으로' 를 '로' 보다 먼저 찾는다
        i = text.find(p + " ")
        if i > 0:
            prev = text[i - 1]
            if p == "로" and (ord(prev) - 0xAC00) % 28 == 8:  # ㄹ 받침 + 로
                return True
            return (p == with_batchim) == _has_batchim(prev)
    return False


def test_terms_become_plain_korean_with_matching_particles() -> None:
    """#67 대체할 말이 있는 전문 용어는 쉬운 말로, 조사는 받침에 맞게.

    무엇으로 바꾸는지는 사전(PLAIN_TERMS)에서 바뀔 수 있으니 글자 그대로 비교하지 않는다.
    용어가 남지 않는지, 바뀐 말에 맞는 조사가 붙는지, 뒤 문장이 그대로인지만 본다.
    """
    for raw, pair, tail in [("USP는 경량", ("는", "은"), "경량"), ("VOC를 보면", ("를", "을"), "보면"), ("바이럴로 확산", ("로", "으로"), "확산")]:
        out = to_plain_korean(raw)
        assert find_jargon(out) == [], out
        assert out.endswith(tail)
        assert _particle_fits(out, pair), out
    for raw in ["0. Executive Summary", "INDEX", "제품 포트폴리오 점검"]:
        out = to_plain_korean(raw)
        assert out and find_jargon(out) == [], out
    # 괄호 속 약어 중복은 지운다
    assert "(" not in to_plain_korean("검색 점유율(SoS) 비교")
    # 내부 코드·도구 이름은 장표에 남지 않는다
    out = to_plain_korean("출처: Apify 국내 뉴스 검색 및 PressMetricsService 정량 집계")
    assert "Apify" not in out and "PressMetricsService" not in out and "국내 뉴스 검색" in out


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
    assert find_jargon(p["title"]) == [] and p["title"].endswith("분석")
    assert find_jargon(p["bullets_json"][0]["claim"]) == []
    assert p["bullets_json"][0]["evidence_quote"] == "바이럴 덕분에 샀어요"  # 근거 원문은 그대로
    assert p["table_json"]["rows"][0][0] == "[네이버 블로그] 바이럴 보고 샀음"  # 출처 태그가 붙은 인용
    assert find_jargon(p["table_json"]["rows"][1][0]) == []  # 인용이 아닌 칸은 바꾼다
    assert p["visual_assets_json"][0]["caption"] == "#바이럴 이벤트"  # SNS 게시물 원문
    assert slide.title == "VOC 분석"  # 입력 객체는 바꾸지 않음 (DB 원본 보존)


def test_middle_dots_are_replaced_naturally() -> None:
    assert strip_middle_dots("캠페인·이벤트·SNS·인플루언서") == "캠페인, 이벤트, SNS, 인플루언서"
    assert strip_middle_dots("5점 · 최상") == "5점 (최상)"
    assert strip_middle_dots("PART 5 · 5. 트렌드 동향 분석") == "PART 5 — 5. 트렌드 동향 분석"
    assert strip_middle_dots("https://example.com/a·b") == "https://example.com/a·b"
    assert find_middle_dots("긍정·부정") == ["·"]
    assert find_middle_dots("긍정, 부정") == []


def test_whole_rendered_deck_has_no_replaceable_jargon(rendered_sanitized_deck) -> None:
    leftovers = []
    middle_dot_hits = []
    for i, s in enumerate(Presentation(str(rendered_sanitized_deck)).slides, 1):
        for sh in s.shapes:
            texts = [sh.text_frame.text] if getattr(sh, "has_text_frame", False) else []
            if getattr(sh, "has_table", False):
                texts += [c.text for r in sh.table.rows for c in r.cells]
            for t in texts:
                leftovers += [(i, term, t[:40]) for term in find_jargon(t)]
                if find_middle_dots(t):
                    middle_dot_hits.append((i, t[:60]))
                assert "news_press" not in t, (i, t)  # 내부 채널 키가 그대로 보이면 안 됨
    assert leftovers == []
    assert middle_dot_hits == []
