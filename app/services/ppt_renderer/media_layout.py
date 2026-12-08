from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.slide import Slide
from pptx.util import Inches, Pt

from app.services.deck_blueprint import clean_slide_text, smart_truncate
from app.services.text_cleanup import normalize_sns_metric
from app.services.ppt_renderer.theme import (
    COLOR_LINE,
    COLOR_EMPHASIS,
    COLOR_INK,
    COLOR_INK_MUTED,
    FONT_FAMILY,
)


def add_contained_image(
    slide: Slide,
    *,
    image_path: str | Path,
    box_left: float,
    box_top: float,
    box_width: float,
    box_height: float,
) -> bool:
    """Places an image inside the target box preserving its natural aspect ratio."""
    path = Path(image_path)
    if not path.exists():
        return False
    try:
        with Image.open(path) as im:
            iw, ih = im.size
    except Exception:
        return False
    if iw <= 0 or ih <= 0:
        return False

    box_ratio = box_width / box_height
    img_ratio = iw / ih
    if img_ratio >= box_ratio:
        render_w = box_width
        render_h = box_width / img_ratio
    else:
        render_h = box_height
        render_w = box_height * img_ratio

    offset_x = box_left + (box_width - render_w) / 2.0
    offset_y = box_top + (box_height - render_h) / 2.0
    slide.shapes.add_picture(
        str(path),
        Inches(offset_x),
        Inches(offset_y),
        width=Inches(render_w),
        height=Inches(render_h),
    )
    return True


def add_cover_image(
    slide: Slide,
    *,
    image_path: str | Path,
    box_left: float,
    box_top: float,
    box_width: float,
    box_height: float,
) -> bool:
    """이미지를 상자에 꽉 채운다 (비율은 지키고 넘치는 쪽을 잘라냄) — 열마다 같은 크기로 맞출 때 쓴다."""
    path = Path(image_path)
    if not path.exists():
        return False
    try:
        with Image.open(path) as im:
            iw, ih = im.size
    except Exception:
        return False
    if iw <= 0 or ih <= 0:
        return False
    pic = slide.shapes.add_picture(
        str(path), Inches(box_left), Inches(box_top), width=Inches(box_width), height=Inches(box_height)
    )
    box_ratio = box_width / box_height
    img_ratio = iw / ih
    if img_ratio > box_ratio:  # 가로로 넓다 → 좌우를 자른다
        cut = (1.0 - box_ratio / img_ratio) / 2.0
        pic.crop_left = pic.crop_right = cut
    elif img_ratio < box_ratio:  # 세로로 길다 → 위아래를 자른다
        cut = (1.0 - img_ratio / box_ratio) / 2.0
        pic.crop_top = pic.crop_bottom = cut
    return True


def render_sns_top5_grid(
    slide: Slide,
    *,
    visual_assets: list[dict[str, Any]],
    top: float = 2.82,
    height: float = 3.96,
    icon_dir: Path | None = None,
) -> None:
    """SNS TOP 5 가로 순위 목록 (#105).

    행 = [순위] [썸네일(행 높이, 고정 폭·가로형으로 채워 자름)] [제목·설명(최대 2줄)] [지표(오른쪽 정렬, 한 줄)].
    모든 열의 x 가 행마다 같고, 행 사이는 1px 회색 선. 1위는 순위 숫자 색(강조)으로만 구분한다.
    """
    del icon_dir  # Intentionally unused: content slides omit web channel icons per executive design
    cards = visual_assets[:5]
    if not cards:
        return
    body_left = 0.55
    body_w = 13.333 - body_left * 2
    n = len(cards)
    row_h = height / n
    pad = 0.08

    rank_w = 0.45
    thumb_w = body_w / 7.0          # 웹과 같은 비율: 본문 폭의 약 1/7
    metric_w = body_w / 5.0         # 지표 열: 본문 폭의 약 1/5, 줄바꿈 없음
    col_gap = 0.24
    rank_x = body_left
    thumb_x = rank_x + rank_w
    text_x = thumb_x + thumb_w + col_gap
    metric_x = body_left + body_w - metric_w
    text_w = metric_x - col_gap - text_x
    thumb_h = row_h - pad * 2

    def _box(left: float, tp: float, w: float, h: float, runs: list[tuple[str, Any, bool, Any]],
             *, wrap: bool = True, align: Any = None, anchor: Any = MSO_ANCHOR.MIDDLE) -> None:
        tb = slide.shapes.add_textbox(Inches(left), Inches(tp), Inches(w), Inches(h))
        tf = tb.text_frame
        tf.word_wrap = wrap
        tf.vertical_anchor = anchor
        tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = Inches(0.0)
        for i, (text, size, bold, color) in enumerate(runs):
            para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            para.text = text
            para.font.name = FONT_FAMILY
            para.font.size = size
            para.font.bold = bold
            para.font.color.rgb = color
            if i > 0:
                para.space_before = Pt(3)
            if align is not None:
                para.alignment = align

    brand_size = min(14.0, max(12.5, row_h * 11.5))
    cap_size = min(12.5, max(11.0, row_h * 10.2))
    metric_size = min(13.0, max(11.5, row_h * 10.5))
    rank_size = min(20.0, max(16.0, row_h * 15.0))
    why_size = max(10.5, cap_size - 0.5)
    cap_chars = max(24, int(1.6 * text_w * 72.0 * 0.86 / cap_size))
    why_chars = max(20, int(1.2 * text_w * 72.0 * 0.86 / why_size))

    for idx, card in enumerate(cards):
        ry = top + idx * row_h
        if idx > 0:
            rule = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(body_left), Inches(ry), Inches(body_w), Inches(0.0104))
            rule.fill.solid()
            rule.fill.fore_color.rgb = COLOR_LINE
            rule.line.fill.background()

        meta = card.get("metadata") or {}
        title = clean_slide_text(str(card.get("title") or "")).strip()
        brand = clean_slide_text(str(meta.get("brand_label") or "")).strip() or (title.split("|", 1)[-1].strip() if "|" in title else title)
        if meta.get("is_collab") and "협업" not in brand:
            brand = f"{brand}\u2003협업"

        _box(rank_x, ry, rank_w, row_h, [(str(idx + 1), Pt(rank_size), True, COLOR_EMPHASIS if idx == 0 else COLOR_INK)])

        placed = False
        lp = card.get("local_path")
        if lp:
            placed = add_cover_image(
                slide, image_path=lp, box_left=thumb_x, box_top=ry + pad, box_width=thumb_w, box_height=thumb_h,
            )
        if not placed:
            placeholder = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE, Inches(thumb_x), Inches(ry + pad), Inches(thumb_w), Inches(thumb_h),
            )
            placeholder.fill.background()
            placeholder.line.color.rgb = COLOR_LINE
            placeholder.line.width = Pt(0.75)

        raw_ann = str(card.get("annotation_text") or "")
        summary = clean_slide_text(str(meta.get("content_summary") or ""))
        why_txt = clean_slide_text(str(meta.get("why_trending") or ""))
        if not summary and "흥행 요인:" in raw_ann:
            parts = raw_ann.split("흥행 요인:", 1)
            summary = clean_slide_text(parts[0])
            if not why_txt and len(parts) > 1:
                why_txt = clean_slide_text(parts[1])
        ann = summary or " ".join(clean_slide_text(raw_ann).split())

        runs: list[tuple[str, Any, bool, Any]] = [(smart_truncate(brand, 40) or "-", Pt(brand_size), True, COLOR_INK)]
        if ann:
            runs.append((smart_truncate(ann, cap_chars), Pt(cap_size), False, COLOR_INK_MUTED))
        if why_txt:
            runs.append((f"흥행 요인: {smart_truncate(why_txt, why_chars)}", Pt(why_size), True, COLOR_EMPHASIS))
        _box(text_x, ry + pad * 0.7, text_w, row_h - pad * 1.4, runs)

        metric = normalize_sns_metric(clean_slide_text(str(card.get("caption") or "")))
        _box(metric_x, ry, metric_w, row_h, [(metric or "-", Pt(metric_size), True, COLOR_INK)],
             wrap=False, align=PP_ALIGN.RIGHT)
