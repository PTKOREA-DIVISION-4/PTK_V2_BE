"""한 장(1280x720)에 다 들어가지 않는 표·카드 장표를 여러 장으로 나눈다.

웹 장표 스튜디오와 PPTX 가 같은 장 수를 보여야 하므로, 덱을 DB 에 저장하기 직전에 한 번만 나눈다.
나눈 장은 제목 끝에 `(1/3)` 처럼 쪽 번호를 붙이고, 핵심 지표·핵심 발견·차트는 첫 장에만 둔다
(이어지는 장은 표·카드만 넓게 쓴다). 장 높이는 웹 캔버스 글자 크기 기준으로 어림한다.
"""

from __future__ import annotations

import copy
import math
import re
import uuid
from typing import Any

from app.models.factbook import SlideDraft

# 웹 캔버스(1280x720) 기준 본문 영역 어림값(px)
_SLIDE_H = 720
_FRAME_PAD_Y = 32  # py-4
_TITLE_ROW_H = 24
_FOOTNOTE_H = 34
_BODY_MARGIN_Y = 20  # my-2.5
_CONTENT_W = 1224  # 1280 - px-7 * 2

# 표 1장 최대 행 수 (PPTX 표도 같은 수를 넘기지 않는다)
MAX_TABLE_ROWS = 8
APPENDIX_ROWS_PER_PAGE = 14

# 표가 아니라 전용 카드로 그리는 장표와 한 장당 항목 수
_CARD_ROWS_PER_PAGE = {
    "OWN_CHANNELS": 3,
    "CONSUMER_TARGET": 3,
}
# AWARD_CASE_DETAIL 은 항목 수가 정해진 전용 레이아웃(항목·본문 + 사진)이라 나누지 않는다
_NEVER_SPLIT = {"COVER", "INDEX", "SECTION_DIVIDER", "AWARD_CASE_DETAIL"}
_NON_CHART_ASSETS = {"SNS_TOP5_CARD", "READING_GUIDE", "SLIDE_STYLE", "EVIDENCE_INDEX"}
_PAGE_SUFFIX_RE = re.compile(r"\s*\(\d+/\d+\)\s*$")


def text_px_width(text: Any, font_px: float) -> float:
    """글자 폭 어림값(px): 한글·한자는 글자 크기만큼, 그 밖은 0.58배."""
    width = 0.0
    for ch in str(text or ""):
        if "가" <= ch <= "힯" or "㄰" <= ch <= "㆏" or "一" <= ch <= "鿿":
            width += font_px
        else:
            width += font_px * 0.58
    return width


def wrapped_lines(text: Any, font_px: float, width_px: float) -> int:
    if width_px <= 0:
        return 1
    return max(1, math.ceil(text_px_width(text, font_px) / width_px))


def _headcopy_h(headcopy: str) -> float:
    n = len(headcopy or "")
    font, line = (26, 32) if n <= 44 else (23, 29) if n <= 68 else (20.5, 26.5)
    return wrapped_lines(headcopy, font, _CONTENT_W) * line


def _kpi_count(slide: SlideDraft) -> int:
    empty = {"", "0건", "0.0%", "0%", "0개", "-", "—", "n/a", "확인 못 함", "수집 없음"}
    return len([k for k in (slide.kpi_cards_json or []) if str(k.get("value") or "").strip().lower() not in empty][:4])


def _has_reading_guide(slide: SlideDraft) -> bool:
    for a in slide.visual_assets_json or []:
        if not isinstance(a, dict):
            continue
        if str((a.get("metadata") or {}).get("reading_guide") or "").strip():
            return True
        if a.get("asset_type") == "READING_GUIDE" and str(a.get("caption") or "").strip():
            return True
    return False


def _insight_strip_h(bullets: list[dict[str, Any]]) -> float:
    shown = [b for b in bullets if isinstance(b, dict)][:3]
    if not shown:
        return 0.0
    col_w = (_CONTENT_W - 110 - 16 * (len(shown) - 1)) / len(shown) - 30
    lines = max(wrapped_lines(str(b.get("claim") or ""), 17, col_w) for b in shown)
    return 22 + lines * 24


def body_height(slide: SlideDraft, *, first_page: bool) -> float:
    """제목·핵심 지표·읽는 법·핵심 발견 띠·각주를 뺀 본문 높이(px)."""
    used = _FRAME_PAD_Y + _TITLE_ROW_H + 14 + _headcopy_h(slide.headcopy or "") + _FOOTNOTE_H + _BODY_MARGIN_Y
    if first_page:
        if _kpi_count(slide):
            used += 100
        if _has_reading_guide(slide):
            used += 36
        if slide.bullets_json and slide.slide_type not in {"APPENDIX_SOURCES", "DATA_GAP"}:
            used += _insight_strip_h(list(slide.bullets_json or []))
    return _SLIDE_H - used


def _chart_assets(slide: SlideDraft) -> list[dict[str, Any]]:
    return [
        a for a in (slide.visual_assets_json or [])
        if isinstance(a, dict) and a.get("asset_type") not in _NON_CHART_ASSETS
    ]


def _table_replaced_by_board(slide: SlideDraft) -> bool:
    """웹·PPTX 가 표 대신 전용 보드(스크린 주석·케이스 보드·해시태그)를 그리는 장표인지."""
    for a in _chart_assets(slide):
        t = a.get("asset_type")
        meta = a.get("metadata") or {}
        if t == "SCREEN_ANNOTATED" and a.get("local_path") and slide.slide_type != "OWN_PRESS_ANALYSIS":
            return True
        if t == "CASE_STUDY_BOARD" and (meta.get("frames") or meta.get("execution_points") or meta.get("voc_bubbles")):
            return True
        if t == "HASHTAG_3WAY_COMPARISON":
            return True
    return False


def _col_widths(headers: list[str], rows: list[list[Any]], total_w: float, font_px: float) -> list[float]:
    """웹 표(auto layout)처럼 긴 글이 있는 열에 폭을 더 준다."""
    n = max(len(headers), max((len(r) for r in rows), default=0), 1)
    need = []
    for c in range(n):
        longest = max(
            [text_px_width(headers[c] if c < len(headers) else "", font_px)]
            + [text_px_width(r[c] if c < len(r) else "", font_px) for r in rows]
        )
        need.append(max(70.0, min(longest, total_w * 0.6)))
    s = sum(need) or 1.0
    return [total_w * w / s for w in need]


def _generic_row_heights(headers: list[str], rows: list[list[Any]], total_w: float) -> tuple[float, list[float]]:
    font, line, pad = 14, 20, 24
    widths = _col_widths(headers, rows, total_w, font)
    cell_pad = 32
    header_h = 6 + max(wrapped_lines(h, 13.5, w - cell_pad) for h, w in zip(headers, widths)) * 20 + 20 if headers else 0
    heights = []
    for r in rows:
        lines = max(
            (wrapped_lines(r[c] if c < len(r) else "", font, widths[c] - cell_pad) for c in range(len(widths))),
            default=1,
        )
        heights.append(pad + lines * line + 1)
    return header_h, heights


def _row_heights(slide: SlideDraft, rows: list[list[Any]], *, with_chart: bool) -> tuple[float, list[float]]:
    headers = [str(h) for h in ((slide.table_json or {}).get("headers") or [])]
    st = slide.slide_type
    if st == "CONSUMER_VOC_VOICES":
        # 긍정·부정 두 열 카드: 한 열 폭 약 560px, 출처 줄 + 발화(14px)
        heights = []
        for r in rows:
            lines = max((wrapped_lines(c, 14, 520) for c in r), default=1)
            heights.append(10 + 40 + lines * 19)
        return 46, heights
    if st in {"COMPETITOR_DETAIL", "CONSUMER_BRAND_COMPARE"}:
        total = 690 if (st == "CONSUMER_BRAND_COMPARE" and with_chart) else _CONTENT_W
        n = max(len(headers), max((len(r) for r in rows), default=0), 2)
        first_w = total / (0.8 + 2 * (n - 1)) * 0.8 if st == "COMPETITOR_DETAIL" else total / (1 + 1.4 * (n - 1))
        rest_w = (total - first_w) / max(1, n - 1)
        font, line = (16, 22) if st == "COMPETITOR_DETAIL" else (14, 20)
        heights = []
        for r in rows:
            lines = max(
                [wrapped_lines(r[0] if r else "", 17 if st == "COMPETITOR_DETAIL" else 15, first_w - 40)]
                + [wrapped_lines(c, font, rest_w - 32) for c in r[1:]]
            )
            heights.append(18 + lines * line)
        return 34, heights
    total_w = 590 if with_chart else _CONTENT_W
    return _generic_row_heights(headers, rows, total_w)


def _pack_rows(
    slide: SlideDraft, rows: list[list[Any]], *, max_rows: int, first_budget: float, rest_budget: float, first_with_chart: bool
) -> list[list[list[Any]]]:
    pages: list[list[list[Any]]] = []
    cur: list[list[Any]] = []
    i = 0
    while i < len(rows):
        is_first = not pages
        budget = first_budget if is_first else rest_budget
        with_chart = first_with_chart and is_first
        candidate = cur + [rows[i]]
        header_h, heights = _row_heights(slide, candidate, with_chart=with_chart)
        fits = header_h + sum(heights) <= budget and len(candidate) <= max_rows
        if fits or not cur:
            cur = candidate
            i += 1
        else:
            pages.append(cur)
            cur = []
    if cur:
        pages.append(cur)
    return pages


def _row_chunks(slide: SlideDraft) -> list[list[list[Any]]] | None:
    """장표를 나눠야 하면 쪽별 행 목록을, 아니면 None 을 돌려준다."""
    st = slide.slide_type
    if st in _NEVER_SPLIT or not isinstance(slide.table_json, dict):
        return None
    rows = [r for r in (slide.table_json.get("rows") or []) if isinstance(r, list)]
    if len(rows) <= 1:
        return None

    if st == "APPENDIX_SOURCES":
        size = APPENDIX_ROWS_PER_PAGE
    elif st in _CARD_ROWS_PER_PAGE:
        size = _CARD_ROWS_PER_PAGE[st]
    elif st == "OWN_NEW_PRODUCTS":
        showcase = next((a for a in _chart_assets(slide) if a.get("asset_type") == "PRODUCT_SHOWCASE"), None)
        items = ((showcase or {}).get("metadata") or {}).get("items") or []
        rich = any(isinstance(it, dict) and (it.get("local_path") or it.get("reviews")) for it in items)
        size = 2 if rich else 3
    else:
        if _table_replaced_by_board(slide):
            return None
        charts = [a for a in _chart_assets(slide) if a.get("asset_type") != "PRODUCT_SHOWCASE"]
        with_chart = bool(charts) and st not in {"CONSUMER_VOC_VOICES", "COMPETITOR_DETAIL"}
        max_rows = 4 if st == "CONSUMER_VOC_VOICES" else 6 if st in {"COMPETITOR_DETAIL", "CONSUMER_BRAND_COMPARE"} else MAX_TABLE_ROWS
        pages = _pack_rows(
            slide,
            rows,
            max_rows=max_rows,
            first_budget=body_height(slide, first_page=True),
            rest_budget=body_height(slide, first_page=False),
            first_with_chart=with_chart,
        )
        return pages if len(pages) > 1 else None

    if len(rows) <= size:
        return None
    # 마지막 장에 한두 개만 남지 않게 장마다 고르게 나눈다 (예: 4개를 3개씩 → 2+2)
    n_pages = math.ceil(len(rows) / size)
    base, extra = divmod(len(rows), n_pages)
    chunks, start = [], 0
    for i in range(n_pages):
        end = start + base + (1 if i < extra else 0)
        chunks.append(rows[start:end])
        start = end
    return chunks


def _page_id(base_id: str | None, page: int) -> str | None:
    if not base_id:
        return None
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"slide-page:{base_id}:{page}"))


def _page_title(title: str, page: int, total: int) -> str:
    base = _PAGE_SUFFIX_RE.sub("", title or "").strip()
    return f"{base} ({page}/{total})"[:240]


def _showcase_for_rows(assets: list[dict[str, Any]], start: int, count: int) -> list[dict[str, Any]]:
    """신제품 쪽마다 제품 이미지·후기 항목의 행 번호를 그 쪽 기준으로 다시 맞춘다."""
    out = []
    for a in assets:
        if isinstance(a, dict) and a.get("asset_type") == "PRODUCT_SHOWCASE":
            meta = dict(a.get("metadata") or {})
            items = []
            for it in meta.get("items") or []:
                if not isinstance(it, dict):
                    continue
                row = it.get("row")
                if isinstance(row, int) and not (start <= row < start + count):
                    # 이름으로도 찾으므로 다른 쪽 항목은 행 번호만 떼고 남긴다
                    items.append({**it, "row": None})
                else:
                    items.append({**it, "row": (row - start) if isinstance(row, int) else row})
            meta["items"] = items
            out.append({**a, "metadata": meta})
        else:
            out.append(copy.deepcopy(a))
    return out


def _continuation_assets(assets: list[Any], start: int, count: int) -> list[dict[str, Any]]:
    """이어지는 쪽에는 차트·읽는 법을 빼고, 서식(SLIDE_STYLE)·신제품 이미지만 남긴다."""
    keep = []
    for a in assets:
        if not isinstance(a, dict):
            continue
        if a.get("asset_type") in {"SLIDE_STYLE", "PRODUCT_SHOWCASE"}:
            keep.append(a)
    return _showcase_for_rows(keep, start, count)


def paginate_slide(slide: SlideDraft) -> list[SlideDraft]:
    chunks = _row_chunks(slide)
    if not chunks:
        return [slide]
    total = len(chunks)
    headers = list((slide.table_json or {}).get("headers") or [])
    extra_table = {k: v for k, v in (slide.table_json or {}).items() if k not in {"headers", "rows"}}
    base_title = slide.title
    original_assets = list(slide.visual_assets_json or [])
    pages: list[SlideDraft] = []
    start = 0
    for idx, chunk in enumerate(chunks, start=1):
        table = {**copy.deepcopy(extra_table), "headers": list(headers), "rows": copy.deepcopy(chunk)}
        if idx == 1:
            slide.title = _page_title(base_title, 1, total)
            slide.table_json = table
            if slide.slide_type == "OWN_NEW_PRODUCTS":
                slide.visual_assets_json = _showcase_for_rows(original_assets, 0, len(chunk))
            pages.append(slide)
        else:
            pages.append(
                SlideDraft(
                    id=_page_id(slide.id, idx),
                    project_id=slide.project_id,
                    section_code=slide.section_code,
                    slide_order=slide.slide_order,
                    slide_type=slide.slide_type,
                    title=_page_title(base_title, idx, total),
                    headcopy=slide.headcopy,
                    kpi_cards_json=[],
                    bullets_json=[],
                    table_json=table,
                    visual_assets_json=_continuation_assets(original_assets, start, len(chunk)),
                    as_is_to_be_json=None,
                    footnote=slide.footnote,
                    evidence_map_json=copy.deepcopy(slide.evidence_map_json),
                    review_status=slide.review_status,
                )
            )
        start += len(chunk)
    return pages


def paginate_deck(slides: list[SlideDraft]) -> list[SlideDraft]:
    """덱 전체에서 넘치는 장표를 이어지는 장으로 나눈 새 목록을 돌려준다 (순서·목차는 호출한 쪽에서 다시 매긴다)."""
    out: list[SlideDraft] = []
    for s in slides:
        out.extend(paginate_slide(s))
    return out


def paginate_and_reindex(slides: list[SlideDraft]) -> list[SlideDraft]:
    """넘치는 장표를 나눈 뒤 장 번호와 목차 쪽수를 다시 매긴다 (저장 직전에 한 번 호출)."""
    from app.services.deck_sections import recompute_index_slide

    out = paginate_deck(slides)
    recompute_index_slide(out)
    return out
