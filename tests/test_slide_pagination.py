"""넘치는 표·카드 장표를 이어지는 장으로 나누는 규칙 (웹·PPTX 같은 장 수)."""

from app.models.factbook import SlideDraft
from app.services.slide_pagination import (
    APPENDIX_ROWS_PER_PAGE,
    MAX_TABLE_ROWS,
    paginate_and_reindex,
    paginate_deck,
)
from app.services.ppt_renderer.slide_builders import short_url_label


def _slide(slide_type: str, rows: list[list[str]], **kw) -> SlideDraft:
    return SlideDraft(
        id=kw.pop("id", f"id-{slide_type}"),
        project_id="p",
        section_code=kw.pop("section_code", "5_SUMMARY_CONCLUSION"),
        slide_order=1,
        slide_type=slide_type,
        title=kw.pop("title", "표 장표"),
        headcopy=kw.pop("headcopy", "헤드카피"),
        kpi_cards_json=kw.pop("kpi_cards_json", []),
        bullets_json=kw.pop("bullets_json", []),
        table_json={"headers": kw.pop("headers", ["A", "B", "C"]), "rows": rows},
        visual_assets_json=kw.pop("visual_assets_json", []),
        footnote="각주",
        review_status="NEEDS_REVIEW",
    )


def test_appendix_with_many_urls_is_split_into_numbered_pages() -> None:
    rows = [["1. 자사 분석", "국내 언론", f"기사 {i}", f"https://example.com/news/{i}"] for i in range(40)]
    s = _slide(
        "APPENDIX_SOURCES",
        rows,
        title="부록 1. 주요 출처 및 검증 URL 목록",
        headers=["섹션", "채널", "자료명", "출처 URL"],
        bullets_json=[{"claim": "요약"}],
    )
    pages = paginate_deck([s])
    assert len(pages) == 3
    assert [p.title for p in pages] == [
        "부록 1. 주요 출처 및 검증 URL 목록 (1/3)",
        "부록 1. 주요 출처 및 검증 URL 목록 (2/3)",
        "부록 1. 주요 출처 및 검증 URL 목록 (3/3)",
    ]
    assert all(len(p.table_json["rows"]) <= APPENDIX_ROWS_PER_PAGE for p in pages)
    # 모든 행이 빠짐없이 순서대로 들어간다
    assert [r for p in pages for r in p.table_json["rows"]] == rows
    # 첫 장은 원래 id 를 유지하고, 이어지는 장은 저장할 때마다 같은 id 를 받는다
    assert pages[0].id == "id-APPENDIX_SOURCES"
    again = paginate_deck([_slide("APPENDIX_SOURCES", rows, headers=["섹션", "채널", "자료명", "출처 URL"])])
    assert [p.id for p in pages[1:]] == [p.id for p in again[1:]]
    assert pages[1].bullets_json == [] and pages[1].kpi_cards_json == []


def test_short_table_is_not_split_and_long_table_is() -> None:
    short = _slide("MARKET_SIGNALS", [["항목", "짧은 내용", "의미"]] * 4)
    assert paginate_deck([short]) == [short]
    assert short.title == "표 장표"

    long_text = "검색 관심도가 성수기 직전 크게 오르고 유통 채널별 가격 차이가 벌어지는 흐름이 확인됨 " * 2
    long = _slide("MARKET_SIGNALS", [["항목", long_text, long_text]] * 8, bullets_json=[{"claim": "발견"}])
    pages = paginate_deck([long])
    assert len(pages) >= 2
    assert all(len(p.table_json["rows"]) <= MAX_TABLE_ROWS for p in pages)
    assert sum(len(p.table_json["rows"]) for p in pages) == 8


def test_product_showcase_pages_keep_their_images_by_row() -> None:
    rows = [[f"제품 {i}", "스펙 A / 스펙 B", "고객", "2026"] for i in range(4)]
    items = [{"name": f"다른 이름 {i}", "row": i, "local_path": f"/img/{i}.png", "reviews": [{"text": "좋음"}]} for i in range(4)]
    s = _slide(
        "OWN_NEW_PRODUCTS",
        rows,
        headers=["제품", "스펙", "고객", "출시"],
        visual_assets_json=[{"asset_type": "PRODUCT_SHOWCASE", "metadata": {"items": items}}],
    )
    pages = paginate_deck([s])
    assert len(pages) == 2
    second_items = pages[1].visual_assets_json[0]["metadata"]["items"]
    # 둘째 장의 0번 행(원래 2번 제품)은 원래 2번 항목 이미지를 쓴다
    assert next(it for it in second_items if it["row"] == 0)["local_path"] == "/img/2.png"


def test_index_page_counts_follow_split_pages() -> None:
    index = SlideDraft(
        id="idx", project_id="p", section_code="0_OVERVIEW", slide_order=1, slide_type="INDEX",
        title="목차", headcopy="", kpi_cards_json=[], bullets_json=[], visual_assets_json=[],
    )
    rows = [["5", "언론", f"기사 {i}", f"https://example.com/{i}"] for i in range(30)]
    app = _slide("APPENDIX_SOURCES", rows, headers=["섹션", "채널", "자료명", "출처 URL"])
    deck = paginate_and_reindex([index, app])
    assert [s.slide_order for s in deck] == [1, 2, 3, 4]
    summary_row = next(r for r in index.table_json["rows"] if "3장" in r[2])
    assert summary_row


def test_short_url_label_keeps_domain_and_shortens_long_paths() -> None:
    assert short_url_label("https://www.example.com/a/b") == "example.com/a/b"
    long_url = "https://news.example.co.kr/apps/newsinside.view/section/economy/detail?aid=1234567890"
    label = short_url_label(long_url)
    assert label.startswith("news.example.co.kr/")
    assert len(label) <= 46


def test_card_slides_are_split_evenly() -> None:
    rows = [[f"장면 {i}", "제약", "얻는 것", "잃는 것"] for i in range(4)]
    pages = paginate_deck([_slide("CONSUMER_TARGET", rows, headers=["장면", "제약", "얻는 것", "잃는 것"])])
    assert [len(p.table_json["rows"]) for p in pages] == [2, 2]
