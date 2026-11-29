from __future__ import annotations

from pathlib import Path
import re
from typing import Any
from urllib.parse import urlparse

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.slide import Slide
from pptx.util import Inches, Pt

from app.models.collection import DataLabSeries
from app.models.factbook import SlideDraft
from app.models.project import Project
from app.services.deck_blueprint import clean_slide_text, polish_korean_ppt_style, smart_truncate
from app.services.ppt_renderer.chart_builder import (
    build_consumer_sentiment_chart,
    build_datalab_trend_chart,
    build_horizontal_bar_chart,
    build_marketing_heatmap_chart,
    build_positioning_map_chart,
    build_press_brand_chart,
    build_press_monthly_chart,
    build_price_discount_chart,
    build_share_of_search_chart,
)
from app.services.ppt_renderer.media_layout import add_contained_image, render_sns_top5_grid
from app.services.ppt_renderer.theme import (
    COLOR_BORDER,
    COLOR_BORDER_STRONG,
    COLOR_BLACK,
    COLOR_GREEN,
    COLOR_ORANGE,
    COLOR_RED,
    COLOR_SURFACE,
    COLOR_TEXT_MAIN,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_SUB,
    COLOR_WHITE,
    FONT_FAMILY,
    SECTION_BADGE_LABELS,
    SLIDE_HEIGHT,
    SLIDE_WIDTH,
    TYPO_ACTION_TITLE,
    TYPO_ACTION_TITLE_LONG,
    TYPO_BODY,
    TYPO_BREADCRUMB,
    TYPO_DISPLAY,
    TYPO_FOOTNOTE,
    TYPO_HEADCOPY,
    TYPO_KPI_VALUE,
    TYPO_LABEL,
    TYPO_PANEL_TITLE,
    TYPO_SECTION,
    TYPO_TABLE_CELL,
    TYPO_TABLE_HEADER,
)


def _format_url_label(url: str) -> str:
    try:
        host = urlparse(url).netloc.replace("www.", "")
        return f"{host} ↗" if host else "출처 링크 ↗"
    except Exception:
        return "출처 링크 ↗"


def _add_hyperlink_run(
    paragraph: Any,
    *,
    label: str,
    url: str,
    size: Any = TYPO_FOOTNOTE,
    color: RGBColor = COLOR_ORANGE,
    bold: bool = True,
) -> None:
    run = paragraph.add_run()
    run.text = label
    run.font.name = FONT_FAMILY
    run.font.size = size
    run.font.bold = bold
    run.font.underline = True
    run.font.color.rgb = color
    run.hyperlink.address = url


class SlideBuilder:
    """Renders Division 4 Black/White/Orange 16:9 Factbook slides with Pretendard >=9pt, icons, and hyperlinks."""

    def __init__(self, work_dir: Path) -> None:
        self.work_dir = work_dir
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.icon_dir = self.work_dir / "icons"
        self.icon_dir.mkdir(parents=True, exist_ok=True)

    def add_cover_slide(
        self,
        prs: Presentation,
        project: Project,
        total_body_slides: int,
        *,
        draft: SlideDraft | None = None,
    ) -> None:
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        bg = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), SLIDE_WIDTH, SLIDE_HEIGHT)
        bg.fill.solid()
        bg.fill.fore_color.rgb = COLOR_BLACK
        bg.line.fill.background()

        top_bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), SLIDE_WIDTH, Inches(0.06))
        top_bar.fill.solid()
        top_bar.fill.fore_color.rgb = COLOR_ORANGE
        top_bar.line.fill.background()

        accent = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.85), Inches(1.85), Inches(0.10), Inches(3.2))
        accent.fill.solid()
        accent.fill.fore_color.rgb = COLOR_ORANGE
        accent.line.fill.background()

        tb = slide.shapes.add_textbox(Inches(1.18), Inches(1.80), Inches(10.8), Inches(3.8))
        tf = tb.text_frame
        tf.word_wrap = True

        p0 = tf.paragraphs[0]
        p0.text = f"DIVISION 4  ·  FACTBOOK REPORT  |  {project.industry_category}"
        p0.font.name = FONT_FAMILY
        p0.font.size = TYPO_HEADCOPY
        p0.font.bold = True
        p0.font.color.rgb = COLOR_ORANGE

        cover_title = clean_slide_text(draft.title) if draft and draft.title else project.name
        cover_sub = (
            polish_korean_ppt_style(draft.headcopy)
            if draft and draft.headcopy
            else f"{project.brand_name} {project.product_name} 시장·경쟁·소비자 팩트북"
        )

        p1 = tf.add_paragraph()
        p1.space_before = Pt(16)
        p1.text = cover_title[:90]
        p1.font.name = FONT_FAMILY
        p1.font.size = TYPO_DISPLAY
        p1.font.bold = True
        p1.font.color.rgb = COLOR_WHITE

        p2 = tf.add_paragraph()
        p2.space_before = Pt(18)
        p2.text = cover_sub[:120]
        p2.font.name = FONT_FAMILY
        p2.font.size = Pt(17)
        p2.font.color.rgb = COLOR_WHITE

        p3 = tf.add_paragraph()
        p3.space_before = Pt(12)
        p3.text = f"조사 기간: {project.period_start} ~ {project.period_end}  |  총 {total_body_slides + 1}p"
        p3.font.name = FONT_FAMILY
        p3.font.size = Pt(12)
        p3.font.color.rgb = COLOR_TEXT_MUTED

    def build_content_slide(
        self,
        prs: Presentation,
        draft: SlideDraft,
        *,
        datalab_series: list[DataLabSeries],
        slide_number: int,
        total_slides: int = 0,
        project: Project | None = None,
    ) -> None:
        if draft.slide_type == "COVER" and project is not None:
            self.add_cover_slide(
                prs,
                project,
                total_body_slides=max(0, total_slides - 1),
                draft=draft,
            )
            return
        if draft.slide_type == "SECTION_DIVIDER":
            self._build_section_divider_slide(prs, draft, slide_number=slide_number, total_slides=total_slides)
            return
        if draft.slide_type == "INDEX":
            self._build_index_slide(prs, draft, slide_number=slide_number, total_slides=total_slides)
            return

        slide = prs.slides.add_slide(prs.slide_layouts[6])
        self._draw_chrome(slide, draft, slide_number, total_slides)
        self._draw_headcopy(slide, draft.headcopy)

        kpis = list(draft.kpi_cards_json or [])
        bullets = list(draft.bullets_json or [])
        sns_types = {"OWN_SNS_TOP5", "OWN_INSTAGRAM_TOP5", "OWN_YOUTUBE_TOP5", "COMPETITOR_SNS_TOP5"}
        is_sns_top5 = draft.slide_type in sns_types and bool(draft.visual_assets_json)
        is_asis_tobe = draft.slide_type == "CONCLUSION_ASIS_TOBE" and bool(draft.as_is_to_be_json)
        is_appendix = draft.slide_type == "APPENDIX_SOURCES"
        has_table = bool(draft.table_json)
        has_visual = bool(draft.visual_assets_json)
        is_table_only_with_bullets = (
            has_table and not has_visual and not is_sns_top5 and not is_asis_tobe and bool(bullets)
        )
        body_top = 1.26
        if kpis and not is_sns_top5:
            self._draw_kpi_strip(slide, kpis, top=1.24, height=0.86)
            body_top = 2.22

        show_insight_strip = bool(bullets) and has_visual and not is_sns_top5 and not is_table_only_with_bullets
        body_bottom = 5.44 if show_insight_strip else 6.84
        body_height = max(2.2, body_bottom - body_top)

        if is_sns_top5:
            insight_h = 1.32 if bullets else 0.0
            if bullets:
                self._draw_top_insight_band(slide, bullets, top=body_top, height=insight_h)
            grid_top = body_top + (insight_h + 0.16 if bullets else 0.0)
            render_sns_top5_grid(
                slide,
                visual_assets=list(draft.visual_assets_json),
                top=grid_top,
                height=max(2.6, 6.82 - grid_top),
                icon_dir=None,
            )
        elif is_asis_tobe:
            self._draw_asis_tobe(slide, draft.as_is_to_be_json or {}, top=body_top, height=6.84 - body_top)
        elif draft.slide_type == "CONSUMER_VOC_VOICES" and draft.table_json:
            self._draw_voc_quote_cards(slide, draft.table_json, top=body_top, height=body_height)
        elif draft.slide_type == "COMPETITOR_DETAIL" and draft.table_json and bullets:
            self._draw_competitor_detail_cards(slide, draft.table_json, left=0.55, top=body_top, width=7.55, height=body_height)
            self._draw_bullets_panel(slide, bullets, left=8.35, top=body_top, width=4.43, height=body_height)
            self._draw_baseline_rule(slide, left=0.55, top=body_top + body_height, width=7.55)
            self._draw_baseline_rule(slide, left=8.35, top=body_top + body_height, width=4.43)
        elif is_table_only_with_bullets and draft.table_json:
            self._draw_table(
                slide,
                draft.table_json,
                left=0.55,
                top=body_top,
                width=7.55,
                height=body_height,
                allow_hyperlinks=is_appendix,
            )
            self._draw_bullets_panel(slide, bullets, left=8.35, top=body_top, width=4.43, height=body_height)
            self._draw_baseline_rule(slide, left=0.55, top=body_top + body_height, width=7.55)
            self._draw_baseline_rule(slide, left=8.35, top=body_top + body_height, width=4.43)
        elif has_table or has_visual:
            self._draw_visual_and_table_body(
                slide,
                draft,
                datalab_series=datalab_series,
                top=body_top,
                height=body_height,
                allow_hyperlinks=is_appendix,
            )
        else:
            self._draw_bullets_panel(
                slide, bullets, left=0.55, top=body_top, width=12.23, height=6.84 - body_top
            )

        if show_insight_strip and not is_asis_tobe:
            self._draw_bottom_insight_strip(slide, bullets, top=5.54, height=1.30)

        self._draw_footnote(slide, draft.footnote or "")

    def _build_section_divider_slide(
        self, prs: Presentation, draft: SlideDraft, *, slide_number: int, total_slides: int
    ) -> None:
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        bg = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), SLIDE_WIDTH, SLIDE_HEIGHT)
        bg.fill.solid()
        bg.fill.fore_color.rgb = COLOR_BLACK
        bg.line.fill.background()

        top_edge = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), SLIDE_WIDTH, Inches(0.06))
        top_edge.fill.solid()
        top_edge.fill.fore_color.rgb = COLOR_ORANGE
        top_edge.line.fill.background()

        badge = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.85), Inches(0.75), Inches(2.6), Inches(0.36))
        badge.adjustments[0] = 0.14
        badge.fill.solid()
        badge.fill.fore_color.rgb = COLOR_ORANGE
        badge.line.fill.background()
        btf = badge.text_frame
        btf.vertical_anchor = MSO_ANCHOR.MIDDLE
        bp = btf.paragraphs[0]
        bp.text = SECTION_BADGE_LABELS.get(draft.section_code, draft.section_code)
        bp.font.name = FONT_FAMILY
        bp.font.size = TYPO_LABEL
        bp.font.bold = True
        bp.font.color.rgb = COLOR_WHITE

        num_box = slide.shapes.add_textbox(Inches(11.6), Inches(0.75), Inches(1.2), Inches(0.36))
        np = num_box.text_frame.paragraphs[0]
        np.text = f"{slide_number:02d} / {total_slides:02d}" if total_slides else f"{slide_number:02d}"
        np.font.name = FONT_FAMILY
        np.font.size = TYPO_FOOTNOTE
        np.font.bold = True
        np.font.color.rgb = COLOR_TEXT_MUTED

        stripe = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.85), Inches(1.45), Inches(0.10), Inches(2.25))
        stripe.fill.solid()
        stripe.fill.fore_color.rgb = COLOR_ORANGE
        stripe.line.fill.background()

        title_box = slide.shapes.add_textbox(Inches(1.18), Inches(1.42), Inches(11.3), Inches(2.4))
        ttf = title_box.text_frame
        ttf.word_wrap = True
        tp = ttf.paragraphs[0]
        tp.text = clean_slide_text(draft.title)[:80]
        tp.font.name = FONT_FAMILY
        tp.font.size = TYPO_SECTION
        tp.font.bold = True
        tp.font.color.rgb = COLOR_WHITE

        sp = ttf.add_paragraph()
        sp.space_before = Pt(14)
        sp.text = clean_slide_text(draft.headcopy)[:160]
        sp.font.name = FONT_FAMILY
        sp.font.size = TYPO_HEADCOPY
        sp.font.color.rgb = RGBColor(229, 229, 229)

        kpis = list(draft.kpi_cards_json or [])[:3]
        if kpis:
            card_w = (11.6 - 0.24 * (len(kpis) - 1)) / len(kpis)
            for idx, kpi in enumerate(kpis):
                cx = 0.85 + idx * (card_w + 0.24)
                card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(cx), Inches(4.15), Inches(card_w), Inches(1.15))
                card.adjustments[0] = 0.08
                card.fill.solid()
                card.fill.fore_color.rgb = RGBColor(28, 28, 28)
                card.line.color.rgb = RGBColor(64, 64, 64)
                ctf = card.text_frame
                ctf.word_wrap = True
                ctf.margin_left = Inches(0.16)
                cp1 = ctf.paragraphs[0]
                cp1.text = str(kpi.get("label") or "")[:24]
                cp1.font.name = FONT_FAMILY
                cp1.font.size = TYPO_LABEL
                cp1.font.color.rgb = RGBColor(163, 163, 163)
                cp2 = ctf.add_paragraph()
                cp2.text = str(kpi.get("value") or "-")[:22]
                cp2.font.name = FONT_FAMILY
                cp2.font.size = TYPO_KPI_VALUE
                cp2.font.bold = True
                cp2.font.color.rgb = COLOR_ORANGE if idx == 0 else COLOR_WHITE

        bullets = list(draft.bullets_json or [])[:3]
        if bullets:
            bx_box = slide.shapes.add_textbox(Inches(0.85), Inches(5.55), Inches(11.6), Inches(1.2))
            bt = bx_box.text_frame
            bt.word_wrap = True
            for idx, b in enumerate(bullets):
                p = bt.paragraphs[0] if idx == 0 else bt.add_paragraph()
                p.space_before = Pt(2 if idx > 0 else 0)
                p.text = f"• {clean_slide_text(str(b.get('claim') or ''))[:110]}"
                p.font.name = FONT_FAMILY
                p.font.size = TYPO_BODY
                p.font.color.rgb = RGBColor(212, 212, 212)

        fn_box = slide.shapes.add_textbox(Inches(0.85), Inches(6.95), Inches(11.6), Inches(0.36))
        fp = fn_box.text_frame.paragraphs[0]
        fp.text = clean_slide_text(draft.footnote or "PTKOREA Division 4 Factbook")[:150]
        fp.font.name = FONT_FAMILY
        fp.font.size = TYPO_FOOTNOTE
        fp.font.color.rgb = COLOR_TEXT_MUTED

    def _build_index_slide(
        self, prs: Presentation, draft: SlideDraft, *, slide_number: int, total_slides: int
    ) -> None:
        """Minimal 2-column editorial INDEX layout synchronized with Web Studio."""
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        top_edge = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), SLIDE_WIDTH, Inches(0.03))
        top_edge.fill.solid()
        top_edge.fill.fore_color.rgb = COLOR_ORANGE
        top_edge.line.fill.background()

        # Left minimal anchor column
        left_box = slide.shapes.add_textbox(Inches(0.65), Inches(0.75), Inches(3.2), Inches(2.6))
        ltf = left_box.text_frame
        ltf.word_wrap = True
        p_idx = ltf.paragraphs[0]
        p_idx.text = "INDEX"
        p_idx.font.name = FONT_FAMILY
        p_idx.font.size = Pt(38)
        p_idx.font.bold = True
        p_idx.font.color.rgb = COLOR_BLACK

        bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.68), Inches(1.52), Inches(0.55), Inches(0.05))
        bar.fill.solid()
        bar.fill.fore_color.rgb = COLOR_ORANGE
        bar.line.fill.background()

        sub_box = slide.shapes.add_textbox(Inches(0.65), Inches(1.78), Inches(3.2), Inches(1.4))
        stf = sub_box.text_frame
        stf.word_wrap = True
        sp1 = stf.paragraphs[0]
        sp1.text = clean_slide_text(draft.headcopy or f"총 {total_slides}페이지 구성")[:80]
        sp1.font.name = FONT_FAMILY
        sp1.font.size = Pt(12)
        sp1.font.bold = True
        sp1.font.color.rgb = COLOR_TEXT_SUB

        sp2 = stf.add_paragraph()
        sp2.space_before = Pt(6)
        sp2.text = f"{slide_number:02d} / {total_slides:02d}" if total_slides else "02"
        sp2.font.name = FONT_FAMILY
        sp2.font.size = TYPO_FOOTNOTE
        sp2.font.color.rgb = COLOR_TEXT_MUTED

        # Right clean list rows (horizontal hairline dividers only)
        rows = list((draft.table_json or {}).get("rows") or [])[:6]
        start_y = 0.85
        row_h = 0.92
        for idx, row in enumerate(rows):
            ry = start_y + idx * row_h
            part_code = str(row[0] if len(row) > 0 else f"PART {idx}").replace("PART ", "").zfill(2)
            part_title = str(row[1] if len(row) > 1 else "")
            cnt_txt = str(row[2] if len(row) > 2 else "")
            page_txt = str(row[3] if len(row) > 3 else "")

            num_tb = slide.shapes.add_textbox(Inches(4.30), Inches(ry + 0.14), Inches(0.70), Inches(0.45))
            np = num_tb.text_frame.paragraphs[0]
            np.text = part_code
            np.font.name = FONT_FAMILY
            np.font.size = Pt(15)
            np.font.bold = True
            np.font.color.rgb = COLOR_ORANGE

            title_tb = slide.shapes.add_textbox(Inches(5.05), Inches(ry + 0.14), Inches(5.35), Inches(0.45))
            tp = title_tb.text_frame.paragraphs[0]
            tp.text = smart_truncate(part_title, 44)
            tp.font.name = FONT_FAMILY
            tp.font.size = Pt(14)
            tp.font.bold = True
            tp.font.color.rgb = COLOR_TEXT_MAIN

            meta_tb = slide.shapes.add_textbox(Inches(10.45), Inches(ry + 0.14), Inches(2.25), Inches(0.45))
            mp = meta_tb.text_frame.paragraphs[0]
            mp.text = f"{page_txt}  ({cnt_txt})" if cnt_txt else page_txt
            mp.font.name = FONT_FAMILY
            mp.font.size = Pt(11)
            mp.font.bold = True
            mp.font.color.rgb = COLOR_TEXT_SUB

            line = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(4.30), Inches(ry + row_h - 0.08), Inches(8.40), Inches(0.015))
            line.fill.solid()
            line.fill.fore_color.rgb = COLOR_BORDER
            line.line.fill.background()

        self._draw_footnote(slide, draft.footnote or "")

    def _draw_chrome(
        self, slide: Slide, draft: SlideDraft, slide_number: int, total_slides: int
    ) -> None:
        top_edge = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), SLIDE_WIDTH, Inches(0.025))
        top_edge.fill.solid()
        top_edge.fill.fore_color.rgb = COLOR_ORANGE
        top_edge.line.fill.background()

        badge_text = "00. INDEX" if draft.slide_type == "INDEX" else SECTION_BADGE_LABELS.get(draft.section_code, draft.section_code)
        title_txt = clean_slide_text(draft.title)[:72]
        crumb_box = slide.shapes.add_textbox(Inches(0.55), Inches(0.13), Inches(11.15), Inches(0.26))
        ctf = crumb_box.text_frame
        ctf.word_wrap = False
        ctf.margin_left = Inches(0.0)
        ctf.margin_top = Inches(0.0)
        cp = ctf.paragraphs[0]

        r1 = cp.add_run()
        r1.text = badge_text
        r1.font.name = FONT_FAMILY
        r1.font.size = TYPO_BREADCRUMB
        r1.font.bold = True
        r1.font.color.rgb = COLOR_ORANGE

        r2 = cp.add_run()
        r2.text = f"   ·   {title_txt}"
        r2.font.name = FONT_FAMILY
        r2.font.size = TYPO_BREADCRUMB
        r2.font.bold = False
        r2.font.color.rgb = COLOR_TEXT_MUTED

        num_box = slide.shapes.add_textbox(Inches(11.75), Inches(0.13), Inches(1.03), Inches(0.26))
        ntf = num_box.text_frame
        ntf.margin_right = Inches(0.0)
        ntf.margin_top = Inches(0.0)
        np = ntf.paragraphs[0]
        np.text = f"{slide_number:02d} / {total_slides:02d}" if total_slides else f"{slide_number:02d}"
        np.font.name = FONT_FAMILY
        np.font.size = TYPO_FOOTNOTE
        np.font.bold = True
        np.font.color.rgb = COLOR_TEXT_MUTED

    def _draw_headcopy(self, slide: Slide, headcopy: str) -> None:
        cleaned = smart_truncate(polish_korean_ppt_style(headcopy), 130)
        tb = slide.shapes.add_textbox(Inches(0.55), Inches(0.38), Inches(12.23), Inches(0.72))
        tf = tb.text_frame
        tf.word_wrap = True
        tf.margin_left = Inches(0.0)
        tf.margin_right = Inches(0.0)
        tf.margin_top = Inches(0.0)
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        p = tf.paragraphs[0]
        p.text = cleaned
        p.font.name = FONT_FAMILY
        p.font.size = TYPO_ACTION_TITLE if len(cleaned) <= 44 else TYPO_ACTION_TITLE_LONG
        p.font.bold = True
        p.font.color.rgb = COLOR_TEXT_MAIN

        divider = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.55), Inches(1.14), Inches(12.23), Inches(0.012))
        divider.fill.solid()
        divider.fill.fore_color.rgb = COLOR_BORDER
        divider.line.fill.background()

    def _draw_kpi_strip(
        self, slide: Slide, kpis: list[dict[str, Any]], *, top: float, height: float
    ) -> None:
        items = kpis[:4]
        margin_x = 0.55
        gap = 0.24
        total_w = 12.23
        card_w = (total_w - gap * (len(items) - 1)) / len(items)

        for idx, kpi in enumerate(items):
            left = margin_x + idx * (card_w + gap)
            bg = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(left), Inches(top), Inches(card_w), Inches(height))
            bg.fill.solid()
            bg.fill.fore_color.rgb = COLOR_SURFACE
            bg.line.fill.background()

            accent = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(left), Inches(top), Inches(card_w), Inches(0.03))
            accent.fill.solid()
            accent.fill.fore_color.rgb = COLOR_ORANGE if idx == 0 else COLOR_BLACK
            accent.line.fill.background()

            tb = slide.shapes.add_textbox(Inches(left + 0.12), Inches(top + 0.06), Inches(card_w - 0.24), Inches(height - 0.08))
            tf = tb.text_frame
            tf.word_wrap = True
            tf.margin_left = Inches(0.0)
            tf.margin_top = Inches(0.0)

            p1 = tf.paragraphs[0]
            p1.text = str(kpi.get("label") or "")[:24]
            p1.font.name = FONT_FAMILY
            p1.font.size = TYPO_LABEL
            p1.font.bold = True
            p1.font.color.rgb = COLOR_TEXT_MUTED

            p2 = tf.add_paragraph()
            p2.space_before = Pt(2)
            p2.text = str(kpi.get("value") or "-")[:22]
            p2.font.name = FONT_FAMILY
            p2.font.size = TYPO_KPI_VALUE
            p2.font.bold = True
            p2.font.color.rgb = COLOR_ORANGE if idx == 0 else COLOR_TEXT_MAIN

            sub_parts = [str(kpi.get("delta") or ""), str(kpi.get("basis") or "")]
            sub = " · ".join(s for s in sub_parts if s)
            if sub:
                p3 = tf.add_paragraph()
                p3.space_before = Pt(2)
                p3.text = sub[:34]
                p3.font.name = FONT_FAMILY
                p3.font.size = Pt(10)
                delta_str = str(kpi.get("delta") or "").strip()
                if delta_str.startswith("+"):
                    p3.font.color.rgb = COLOR_GREEN
                elif delta_str.startswith("-"):
                    p3.font.color.rgb = COLOR_RED
                else:
                    p3.font.color.rgb = COLOR_TEXT_SUB

    def _draw_visual_and_table_body(
        self,
        slide: Slide,
        draft: SlideDraft,
        *,
        datalab_series: list[DataLabSeries],
        top: float,
        height: float,
        allow_hyperlinks: bool = False,
    ) -> None:
        chart_path = self._resolve_chart(draft, datalab_series=datalab_series)
        has_table = bool(draft.table_json and (draft.table_json.get("rows") or []))

        if chart_path and chart_path.exists() and has_table:
            left_w = 5.85
            right_left = 6.56
            right_w = 6.22
            self._place_chart_frame(slide, chart_path, left=0.55, top=top, width=left_w, height=height)
            self._draw_table(
                slide,
                draft.table_json or {},
                left=right_left,
                top=top,
                width=right_w,
                height=height,
                allow_hyperlinks=allow_hyperlinks,
            )
            self._draw_baseline_rule(slide, left=0.55, top=top + height, width=left_w)
            self._draw_baseline_rule(slide, left=right_left, top=top + height, width=right_w)
        elif chart_path and chart_path.exists():
            self._place_chart_frame(slide, chart_path, left=0.55, top=top, width=12.23, height=height)
        elif has_table:
            self._draw_table(
                slide,
                draft.table_json or {},
                left=0.55,
                top=top,
                width=12.23,
                height=height,
                allow_hyperlinks=allow_hyperlinks,
            )
        else:
            self._draw_bullets_panel(slide, list(draft.bullets_json or []), left=0.55, top=top, width=12.23, height=height)

    def _resolve_chart(
        self, draft: SlideDraft, *, datalab_series: list[DataLabSeries]
    ) -> Path | None:
        search_series = [s for s in datalab_series if s.metric_type == "SEARCH_TREND"]
        shopping_series = [s for s in datalab_series if s.metric_type == "SHOPPING_INSIGHT"]
        assets = list(draft.visual_assets_json or [])
        if not assets:
            return None
        first = assets[0]
        asset_type = first.get("asset_type")
        meta = first.get("metadata") or {}
        sid = str(draft.id or f"s{draft.slide_order}")[:8]
        if asset_type == "DATALAB_TREND_CHART" and search_series:
            return build_datalab_trend_chart(
                series_list=search_series,
                output_path=self.work_dir / f"trend_{sid}.png",
                title=str(first.get("title") or "검색 관심도 추이"),
            )
        if asset_type == "DATALAB_SOS_BAR" and search_series:
            return build_share_of_search_chart(
                series_list=search_series,
                shopping_series=shopping_series,
                output_path=self.work_dir / f"sos_{sid}.png",
                title=str(first.get("title") or "경쟁군 검색(SoS) vs 쇼핑 관심 점유율 (%)"),
            )
        if asset_type == "HORIZONTAL_BAR_CHART":
            items = list(meta.get("items") or [])
            if items:
                return build_horizontal_bar_chart(
                    items=items,
                    unit=str(meta.get("unit") or ""),
                    title=str(first.get("title") or "주요 정량 비교"),
                    output_path=self.work_dir / f"hbar_{sid}.png",
                )
            return None
        if asset_type == "PRICE_DISCOUNT_BAR":
            items = list(meta.get("items") or [])
            if items:
                return build_price_discount_chart(
                    items=items,
                    unit=str(meta.get("unit") or "만원"),
                    title=str(first.get("title") or "라인업 정가 vs 할인가 비교"),
                    output_path=self.work_dir / f"price_{sid}.png",
                )
            return None
        if asset_type == "PRESS_MONTHLY_BAR":
            items = list(meta.get("items") or [])
            if items:
                return build_press_monthly_chart(
                    items=items,
                    title=str(first.get("title") or "월별 언론 보도 추이"),
                    output_path=self.work_dir / f"press_m_{sid}.png",
                )
            return None
        if asset_type == "PRESS_BRAND_BAR":
            items = list(meta.get("items") or [])
            if items:
                return build_press_brand_chart(
                    items=items,
                    title=str(first.get("title") or "브랜드별 언론 보도량 비교"),
                    output_path=self.work_dir / f"press_b_{sid}.png",
                )
            return None
        if asset_type == "MARKETING_HEATMAP":
            brands = list(meta.get("brands") or [])
            rows = list(meta.get("rows") or [])
            if brands and rows:
                return build_marketing_heatmap_chart(
                    brands=brands,
                    rows=rows,
                    title=str(first.get("title") or "마케팅 활동 6분류 강도 히트맵"),
                    output_path=self.work_dir / f"hm_{sid}.png",
                )
            return None
        if asset_type == "CONSUMER_KBF_CHART":
            return build_consumer_sentiment_chart(
                positive=int(meta.get("positive", 1)),
                negative=int(meta.get("negative", 0)),
                neutral=int(meta.get("neutral", 1)),
                output_path=self.work_dir / f"voc_{sid}.png",
            )
        if asset_type == "POSITIONING_MAP_2X2":
            points = list(meta.get("points") or [])
            if points:
                return build_positioning_map_chart(
                    points=points,
                    title=str(first.get("title") or "검색 점유율 × 성장률 2x2 포지셔닝 맵"),
                    output_path=self.work_dir / f"pos_{sid}.png",
                )
            return None
        if first.get("local_path"):
            return Path(str(first["local_path"]))
        return None

    @staticmethod
    def _place_chart_frame(
        slide: Slide, chart_path: Path, *, left: float, top: float, width: float, height: float
    ) -> None:
        add_contained_image(
            slide,
            image_path=chart_path,
            box_left=left,
            box_top=top,
            box_width=width,
            box_height=height,
        )

    @staticmethod
    def _compute_proportional_col_widths(
        headers: list[str], rows: list[list[Any]], total_width: float
    ) -> list[float]:
        n_cols = len(headers)
        if n_cols <= 1:
            return [total_width]
        weights: list[float] = []
        for c_idx in range(n_cols):
            hdr_len = len(clean_slide_text(str(headers[c_idx]))) * 1.45
            cell_lens = [
                min(len(clean_slide_text(str(r[c_idx]))), 44)
                for r in rows
                if isinstance(r, list) and c_idx < len(r)
            ]
            # Weighted toward header + median/max short label so Korean column labels never wrap mid-word
            sample_len = max(cell_lens) if cell_lens else 6
            w = max(8.0, hdr_len, sample_len * 0.85)
            weights.append(w)

        min_col_w = min(total_width * 0.14, 1.35 if n_cols <= 4 else 1.10)
        total_weight = sum(weights) or float(n_cols)
        widths = [max(min_col_w, total_width * (w / total_weight)) for w in weights]
        scale = total_width / sum(widths)
        return [w * scale for w in widths]

    def _draw_table(
        self,
        slide: Slide,
        table_data: dict[str, Any],
        *,
        left: float,
        top: float,
        width: float,
        height: float,
        allow_hyperlinks: bool = False,
    ) -> None:
        headers = list(table_data.get("headers") or [])
        rows = list(table_data.get("rows") or [])[:8]
        if not headers or not rows:
            return
        # Drop redundant trailing '출처' column if all non-empty rows share the exact same value
        if not allow_hyperlinks and len(headers) >= 3 and headers[-1].strip() in {"출처", "출처/근거", "참고 출처"}:
            col_vals = [
                str(r[-1]).strip()
                for r in rows
                if isinstance(r, list) and len(r) == len(headers) and str(r[-1]).strip() not in {"", "-"}
            ]
            if len(set(col_vals)) <= 1:
                headers = headers[:-1]
                rows = [r[:-1] if isinstance(r, list) else r for r in rows]

        n_rows = len(rows) + 1
        n_cols = len(headers)
        effective_h = min(height, max(1.9, n_rows * 0.68))
        shape = slide.shapes.add_table(n_rows, n_cols, Inches(left), Inches(top), Inches(width), Inches(effective_h))
        tbl = shape.table
        col_widths = self._compute_proportional_col_widths(headers, rows, width)
        for c_idx, col_w in enumerate(col_widths):
            tbl.columns[c_idx].width = Inches(col_w)

        hdr_sz = Pt(12) if len(rows) <= 4 and n_cols <= 4 else TYPO_TABLE_HEADER
        if len(rows) <= 4 and n_cols <= 4:
            cell_sz = Pt(12.5)
        elif len(rows) <= 6 and n_cols <= 4:
            cell_sz = TYPO_TABLE_CELL
        else:
            cell_sz = Pt(10)
        max_cell_chars = 78 if n_cols <= 3 else (52 if n_cols == 4 else 40)

        for c_idx, h in enumerate(headers):
            cell = tbl.cell(0, c_idx)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = Inches(0.10)
            cell.margin_right = Inches(0.10)
            cell.margin_top = Inches(0.07)
            cell.margin_bottom = Inches(0.07)
            cell.fill.solid()
            cell.fill.fore_color.rgb = COLOR_BLACK if allow_hyperlinks else COLOR_SURFACE
            p = cell.text_frame.paragraphs[0]
            p.text = smart_truncate(str(h), 26)
            p.font.name = FONT_FAMILY
            p.font.size = hdr_sz
            p.font.bold = True
            p.font.color.rgb = COLOR_WHITE if allow_hyperlinks else COLOR_TEXT_MAIN

        pct_token_re = re.compile(r"(\(?[+-]?\d+(?:\.\d+)?%\)?)")
        for r_idx, row in enumerate(rows, start=1):
            for c_idx in range(n_cols):
                raw_val = str(row[c_idx]).strip() if c_idx < len(row) else "-"
                cell = tbl.cell(r_idx, c_idx)
                cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                cell.margin_left = Inches(0.10)
                cell.margin_right = Inches(0.10)
                cell.margin_top = Inches(0.07)
                cell.margin_bottom = Inches(0.07)
                cell.fill.solid()
                cell.fill.fore_color.rgb = COLOR_WHITE if r_idx % 2 == 1 else COLOR_SURFACE
                p = cell.text_frame.paragraphs[0]
                if raw_val.startswith("http://") or raw_val.startswith("https://"):
                    if allow_hyperlinks:
                        p.text = ""
                        _add_hyperlink_run(
                            p,
                            label=_format_url_label(raw_val),
                            url=raw_val,
                            size=cell_sz,
                            color=COLOR_ORANGE,
                            bold=True,
                        )
                    else:
                        p.text = _format_url_label(raw_val).replace(" ↗", "")
                        p.font.name = FONT_FAMILY
                        p.font.size = cell_sz
                        p.font.color.rgb = COLOR_TEXT_SUB
                else:
                    disp_txt = smart_truncate(raw_val, max_cell_chars)
                    parts = pct_token_re.split(disp_txt) if c_idx > 0 and "%" in disp_txt else [disp_txt]
                    if len(parts) > 1:
                        p.text = ""
                        is_price_ctx = any(u in disp_txt for u in ("만", "원", "→", "/"))
                        for seg in parts:
                            if not seg:
                                continue
                            run = p.add_run()
                            run.text = seg
                            run.font.name = FONT_FAMILY
                            run.font.size = cell_sz
                            if pct_token_re.fullmatch(seg):
                                run.font.bold = True
                                if "+" in seg:
                                    run.font.color.rgb = COLOR_GREEN
                                elif is_price_ctx or "(" in seg:
                                    run.font.color.rgb = COLOR_ORANGE
                                elif "-" in seg:
                                    run.font.color.rgb = COLOR_RED
                                else:
                                    run.font.color.rgb = COLOR_TEXT_MAIN
                            else:
                                run.font.bold = any(u in seg for u in ("만", "억", "원"))
                                run.font.color.rgb = COLOR_TEXT_MAIN if run.font.bold else COLOR_TEXT_SUB
                    else:
                        p.text = disp_txt
                        p.font.name = FONT_FAMILY
                        p.font.size = cell_sz
                        p.font.bold = c_idx == 0
                        p.font.color.rgb = COLOR_TEXT_MAIN if c_idx == 0 else COLOR_TEXT_SUB

    def _draw_bullets_panel(
        self,
        slide: Slide,
        bullets: list[dict[str, Any]],
        *,
        left: float,
        top: float,
        width: float,
        height: float,
    ) -> None:
        top_rule = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(left), Inches(top), Inches(width), Inches(0.025))
        top_rule.fill.solid()
        top_rule.fill.fore_color.rgb = COLOR_BLACK
        top_rule.line.fill.background()

        hdr_tb = slide.shapes.add_textbox(Inches(left), Inches(top + 0.06), Inches(width), Inches(0.24))
        htf = hdr_tb.text_frame
        htf.margin_left = Inches(0.0)
        htf.margin_top = Inches(0.0)
        hp = htf.paragraphs[0]
        hp.text = "핵심 인사이트"
        hp.font.name = FONT_FAMILY
        hp.font.size = TYPO_LABEL
        hp.font.bold = True
        hp.font.color.rgb = COLOR_ORANGE

        items = bullets[:4]
        if not items:
            return
        is_full_width = width >= 8.0
        claim_sz = Pt(13.5) if is_full_width else TYPO_BODY
        quote_sz = Pt(10.5) if is_full_width else Pt(10)
        list_top = top + 0.36
        row_h = max(0.75, (height - 0.38) / len(items))
        for idx, b in enumerate(items):
            ry = list_top + idx * row_h
            claim_txt = smart_truncate(polish_korean_ppt_style(str(b.get("claim") or "")), 120)
            tb = slide.shapes.add_textbox(Inches(left), Inches(ry), Inches(width), Inches(row_h - 0.06))
            tf = tb.text_frame
            tf.word_wrap = True
            tf.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf.margin_left = Inches(0.0)
            tf.margin_right = Inches(0.04)
            tf.margin_top = Inches(0.02)

            p = tf.paragraphs[0]
            r_num = p.add_run()
            r_num.text = f"{idx + 1:02d}  "
            r_num.font.name = FONT_FAMILY
            r_num.font.size = Pt(12) if is_full_width else TYPO_LABEL
            r_num.font.bold = True
            r_num.font.color.rgb = COLOR_ORANGE

            r_claim = p.add_run()
            r_claim.text = claim_txt
            r_claim.font.name = FONT_FAMILY
            r_claim.font.size = claim_sz
            r_claim.font.bold = True
            r_claim.font.color.rgb = COLOR_TEXT_MAIN

            quote = smart_truncate(clean_slide_text(str(b.get("evidence_quote") or "")), 72)
            if quote and quote not in claim_txt:
                qp = tf.add_paragraph()
                qp.space_before = Pt(4)
                qp.text = quote
                qp.font.name = FONT_FAMILY
                qp.font.size = quote_sz
                qp.font.color.rgb = COLOR_TEXT_SUB

            if idx < len(items) - 1:
                sep = slide.shapes.add_shape(
                    MSO_SHAPE.RECTANGLE,
                    Inches(left),
                    Inches(ry + row_h - 0.04),
                    Inches(width),
                    Inches(0.01),
                )
                sep.fill.solid()
                sep.fill.fore_color.rgb = COLOR_BORDER
                sep.line.fill.background()

    def _draw_top_insight_band(
        self, slide: Slide, bullets: list[dict[str, Any]], *, top: float, height: float
    ) -> None:
        """Render Viral/Pattern Insights at the top hero position for SNS TOP 5 slides."""
        items = bullets[:3]
        if not items:
            return
        col_gap = 0.24
        col_w = (12.23 - col_gap * max(0, len(items) - 1)) / len(items)
        for idx, b in enumerate(items):
            cx = 0.55 + idx * (col_w + col_gap)
            bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(cx), Inches(top), Inches(col_w), Inches(0.025))
            bar.fill.solid()
            bar.fill.fore_color.rgb = COLOR_ORANGE if idx == 0 else COLOR_BLACK
            bar.line.fill.background()

            box = slide.shapes.add_textbox(Inches(cx), Inches(top + 0.08), Inches(col_w), Inches(height - 0.08))
            tf = box.text_frame
            tf.word_wrap = True
            tf.margin_left = Inches(0.0)
            tf.margin_right = Inches(0.04)
            tf.margin_top = Inches(0.0)
            p = tf.paragraphs[0]
            r_num = p.add_run()
            r_num.text = f"{idx + 1:02d}  "
            r_num.font.name = FONT_FAMILY
            r_num.font.size = Pt(11)
            r_num.font.bold = True
            r_num.font.color.rgb = COLOR_ORANGE

            r_txt = p.add_run()
            r_txt.text = smart_truncate(polish_korean_ppt_style(str(b.get("claim") or "")), 84)
            r_txt.font.name = FONT_FAMILY
            r_txt.font.size = Pt(11.5)
            r_txt.font.bold = True
            r_txt.font.color.rgb = COLOR_TEXT_MAIN

    def _draw_bottom_insight_strip(
        self, slide: Slide, bullets: list[dict[str, Any]], *, top: float, height: float
    ) -> None:
        """Clean borderless bottom 3-column insight summary without web boxes or inline hyperlinks."""
        items = bullets[:3]
        if not items:
            return
        top_line = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.55), Inches(top), Inches(12.23), Inches(0.012))
        top_line.fill.solid()
        top_line.fill.fore_color.rgb = COLOR_BORDER
        top_line.line.fill.background()

        lbl_box = slide.shapes.add_textbox(Inches(0.55), Inches(top + 0.10), Inches(0.92), Inches(height - 0.14))
        ltf = lbl_box.text_frame
        ltf.word_wrap = True
        ltf.margin_left = Inches(0.0)
        ltf.margin_top = Inches(0.0)
        lp = ltf.paragraphs[0]
        lp.text = "핵심\n인사이트"
        lp.font.name = FONT_FAMILY
        lp.font.size = TYPO_LABEL
        lp.font.bold = True
        lp.font.color.rgb = COLOR_ORANGE

        col_start = 1.56
        col_total = 11.22
        col_gap = 0.24 if len(items) > 1 else 0.0
        col_w = (col_total - col_gap * max(0, len(items) - 1)) / len(items)

        for idx, b in enumerate(items):
            cx = col_start + idx * (col_w + col_gap)
            box = slide.shapes.add_textbox(Inches(cx), Inches(top + 0.08), Inches(col_w), Inches(height - 0.12))
            tf = box.text_frame
            tf.word_wrap = True
            tf.margin_left = Inches(0.0)
            tf.margin_top = Inches(0.0)
            p = tf.paragraphs[0]
            claim = smart_truncate(polish_korean_ppt_style(str(b.get("claim") or "")), 92)
            p.text = f"{idx + 1}. {claim}"
            p.font.name = FONT_FAMILY
            p.font.size = Pt(10.5)
            p.font.bold = True
            p.font.color.rgb = COLOR_TEXT_MAIN

            quote = smart_truncate(clean_slide_text(str(b.get("evidence_quote") or "")), 44)
            if quote and quote not in claim:
                qp = tf.add_paragraph()
                qp.space_before = Pt(3)
                qp.text = quote
                qp.font.name = FONT_FAMILY
                qp.font.size = TYPO_FOOTNOTE
                qp.font.color.rgb = COLOR_TEXT_SUB

    def _draw_asis_tobe(
        self, slide: Slide, data: dict[str, Any], *, top: float, height: float
    ) -> None:
        columns = [
            ("AS-IS (현재 진단)", list(data.get("as_is_points") or []), COLOR_TEXT_SUB),
            ("KEY ISSUE (핵심 과제)", list(data.get("key_issues") or []), COLOR_ORANGE),
            ("TO-BE (전략 방향)", list(data.get("to_be_directions") or []), COLOR_BLACK),
        ]
        margin_x = 0.55
        gap = 0.34
        col_w = (12.23 - gap * 2) / 3.0

        for idx, (col_title, items, accent_color) in enumerate(columns):
            left = margin_x + idx * (col_w + gap)
            bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(left), Inches(top), Inches(col_w), Inches(0.05))
            bar.fill.solid()
            bar.fill.fore_color.rgb = accent_color
            bar.line.fill.background()

            hdr_tb = slide.shapes.add_textbox(Inches(left), Inches(top + 0.12), Inches(col_w), Inches(0.36))
            htf = hdr_tb.text_frame
            htf.margin_left = Inches(0.0)
            htf.margin_top = Inches(0.0)
            hp = htf.paragraphs[0]
            hp.text = col_title
            hp.font.name = FONT_FAMILY
            hp.font.size = Pt(14)
            hp.font.bold = True
            hp.font.color.rgb = accent_color if idx == 1 else COLOR_TEXT_MAIN

            tb = slide.shapes.add_textbox(Inches(left), Inches(top + 0.58), Inches(col_w), Inches(height - 0.68))
            tf = tb.text_frame
            tf.word_wrap = True
            tf.margin_left = Inches(0.0)
            tf.margin_top = Inches(0.0)
            for j, text in enumerate(items[:3]):
                p = tf.paragraphs[0] if j == 0 else tf.add_paragraph()
                p.space_before = Pt(0 if j == 0 else 16)
                p.text = f"{j+1}. {smart_truncate(polish_korean_ppt_style(str(text)), 110)}"
                p.font.name = FONT_FAMILY
                p.font.size = Pt(13)
                p.font.bold = idx == 2
                p.font.color.rgb = COLOR_TEXT_MAIN

            if idx < 2:
                div = slide.shapes.add_shape(
                    MSO_SHAPE.RECTANGLE,
                    Inches(left + col_w + gap / 2.0),
                    Inches(top + 0.10),
                    Inches(0.012),
                    Inches(height - 0.25),
                )
                div.fill.solid()
                div.fill.fore_color.rgb = COLOR_BORDER
                div.line.fill.background()

    @staticmethod
    def _draw_baseline_rule(slide: Slide, left: float, top: float, width: float) -> None:
        rule = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(left),
            Inches(top),
            Inches(width),
            Inches(0.014),
        )
        rule.fill.solid()
        rule.fill.fore_color.rgb = COLOR_BORDER
        rule.line.fill.background()

    @staticmethod
    def _draw_voc_quote_cards(
        slide: Slide,
        table_json: dict[str, Any] | None,
        top: float,
        height: float,
    ) -> None:
        headers = list((table_json or {}).get("headers") or [])
        rows = list((table_json or {}).get("rows") or [])
        if not rows:
            return

        pos_quotes: list[tuple[str, str]] = []
        neg_quotes: list[tuple[str, str]] = []
        col_indices = {str(h): idx for idx, h in enumerate(headers)}
        sent_idx = next((idx for h, idx in col_indices.items() if "감성" in h or "긍/부정" in h or "유형" in h), -1)
        src_idx = next((idx for h, idx in col_indices.items() if "채널" in h or "출처" in h or "키워드" in h), 0)
        quote_idx = next((idx for h, idx in col_indices.items() if "발화" in h or "내용" in h or "요약" in h or "코멘트" in h), -1)

        for row in rows:
            if not isinstance(row, list) or not row:
                continue
            sentiment = clean_slide_text(str(row[sent_idx])) if 0 <= sent_idx < len(row) else ""
            source = clean_slide_text(str(row[src_idx])) if 0 <= src_idx < len(row) else ""
            if 0 <= quote_idx < len(row):
                quote = clean_slide_text(str(row[quote_idx]))
            else:
                quote = " · ".join(clean_slide_text(str(c)) for c in row if clean_slide_text(str(c)))
            if not quote or quote == "-":
                continue
            target_list = neg_quotes if any(tok in sentiment for tok in ("부정", "불만", "우려", "이슈", "-")) else pos_quotes
            target_list.append((source or "소비자 반응", polish_korean_ppt_style(quote)))

        if not pos_quotes and not neg_quotes:
            return

        col_w = 5.95
        gap = 0.33
        columns = [
            ("긍정 소비자 반응 (Positive VOC)", COLOR_GREEN, RGBColor(0xF2, 0xFB, 0xF6), pos_quotes[:4], 0.55),
            ("부정·개선 요구 반응 (Negative VOC)", COLOR_RED, RGBColor(0xFD, 0xF3, 0xF3), neg_quotes[:4], 0.55 + col_w + gap),
        ]

        header_h = 0.38
        for label, accent, tint, items, col_left in columns:
            bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(col_left), Inches(top), Inches(col_w), Inches(header_h))
            bar.fill.solid()
            bar.fill.fore_color.rgb = tint
            bar.line.color.rgb = accent
            bar.line.width = Pt(1)
            tf = bar.text_frame
            tf.vertical_anchor = MSO_ANCHOR.MIDDLE
            p = tf.paragraphs[0]
            p.text = f"  {label} ({len(items)}건)"
            p.font.name = FONT_FAMILY
            p.font.size = TYPO_PANEL_TITLE
            p.font.bold = True
            p.font.color.rgb = accent

            if not items:
                empty_box = slide.shapes.add_shape(
                    MSO_SHAPE.ROUNDED_RECTANGLE,
                    Inches(col_left),
                    Inches(top + header_h + 0.12),
                    Inches(col_w),
                    Inches(max(0.8, height - header_h - 0.18)),
                )
                empty_box.adjustments[0] = 0.04
                empty_box.fill.solid()
                empty_box.fill.fore_color.rgb = COLOR_SURFACE
                empty_box.line.color.rgb = COLOR_BORDER
                etf = empty_box.text_frame
                etf.vertical_anchor = MSO_ANCHOR.MIDDLE
                ep = etf.paragraphs[0]
                ep.alignment = PP_ALIGN.CENTER
                ep.text = "수집 표본 내 해당 발화 없음"
                ep.font.name = FONT_FAMILY
                ep.font.size = TYPO_BODY
                ep.font.color.rgb = COLOR_TEXT_MUTED
                continue

            card_gap = 0.10
            avail_h = max(1.0, height - header_h - 0.14)
            card_h = min(0.95, (avail_h - card_gap * (len(items) - 1)) / len(items))
            for idx, (src, quote_text) in enumerate(items):
                cy = top + header_h + 0.12 + idx * (card_h + card_gap)
                card = slide.shapes.add_shape(
                    MSO_SHAPE.ROUNDED_RECTANGLE,
                    Inches(col_left),
                    Inches(cy),
                    Inches(col_w),
                    Inches(card_h),
                )
                card.adjustments[0] = 0.04
                card.fill.solid()
                card.fill.fore_color.rgb = COLOR_WHITE
                card.line.color.rgb = COLOR_BORDER
                card.line.width = Pt(0.75)

                accent_bar = slide.shapes.add_shape(
                    MSO_SHAPE.RECTANGLE,
                    Inches(col_left + 0.08),
                    Inches(cy + 0.10),
                    Inches(0.05),
                    Inches(max(0.25, card_h - 0.20)),
                )
                accent_bar.fill.solid()
                accent_bar.fill.fore_color.rgb = accent
                accent_bar.line.fill.background()

                tb = slide.shapes.add_textbox(
                    Inches(col_left + 0.22),
                    Inches(cy + 0.06),
                    Inches(col_w - 0.34),
                    Inches(card_h - 0.12),
                )
                ctf = tb.text_frame
                ctf.word_wrap = True
                ctf.margin_left = Inches(0.02)
                ctf.margin_right = Inches(0.02)
                ctf.margin_top = Inches(0.02)
                ctf.margin_bottom = Inches(0.02)
                p1 = ctf.paragraphs[0]
                p1.text = smart_truncate(src, 42)
                p1.font.name = FONT_FAMILY
                p1.font.size = TYPO_LABEL
                p1.font.bold = True
                p1.font.color.rgb = accent
                p2 = ctf.add_paragraph()
                p2.space_before = Pt(2)
                p2.text = f'"{smart_truncate(quote_text, 92)}"'
                p2.font.name = FONT_FAMILY
                p2.font.size = TYPO_BODY
                p2.font.color.rgb = COLOR_TEXT_MAIN

    @staticmethod
    def _draw_competitor_detail_cards(
        slide: Slide,
        table_json: dict[str, Any] | None,
        left: float,
        top: float,
        width: float,
        height: float,
    ) -> None:
        headers = list((table_json or {}).get("headers") or [])
        rows = list((table_json or {}).get("rows") or [])
        if not rows:
            return

        shown_rows = rows[:6]
        cols = 2 if len(shown_rows) >= 4 else 1
        col_gap = 0.18 if cols == 2 else 0.0
        row_gap = 0.12
        card_w = (width - col_gap * (cols - 1)) / cols
        num_row_slots = (len(shown_rows) + cols - 1) // cols
        card_h = min(1.55, max(0.85, (height - row_gap * max(0, num_row_slots - 1)) / max(1, num_row_slots)))

        for idx, row in enumerate(shown_rows):
            if not isinstance(row, list) or not row:
                continue
            r_idx = idx // cols
            c_idx = idx % cols
            cx = left + c_idx * (card_w + col_gap)
            cy = top + r_idx * (card_h + row_gap)

            card = slide.shapes.add_shape(
                MSO_SHAPE.ROUNDED_RECTANGLE,
                Inches(cx),
                Inches(cy),
                Inches(card_w),
                Inches(card_h),
            )
            card.adjustments[0] = 0.04
            card.fill.solid()
            card.fill.fore_color.rgb = COLOR_SURFACE if idx == 0 else COLOR_WHITE
            card.line.color.rgb = COLOR_ORANGE if idx == 0 else COLOR_BORDER
            card.line.width = Pt(1.25 if idx == 0 else 0.75)

            tb = slide.shapes.add_textbox(
                Inches(cx + 0.14),
                Inches(cy + 0.08),
                Inches(card_w - 0.28),
                Inches(card_h - 0.16),
            )
            tf = tb.text_frame
            tf.word_wrap = True
            tf.margin_left = Inches(0.02)
            tf.margin_right = Inches(0.02)
            tf.margin_top = Inches(0.02)
            tf.margin_bottom = Inches(0.02)

            title_txt = clean_slide_text(str(row[0])) if row else "-"
            p_head = tf.paragraphs[0]
            p_head.text = smart_truncate(title_txt, 38)
            p_head.font.name = FONT_FAMILY
            p_head.font.size = TYPO_PANEL_TITLE
            p_head.font.bold = True
            p_head.font.color.rgb = COLOR_ORANGE if idx == 0 else COLOR_BLACK

            detail_pairs: list[str] = []
            for h_idx in range(1, min(len(headers), len(row))):
                val = clean_slide_text(str(row[h_idx]))
                if val and val != "-":
                    hdr = clean_slide_text(str(headers[h_idx]))
                    detail_pairs.append(f"{hdr}: {val}")
            for line_txt in detail_pairs[:3]:
                p_item = tf.add_paragraph()
                p_item.space_before = Pt(3)
                p_item.text = f"• {smart_truncate(polish_korean_ppt_style(line_txt), 58)}"
                p_item.font.name = FONT_FAMILY
                p_item.font.size = TYPO_TABLE_CELL
                p_item.font.color.rgb = COLOR_TEXT_SUB

    @staticmethod
    def _draw_footnote(slide: Slide, footnote: str) -> None:
        if not footnote:
            return
        tb = slide.shapes.add_textbox(Inches(0.55), Inches(6.92), Inches(12.23), Inches(0.38))
        tf = tb.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.text = clean_slide_text(footnote)[:160]
        p.font.name = FONT_FAMILY
        p.font.size = TYPO_FOOTNOTE
        p.font.color.rgb = COLOR_TEXT_MUTED
