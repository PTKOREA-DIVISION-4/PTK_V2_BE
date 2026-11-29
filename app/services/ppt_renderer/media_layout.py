from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR
from pptx.slide import Slide
from pptx.util import Inches, Pt

from app.services.deck_blueprint import clean_slide_text, smart_truncate
from app.services.ppt_renderer.theme import (
    COLOR_BORDER,
    COLOR_BORDER_STRONG,
    COLOR_ORANGE,
    COLOR_SURFACE,
    COLOR_TEXT_MAIN,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_SUB,
    FONT_FAMILY,
    TYPO_FOOTNOTE,
    TYPO_LABEL,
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


def render_sns_top5_grid(
    slide: Slide,
    *,
    visual_assets: list[dict[str, Any]],
    top: float = 2.82,
    height: float = 3.96,
    icon_dir: Path | None = None,
) -> None:
    """Renders up to 5 clean editorial SNS proof columns without web card borders, icons, or inline links."""
    del icon_dir  # Intentionally unused: content slides omit web channel icons per executive design
    cards = visual_assets[:5]
    if not cards:
        return
    margin_x = 0.55
    gap = 0.20
    total_w = 13.333 - (margin_x * 2)
    card_w = (total_w - gap * (len(cards) - 1)) / len(cards)

    for idx, card in enumerate(cards):
        left = margin_x + idx * (card_w + gap)
        top_rule = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(left),
            Inches(top),
            Inches(card_w),
            Inches(0.035),
        )
        top_rule.fill.solid()
        top_rule.fill.fore_color.rgb = COLOR_ORANGE if idx == 0 else COLOR_BORDER_STRONG
        top_rule.line.fill.background()

        meta = card.get("metadata") or {}
        rank_title = clean_slide_text(str(card.get("title") or f"TOP {idx + 1}"))
        if meta.get("is_collab"):
            rank_title = f"{rank_title} · 협업"

        rank_tb = slide.shapes.add_textbox(
            Inches(left),
            Inches(top + 0.06),
            Inches(card_w),
            Inches(0.24),
        )
        rtf = rank_tb.text_frame
        rtf.word_wrap = False
        rtf.margin_left = Inches(0.0)
        rtf.margin_top = Inches(0.0)
        rp = rtf.paragraphs[0]
        rp.text = smart_truncate(rank_title, 22)
        rp.font.name = FONT_FAMILY
        rp.font.size = TYPO_LABEL
        rp.font.bold = True
        rp.font.color.rgb = COLOR_ORANGE if idx == 0 else COLOR_TEXT_MAIN

        img_top = top + 0.34
        img_h = max(1.30, height * 0.54)
        placed = False
        lp = card.get("local_path")
        if lp:
            placed = add_contained_image(
                slide,
                image_path=lp,
                box_left=left,
                box_top=img_top,
                box_width=card_w,
                box_height=img_h,
            )
        if not placed:
            placeholder = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE,
                Inches(left),
                Inches(img_top),
                Inches(card_w),
                Inches(img_h),
            )
            placeholder.fill.solid()
            placeholder.fill.fore_color.rgb = COLOR_SURFACE
            placeholder.line.color.rgb = COLOR_BORDER
            placeholder.line.width = Pt(0.5)
            ptf = placeholder.text_frame
            ptf.word_wrap = True
            pp = ptf.paragraphs[0]
            pp.text = "썸네일 미제공"
            pp.font.name = FONT_FAMILY
            pp.font.size = TYPO_FOOTNOTE
            pp.font.color.rgb = COLOR_TEXT_MUTED

        cap_top = img_top + img_h + 0.08
        cap_h = max(0.55, (top + height) - cap_top - 0.02)
        cap_box = slide.shapes.add_textbox(
            Inches(left),
            Inches(cap_top),
            Inches(card_w),
            Inches(cap_h),
        )
        ctf = cap_box.text_frame
        ctf.word_wrap = True
        ctf.margin_left = Inches(0.0)
        ctf.margin_right = Inches(0.02)
        ctf.margin_top = Inches(0.0)
        cp1 = ctf.paragraphs[0]
        cp1.text = smart_truncate(str(card.get("caption") or ""), 38)
        cp1.font.name = FONT_FAMILY
        cp1.font.size = TYPO_FOOTNOTE
        cp1.font.bold = True
        cp1.font.color.rgb = COLOR_TEXT_MAIN

        ann = clean_slide_text(str(card.get("annotation_text") or ""))
        if ann:
            cp2 = ctf.add_paragraph()
            cp2.space_before = Pt(3)
            cp2.text = smart_truncate(ann, 44)
            cp2.font.name = FONT_FAMILY
            cp2.font.size = TYPO_FOOTNOTE
            cp2.font.color.rgb = COLOR_TEXT_SUB
