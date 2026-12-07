from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PIL import Image
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR
from pptx.slide import Slide
from pptx.util import Inches, Pt

from app.services.deck_blueprint import clean_slide_text, smart_truncate
from app.services.ppt_renderer.theme import (
    COLOR_LINE,
    COLOR_EMPHASIS,
    COLOR_INK,
    COLOR_INK_SUBTLE,
    COLOR_INK_MUTED,
    FONT_FAMILY,
    TYPO_FOOTNOTE,
)


def text_pt_width(text: str, size_pt: float) -> float:
    """글자 폭 어림값(pt): 한글·한자는 글자 크기만큼, 그 밖은 0.56배 (slide_builders 와 같은 식)."""
    width = 0.0
    for ch in str(text or ""):
        width += size_pt if ("\uac00" <= ch <= "\ud7af" or "\u3130" <= ch <= "\u318f" or "\u4e00" <= ch <= "\u9fff") else size_pt * 0.56
    return width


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
    """SNS TOP 5 열 (#105): 머리·이미지·지표·설명을 열마다 같은 높이의 고정 행에 둬 가로로 맞춘다.

    색 선은 쓰지 않는다. 1위는 'TOP 1' 글자색(강조)으로만 구분한다.
    """
    del icon_dir  # Intentionally unused: content slides omit web channel icons per executive design
    cards = visual_assets[:5]
    if not cards:
        return
    margin_x = 0.55
    gap = 0.24
    total_w = 13.333 - (margin_x * 2)
    card_w = (total_w - gap * (len(cards) - 1)) / len(cards)

    # 설명 줄 높이는 가장 긴 설명이 차지하는 줄 수만큼, 이미지는 남는 높이를 다 쓴다 (빈 띠 없음)
    head_h = 0.34
    metric_h = 0.28
    usable_w = card_w * 72.0 * 0.86
    note_lines = max(
        [math.ceil(text_pt_width(smart_truncate(clean_slide_text(str(c.get("annotation_text") or "")), 44), 10) / usable_w)
         for c in cards if str(c.get("annotation_text") or "").strip()] or [0]
    )
    note_h = note_lines * 10 * 1.3 / 72.0 + (0.04 if note_lines else 0.0)
    img_top = top + head_h
    img_h = max(1.65, height - head_h - 0.10 - metric_h - note_h)
    metric_top = img_top + img_h + 0.10
    note_top = metric_top + metric_h

    def _box(left: float, tp: float, h: float, text: str, size: Any, bold: bool, color: Any, wrap: bool = True) -> None:
        tb = slide.shapes.add_textbox(Inches(left), Inches(tp), Inches(card_w), Inches(h))
        tf = tb.text_frame
        tf.word_wrap = wrap
        tf.vertical_anchor = MSO_ANCHOR.TOP
        tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = Inches(0.0)
        para = tf.paragraphs[0]
        para.text = text
        para.font.name = FONT_FAMILY
        para.font.size = size
        para.font.bold = bold
        para.font.color.rgb = color

    for idx, card in enumerate(cards):
        left = margin_x + idx * (card_w + gap)

        meta = card.get("metadata") or {}
        rank_title = clean_slide_text(str(card.get("title") or f"TOP {idx + 1}")).strip()
        if meta.get("is_collab"):
            rank_title = f"{rank_title} · 협업"
        # 머리: 'TOP n | 브랜드 · 협업' 한 줄 (같은 기준선)
        _box(left, top, head_h, smart_truncate(rank_title, 22), Pt(11), True,
             COLOR_EMPHASIS if idx == 0 else COLOR_INK, wrap=False)

        placed = False
        lp = card.get("local_path")
        if lp:
            placed = add_cover_image(
                slide, image_path=lp, box_left=left, box_top=img_top, box_width=card_w, box_height=img_h,
            )
        if not placed:
            placeholder = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE, Inches(left), Inches(img_top), Inches(card_w), Inches(img_h),
            )
            placeholder.fill.background()
            placeholder.line.color.rgb = COLOR_LINE
            placeholder.line.width = Pt(0.75)
            ptf = placeholder.text_frame
            ptf.word_wrap = True
            pp = ptf.paragraphs[0]
            pp.text = "썸네일 미제공"
            pp.font.name = FONT_FAMILY
            pp.font.size = TYPO_FOOTNOTE
            pp.font.color.rgb = COLOR_INK_SUBTLE

        # 지표 줄·설명 줄은 열마다 같은 y (고정 행)
        metric = clean_slide_text(str(card.get("caption") or "")).strip()
        _box(left, metric_top, metric_h, smart_truncate(metric, 38), Pt(10.5), True, COLOR_INK, wrap=False)
        ann = clean_slide_text(str(card.get("annotation_text") or "")).strip()
        if ann:
            _box(left, note_top, note_h, smart_truncate(ann, 44), Pt(10), False, COLOR_INK_MUTED)
