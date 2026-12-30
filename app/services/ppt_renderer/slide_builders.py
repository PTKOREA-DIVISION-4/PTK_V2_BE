from __future__ import annotations

import math
from pathlib import Path
import re
from typing import Any
from urllib.parse import unquote, urlparse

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
from app.services.localization import localize_system_tokens
from app.services.text_cleanup import normalize_sns_metric
from app.services.ppt_renderer.chart_builder import (
    build_consumer_sentiment_chart,
    build_datalab_trend_chart,
    build_decoupling_dual_chart,
    build_horizontal_bar_chart,
    build_market_size_series_chart,
    build_marketing_heatmap_chart,
    build_positioning_map_chart,
    build_press_brand_chart,
    build_press_brand_topic_chart,
    build_press_monthly_chart,
    build_price_discount_chart,
    build_share_of_search_chart,
)
from app.services.ppt_renderer.channel_icons import CHANNEL_SPECS, normalize_channel_key, render_channel_icon
from app.services.ppt_renderer.media_layout import add_contained_image, render_sns_top5_grid
from app.services.slide_pagination import APPENDIX_ROWS_PER_PAGE, MAX_TABLE_ROWS
from app.services.ppt_renderer.theme import (
    COLOR_LINE,
    LINE_PT,
    RULE_IN,
    COLOR_INK,
    COLOR_EMPHASIS,
    COLOR_NEGATIVE,
    COLOR_SURFACE,
    COLOR_INK_SUBTLE,
    COLOR_INK_MUTED,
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
    TYPO_INSIGHT,
    TYPO_KPI_VALUE,
    TYPO_LABEL,
    TYPO_PANEL_TITLE,
    TYPO_SECTION,
    TYPO_TABLE_CELL,
    TYPO_TABLE_HEADER,
)

_HEADCOPY_RULE_TOP = 1.14  # _draw_headcopy 의 제목 아래 구분선 위치


def _hrule(slide: Slide, left: Any, top: Any, width: Any) -> None:
    """1px 회색 가로 구분선 (카드 상자 대신 묶음·항목을 나누는 유일한 장치, #105)."""
    # 제목 아래 구분선(1.14in) 바로 밑이면 선이 두 줄로 겹쳐 보이므로 긋지 않는다
    if int(top) < int(Inches(_HEADCOPY_RULE_TOP + 0.26)):
        return
    rule = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, left, top, width, Inches(RULE_IN))
    rule.fill.solid()
    rule.fill.fore_color.rgb = COLOR_LINE
    rule.line.fill.background()


def _rule_at(slide: Slide, left: float, top: float, width: float) -> None:
    """인치 좌표로 1px 회색 가로선."""
    _hrule(slide, Inches(left), Inches(top), Inches(width))


def _text_block(
    slide: Slide,
    left: float,
    top: float,
    width: float,
    height: float,
    paras: list[tuple[Any, ...]],
    *,
    anchor: Any = MSO_ANCHOR.TOP,
) -> Any:
    """여백 0 글상자 — 글자가 구분선 왼쪽 끝에서 시작한다.

    paras: (글자, 크기pt, 굵게, 색[, 앞 여백pt[, 정렬]])
    """
    box = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = box.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = Inches(0.0)
    for i, spec in enumerate(paras):
        text, size, bold, color = spec[:4]
        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        para.text = str(text)
        para.font.name = FONT_FAMILY
        para.font.size = Pt(size)
        para.font.bold = bold
        para.font.color.rgb = color
        if len(spec) > 4 and spec[4]:
            para.space_before = Pt(spec[4])
        if len(spec) > 5 and spec[5] is not None:
            para.alignment = spec[5]
    return box


def _uncard(slide: Slide, shape: Any, *, rule: bool = True) -> None:
    """카드 상자를 걷어낸다 (#105).

    채움·테두리를 지우고, rule 이면 상자 위쪽에 1px 회색 구분선만 남긴다.
    글자가 없는 상자는 도형을 아예 지우고, 글자가 있으면 투명한 글상자로 남긴다
    (안쪽 여백 0 이라 글자가 구분선 왼쪽 끝과 맞는다).
    """
    if rule:
        _hrule(slide, shape.left, shape.top, shape.width)
    if shape.has_text_frame and shape.text_frame.text.strip():
        shape.fill.background()
        shape.line.fill.background()
        tf = shape.text_frame
        tf.margin_left = Inches(0.0)
        tf.margin_right = Inches(0.0)
        for para in tf.paragraphs:
            # 도형 글자는 기본이 가운데 정렬(algn="ctr")이라, 상자가 없어지면 떠 보인다 → 왼쪽 정렬
            para.alignment = PP_ALIGN.LEFT
            if para.runs:
                para.runs[0].text = para.runs[0].text.lstrip()
        return
    el = shape._element
    el.getparent().remove(el)


def short_url_label(url: str, max_len: int = 46) -> str:
    """긴 URL 을 '도메인/경로 앞부분…' 으로 줄인 표시용 글자 (실제 링크는 전체 URL 을 건다)."""
    try:
        parsed = urlparse(url)
    except Exception:
        return "출처 링크"
    host = parsed.netloc.removeprefix("www.")
    if not host:
        return "출처 링크"
    path = unquote(parsed.path).rstrip("/")
    label = host + path
    if len(label) <= max_len:
        return label
    segs = [p for p in path.split("/") if p]
    tail = segs[-1] if segs else ""
    room = max_len - len(host) - 3
    if room <= 4:
        return host
    if tail and len(tail) + 2 <= room:
        head = path[: room - len(tail) - 2].rstrip("/")
        return f"{host}{head}/…/{tail}" if head else f"{host}/…/{tail}"
    return f"{host}{path[:room]}…"


def _format_url_label(url: str) -> str:
    label = short_url_label(url)
    return f"{label} ↗"


def _add_hyperlink_run(
    paragraph: Any,
    *,
    label: str,
    url: str,
    size: Any = TYPO_FOOTNOTE,
    color: RGBColor = COLOR_INK_MUTED,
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


_ALIGN_MAP = {
    "left": PP_ALIGN.LEFT,
    "center": PP_ALIGN.CENTER,
    "right": PP_ALIGN.RIGHT,
}


_SPEC_SPLIT_RE = re.compile(r"\s+/\s+|\n|;|\s\|\s")


def split_spec_points(text: str) -> list[str]:
    """Split a product spec cell ('A / B / C') into at most 3 trimmed points."""
    parts = [p.strip(" ·-•") for p in _SPEC_SPLIT_RE.split(text or "")]
    return [p for p in parts if p][:3]


def showcase_item_for_row(items: list[dict[str, Any]], name: str, index: int) -> dict[str, Any]:
    """PRODUCT_SHOWCASE 항목을 제품명(공백 무시)으로 찾고, 없으면 같은 행 번호(row)의 항목을 쓴다 (이름이 편집돼도 유지)."""
    key = re.sub(r"\s+", "", name or "").lower()
    valid = [it for it in items if isinstance(it, dict)]
    for it in valid:
        if key and re.sub(r"\s+", "", str(it.get("name") or "")).lower() == key:
            return it
    return next((it for it in valid if it.get("row") == index), {})


_RATIO_RE = re.compile(r"([\d,.]+)\s*배")


def channel_view_metrics(row: list[Any]) -> dict[str, Any]:
    """1-4 표 행의 [3]평균 조회 [4]팔로워 대비 [5]집계 기준을 카드용으로 정리 ('-'·'확인 못 함'이면 빈 값)."""

    def cell(i: int) -> str:
        v = clean_slide_text(str(row[i])).strip() if len(row) > i else ""
        return "" if v in ("", "-", "확인 못 함") else v

    avg_text, ratio_cell, basis = cell(3), cell(4), cell(5)
    ratio = None
    hit = _RATIO_RE.search(ratio_cell)
    if hit:
        try:
            ratio = float(hit.group(1).replace(",", ""))
        except ValueError:
            ratio = None
    return {
        "avg": bool(avg_text),
        "avg_text": avg_text,
        "ratio": ratio,
        "ratio_text": ratio_cell if ratio else "",
        "basis": basis,
    }


def _case_board_has_content(asset: dict[str, Any]) -> bool:
    meta = asset.get("metadata") or {}
    return bool(
        [f for f in (meta.get("frames") or []) if isinstance(f, dict)]
        or [p for p in (meta.get("execution_points") or []) if str(p).strip()]
        or [b for b in (meta.get("voc_bubbles") or []) if isinstance(b, dict)]
    )


def _extract_slide_style_map(raw_assets: list[Any]) -> dict[str, dict[str, Any]]:
    for ast in raw_assets:
        if isinstance(ast, dict) and ast.get("asset_type") == "SLIDE_STYLE":
            meta = ast.get("metadata") or {}
            styles = meta.get("styles")
            if isinstance(styles, dict):
                return {str(k): dict(v) for k, v in styles.items() if isinstance(v, dict)}
    return {}


def _parse_hex_rgb(hex_val: Any) -> RGBColor | None:
    if not isinstance(hex_val, str):
        return None
    s = hex_val.strip().lstrip("#")
    if len(s) == 6 and all(c in "0123456789abcdefABCDEF" for c in s):
        return RGBColor.from_string(s.upper())
    return None


def _apply_style_to_paragraph(
    paragraph: Any,
    style: dict[str, Any] | None,
    *,
    apply_runs: bool = True,
) -> None:
    if not style:
        return
    align = _ALIGN_MAP.get(str(style.get("align") or "").lower())
    if align is not None:
        paragraph.alignment = align
    targets = list(paragraph.runs) if (apply_runs and paragraph.runs) else [paragraph]
    raw_size = style.get("fontSize")
    pt_size = (
        max(9.0, min(42.0, round(float(raw_size) * 0.85, 1)))
        if isinstance(raw_size, (int, float))
        else None
    )
    rgb = _parse_hex_rgb(style.get("color"))
    for t in targets:
        if pt_size is not None:
            t.font.size = Pt(pt_size)
        if "bold" in style and isinstance(style["bold"], bool):
            t.font.bold = style["bold"]
        if "italic" in style and isinstance(style["italic"], bool):
            t.font.italic = style["italic"]
        if "underline" in style and isinstance(style["underline"], bool):
            t.font.underline = style["underline"]
        if rgb is not None:
            t.font.color.rgb = rgb



def text_pt_width(text: str, size_pt: float) -> float:
    """글자 폭 어림값(pt): 한글·한자는 글자 크기만큼, 그 밖은 0.56배."""
    width = 0.0
    for ch in str(text or ""):
        width += size_pt if ("\uac00" <= ch <= "\ud7af" or "\u3130" <= ch <= "\u318f" or "\u4e00" <= ch <= "\u9fff") else size_pt * 0.56
    return width

def fit_font_pt(
    paras: list[tuple[str, float, float]],
    width_in: float,
    height_in: float,
    *,
    max_pt: float = 16.0,
    min_pt: float = 9.5,
    step: float = 0.5,
    line_spacing: float = 1.28,
) -> float:
    """글상자를 채우는 가장 큰 글자 크기(pt). 넘치지 않는 선에서만 키운다 (#105).

    paras: (글자, 기준 대비 배율, 앞 여백 배율). 줄바꿈 수는 text_pt_width 어림으로 센다.
    """
    usable_w = max(0.3, width_in) * 72.0 * 0.86  # 영문 대문자·굵은 글자는 어림보다 넓다
    usable_h = max(0.1, height_in) * 72.0
    size = max_pt
    while size > min_pt:
        total = 0.0
        for text, scale, gap in paras:
            fs = size * scale
            lines = max(1, math.ceil(text_pt_width(text, fs) / usable_w))
            total += lines * fs * line_spacing + gap * size
        if total <= usable_h:
            return size
        size -= step
    return min_pt


_EMPTY_CELL_RE = re.compile(r"^(확인 못 함|확인못함|데이터 찾지 못함|데이터 못 찾음|수집 없음|미확인|N/A|없음|—)$", re.IGNORECASE)


def display_cell_text(value: Any) -> str:
    """장표 칸에 값이 없으면 안내 문구 대신 '-' 하나만 쓴다 (예전 덱의 '확인 못 함' 등 포함)."""
    text = clean_slide_text(str(value or "")).strip()
    return "-" if not text or _EMPTY_CELL_RE.match(text) else text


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
        bg.fill.fore_color.rgb = COLOR_INK
        bg.line.fill.background()



        tb = slide.shapes.add_textbox(Inches(1.18), Inches(1.80), Inches(10.8), Inches(3.8))
        tf = tb.text_frame
        tf.word_wrap = True

        p0 = tf.paragraphs[0]
        p0.text = project.industry_category or ""
        p0.font.name = FONT_FAMILY
        p0.font.size = TYPO_HEADCOPY
        p0.font.bold = True
        p0.font.color.rgb = COLOR_EMPHASIS

        cover_title = clean_slide_text(draft.title) if draft and draft.title else project.name
        cover_sub = (
            polish_korean_ppt_style(draft.headcopy)
            if draft and draft.headcopy
            else f"{project.brand_name} {project.product_name} 시장, 경쟁, 소비자 팩트북"
        )

        p1 = tf.add_paragraph()
        p1.space_before = Pt(16)
        p1.text = cover_title
        p1.font.name = FONT_FAMILY
        p1.font.size = TYPO_DISPLAY
        p1.font.bold = True
        p1.font.color.rgb = COLOR_WHITE

        p2 = tf.add_paragraph()
        p2.space_before = Pt(18)
        p2.text = cover_sub
        p2.font.name = FONT_FAMILY
        p2.font.size = Pt(17)
        p2.font.color.rgb = COLOR_WHITE

        p3 = tf.add_paragraph()
        p3.space_before = Pt(12)
        p3.text = f"조사 기간: {project.period_start} ~ {project.period_end}"
        p3.font.name = FONT_FAMILY
        p3.font.size = Pt(12)
        p3.font.color.rgb = COLOR_INK_SUBTLE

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
        raw_assets = list(draft.visual_assets_json or [])
        style_map = _extract_slide_style_map(raw_assets)
        self._draw_chrome(slide, draft, slide_number, total_slides, title_style=style_map.get("title"))
        self._draw_headcopy(slide, draft.headcopy, style=style_map.get("headcopy"))

        kpis = list(draft.kpi_cards_json or [])
        bullets = list(draft.bullets_json or [])
        reading_guide = ""
        for ast in raw_assets:
            if not isinstance(ast, dict):
                continue
            rg = str((ast.get("metadata") or {}).get("reading_guide") or "").strip()
            if rg:
                reading_guide = rg
                break
            if ast.get("asset_type") == "READING_GUIDE" and ast.get("caption"):
                reading_guide = str(ast["caption"]).strip()
                break
        visual_assets = [
            ast for ast in raw_assets
            if isinstance(ast, dict)
            and ast.get("asset_type") not in {
                "READING_GUIDE",
                "SLIDE_STYLE",
                "EVIDENCE_INDEX",
                "MARKETING_BRAND_EVIDENCE",
                "TREND_REFERENCE_GALLERY",
                "TREND_CASE_DETAIL",
            }
        ]

        sns_types = {
            "OWN_SNS_TOP5",
            "OWN_INSTAGRAM_TOP5",
            "OWN_YOUTUBE_TOP5",
            "COMPETITOR_SNS_TOP5",
            "OWN_SNS_BREAKOUT",
            "COMPETITOR_SNS_BREAKOUT",
            "KEYWORD_SNS_TRENDS",
        }
        is_sns_top5 = (draft.slide_type in sns_types and bool(visual_assets)) or (
            draft.slide_type == "OWN_CREATOR_COLLABS"
            and any(a.get("asset_type") == "SNS_TOP5_CARD" for a in visual_assets)
        )
        is_asis_tobe = draft.slide_type == "CONCLUSION_ASIS_TOBE" and bool(draft.as_is_to_be_json)
        is_appendix = draft.slide_type == "APPENDIX_SOURCES"
        is_data_gap = draft.slide_type == "DATA_GAP"
        has_table = bool(draft.table_json)
        has_visual = bool(visual_assets)
        body_top = 1.26
        if kpis and not is_sns_top5:
            kpi_h = self._kpi_strip_height(kpis)
            self._draw_kpi_strip(slide, kpis, top=1.24, height=kpi_h)
            body_top = 1.24 + kpi_h + 0.12
        if reading_guide and not is_sns_top5 and not is_asis_tobe:
            self._draw_reading_guide_bar(slide, reading_guide, top=body_top)
            body_top += 0.40

        # 표·시각 자료가 없으면 본문이 곧 bullet 목록이므로, 같은 문장을 하단 띠에 다시 쓰지 않는다.
        body_is_bullets = not has_table and not has_visual and not is_sns_top5 and not is_asis_tobe
        show_insight_strip = (
            bool(bullets)
            and not is_sns_top5
            and not is_asis_tobe
            and not is_appendix
            and not is_data_gap
            and not body_is_bullets
        )
        # 핵심 발견 띠는 각주 바로 위에 붙이고, 높이는 글자 양만큼만 쓴다 → 본문이 남는 공간을 가져간다 (#105)
        strip_h = self._bottom_strip_height(bullets) if show_insight_strip else 0.0
        strip_top = 6.84 - strip_h
        body_bottom = (strip_top - 0.10) if show_insight_strip else 6.84
        body_height = max(2.0, body_bottom - body_top)

        hashtag_asset = next(
            (a for a in visual_assets if a.get("asset_type") == "HASHTAG_3WAY_COMPARISON"),
            None,
        )
        screen_asset = next(
            (a for a in visual_assets if a.get("asset_type") == "SCREEN_ANNOTATED"),
            None,
        )
        case_asset = next(
            (
                a for a in visual_assets
                if a.get("asset_type") == "CASE_STUDY_BOARD" and _case_board_has_content(a)
            ),
            None,
        )

        if is_sns_top5:
            insight_h = self._top_band_height(bullets) if bullets else 0.0
            if bullets:
                self._draw_top_insight_band(slide, bullets, top=body_top, height=insight_h)
            grid_top = body_top + (insight_h + 0.20 if bullets else 0.0)
            render_sns_top5_grid(
                slide,
                visual_assets=visual_assets,
                top=grid_top,
                height=max(2.6, 6.82 - grid_top),
                icon_dir=None,
            )
        elif is_asis_tobe:
            self._draw_asis_tobe(slide, draft.as_is_to_be_json or {}, top=body_top, height=6.84 - body_top)
        elif draft.slide_type == "OWN_NEW_PRODUCTS" and draft.table_json:
            showcase = next(
                (a for a in (draft.visual_assets_json or []) if a.get("asset_type") == "PRODUCT_SHOWCASE"), None
            )
            self._draw_product_showcase_cards(
                slide, draft.table_json, top=body_top, height=body_height,
                showcase_items=list(((showcase or {}).get("metadata") or {}).get("items") or []),
            )
        elif draft.slide_type == "OWN_CHANNELS" and draft.table_json:
            self._draw_channel_cards(slide, draft.table_json, top=body_top, height=body_height)
        elif draft.slide_type == "CONSUMER_TARGET" and draft.table_json:
            self._draw_scenario_cards(slide, draft.table_json, top=body_top, height=body_height)
        elif screen_asset is not None:
            self._draw_screen_annotated(slide, screen_asset, top=body_top, height=body_height)
        elif case_asset is not None:
            self._draw_case_study_board(slide, case_asset, top=body_top, height=body_height)
        elif hashtag_asset is not None:
            h_data = dict((hashtag_asset.get("metadata") or {}).get("hashtag_3way") or {})
            self._draw_hashtag_3way_board(slide, h_data, top=body_top, height=body_height)
        elif draft.slide_type == "CONSUMER_VOC_VOICES" and draft.table_json:
            self._draw_voc_quote_cards(slide, draft.table_json, top=body_top, height=body_height)
        elif draft.slide_type == "CONSUMER_BRAND_COMPARE" and draft.table_json:
            sent_chart = self._resolve_chart(draft, datalab_series=datalab_series)
            if sent_chart and sent_chart.exists():
                self._place_chart_frame(slide, sent_chart, left=0.55, top=body_top, width=4.65, height=body_height)
                self._draw_brand_voc_cards(slide, draft.table_json, left=5.38, top=body_top, width=7.40, height=body_height, own_brand=project.brand_name if project else "")
                self._draw_baseline_rule(slide, left=0.55, top=body_top + body_height, width=4.65)
                self._draw_baseline_rule(slide, left=5.38, top=body_top + body_height, width=7.40)
            else:
                self._draw_brand_voc_cards(slide, draft.table_json, left=0.55, top=body_top, width=12.23, height=body_height, own_brand=project.brand_name if project else "")
        elif draft.slide_type == "COMPETITOR_DETAIL" and draft.table_json:
            self._draw_competitor_detail_cards(slide, draft.table_json, left=0.55, top=body_top, width=12.23, height=body_height)
        elif draft.slide_type in ("TREND_BENCHMARK_CASE_DETAIL", "AWARD_CASE_DETAIL") and draft.table_json:
            self._draw_trend_case_detail(slide, draft, top=body_top, height=body_height)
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
                slide, bullets, left=0.55, top=body_top, width=12.23, height=body_height
            )

        if show_insight_strip:
            self._draw_bottom_insight_strip(slide, bullets, top=strip_top, height=strip_h, style_map=style_map)

        self._draw_footnote(slide, draft.footnote or "", style=style_map.get("footnote"))

    def _build_section_divider_slide(
        self, prs: Presentation, draft: SlideDraft, *, slide_number: int, total_slides: int
    ) -> None:
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        style_map = _extract_slide_style_map(list(draft.visual_assets_json or []))

        bg = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), SLIDE_WIDTH, SLIDE_HEIGHT)
        bg.fill.solid()
        bg.fill.fore_color.rgb = COLOR_INK
        bg.line.fill.background()


        num_box = slide.shapes.add_textbox(Inches(11.6), Inches(0.68), Inches(1.2), Inches(0.36))
        np = num_box.text_frame.paragraphs[0]
        np.text = f"{slide_number:02d} / {total_slides:02d}" if total_slides else f"{slide_number:02d}"
        np.font.name = FONT_FAMILY
        np.font.size = TYPO_FOOTNOTE
        np.font.bold = True
        np.font.color.rgb = COLOR_INK_SUBTLE


        label_box = slide.shapes.add_textbox(Inches(1.18), Inches(2.12), Inches(11.3), Inches(0.42))
        ltf = label_box.text_frame
        ltf.margin_left = Inches(0.0)
        lp = ltf.paragraphs[0]
        lp.text = SECTION_BADGE_LABELS.get(draft.section_code, draft.section_code)
        lp.font.name = FONT_FAMILY
        lp.font.size = Pt(13)
        lp.font.bold = True
        lp.font.color.rgb = COLOR_EMPHASIS

        title_box = slide.shapes.add_textbox(Inches(1.18), Inches(2.58), Inches(11.3), Inches(2.2))
        ttf = title_box.text_frame
        ttf.word_wrap = True
        ttf.margin_left = Inches(0.0)
        tp = ttf.paragraphs[0]
        tp.text = clean_slide_text(draft.title)
        tp.font.name = FONT_FAMILY
        tp.font.size = TYPO_SECTION
        tp.font.bold = True
        tp.font.color.rgb = COLOR_WHITE
        _apply_style_to_paragraph(tp, style_map.get("title"), apply_runs=False)

        sp = ttf.add_paragraph()
        sp.space_before = Pt(14)
        sp.text = clean_slide_text(draft.headcopy)
        sp.font.name = FONT_FAMILY
        sp.font.size = TYPO_HEADCOPY
        sp.font.color.rgb = RGBColor(229, 229, 229)
        _apply_style_to_paragraph(sp, style_map.get("headcopy"), apply_runs=False)

        fn_box = slide.shapes.add_textbox(Inches(0.85), Inches(6.95), Inches(11.6), Inches(0.36))
        fp = fn_box.text_frame.paragraphs[0]
        fp.text = clean_slide_text(draft.footnote or "PTKOREA")
        fp.font.name = FONT_FAMILY
        fp.font.size = TYPO_FOOTNOTE
        fp.font.color.rgb = COLOR_INK_SUBTLE
        _apply_style_to_paragraph(fp, style_map.get("footnote"), apply_runs=False)

    def _build_index_slide(
        self, prs: Presentation, draft: SlideDraft, *, slide_number: int, total_slides: int
    ) -> None:
        """Minimal 2-column editorial INDEX layout synchronized with Web Studio."""
        slide = prs.slides.add_slide(prs.slide_layouts[6])

        # Left minimal anchor column
        left_box = slide.shapes.add_textbox(Inches(0.65), Inches(0.75), Inches(3.2), Inches(2.6))
        ltf = left_box.text_frame
        ltf.word_wrap = True
        p_idx = ltf.paragraphs[0]
        p_idx.text = "목차"
        p_idx.font.name = FONT_FAMILY
        p_idx.font.size = Pt(38)
        p_idx.font.bold = True
        p_idx.font.color.rgb = COLOR_INK


        sub_box = slide.shapes.add_textbox(Inches(0.65), Inches(1.78), Inches(3.2), Inches(1.4))
        stf = sub_box.text_frame
        stf.word_wrap = True
        sp1 = stf.paragraphs[0]
        sp1.text = clean_slide_text(draft.headcopy or f"총 {total_slides}페이지 구성")
        sp1.font.name = FONT_FAMILY
        sp1.font.size = Pt(12)
        sp1.font.bold = True
        sp1.font.color.rgb = COLOR_INK_MUTED

        sp2 = stf.add_paragraph()
        sp2.space_before = Pt(6)
        sp2.text = f"{slide_number:02d} / {total_slides:02d}" if total_slides else "02"
        sp2.font.name = FONT_FAMILY
        sp2.font.size = TYPO_FOOTNOTE
        sp2.font.color.rgb = COLOR_INK_SUBTLE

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
            np.font.color.rgb = COLOR_INK

            title_tb = slide.shapes.add_textbox(Inches(5.05), Inches(ry + 0.14), Inches(5.35), Inches(0.45))
            tp = title_tb.text_frame.paragraphs[0]
            tp.text = smart_truncate(part_title, 44)
            tp.font.name = FONT_FAMILY
            tp.font.size = Pt(14)
            tp.font.bold = True
            tp.font.color.rgb = COLOR_INK

            meta_tb = slide.shapes.add_textbox(Inches(10.45), Inches(ry + 0.14), Inches(2.25), Inches(0.45))
            mp = meta_tb.text_frame.paragraphs[0]
            mp.text = f"{page_txt}  ({cnt_txt})" if cnt_txt else page_txt
            mp.font.name = FONT_FAMILY
            mp.font.size = Pt(11)
            mp.font.bold = True
            mp.font.color.rgb = COLOR_INK_MUTED

            line = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(4.30), Inches(ry + row_h - 0.08), Inches(8.40), Inches(RULE_IN))
            line.fill.solid()
            line.fill.fore_color.rgb = COLOR_LINE
            line.line.fill.background()

        self._draw_footnote(slide, draft.footnote or "")

    def _draw_chrome(
        self,
        slide: Slide,
        draft: SlideDraft,
        slide_number: int,
        total_slides: int,
        *,
        title_style: dict[str, Any] | None = None,
    ) -> None:

        badge_text = "00. 목차" if draft.slide_type == "INDEX" else SECTION_BADGE_LABELS.get(draft.section_code, draft.section_code)
        title_txt = clean_slide_text(draft.title)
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
        r1.font.color.rgb = COLOR_INK

        if draft.slide_type == "COMPETITOR_MARKETING_BRAND_DETAIL":
            mkt_meta = next(
                (
                    (a.get("metadata") or {})
                    for a in (draft.visual_assets_json or [])
                    if isinstance(a, dict) and a.get("asset_type") == "MARKETING_BRAND_EVIDENCE"
                ),
                {},
            )
            b_name = str(mkt_meta.get("brand") or "").strip()
            if b_name:
                is_own_b = bool(mkt_meta.get("is_own"))
                role_txt = "자사" if is_own_b else "경쟁사"
                r_sep = cp.add_run()
                r_sep.text = "  /  "
                r_sep.font.name = FONT_FAMILY
                r_sep.font.size = TYPO_BREADCRUMB
                r_sep.font.color.rgb = COLOR_INK_SUBTLE
                r_brand = cp.add_run()
                r_brand.text = f"{role_txt} {b_name}"
                r_brand.font.name = FONT_FAMILY
                r_brand.font.size = TYPO_BREADCRUMB
                r_brand.font.bold = True
                r_brand.font.color.rgb = COLOR_EMPHASIS if is_own_b else COLOR_INK_MUTED
        elif draft.slide_type in ("TREND_BENCHMARK_CASE_DETAIL", "AWARD_CASE_DETAIL"):
            case_meta = next(
                (
                    (a.get("metadata") or {})
                    for a in (draft.visual_assets_json or [])
                    if isinstance(a, dict) and a.get("asset_type") == "TREND_CASE_DETAIL"
                ),
                {},
            )
            b_name = str(case_meta.get("brand_name") or "").strip()
            area_txt = str(case_meta.get("area") or "").strip()
            if b_name:
                r_sep = cp.add_run()
                r_sep.text = "  /  "
                r_sep.font.name = FONT_FAMILY
                r_sep.font.size = TYPO_BREADCRUMB
                r_sep.font.color.rgb = COLOR_INK_SUBTLE
                r_brand = cp.add_run()
                r_brand.text = f"{b_name} ({area_txt})" if area_txt else b_name
                r_brand.font.name = FONT_FAMILY
                r_brand.font.size = TYPO_BREADCRUMB
                r_brand.font.bold = True
                r_brand.font.color.rgb = COLOR_EMPHASIS

        # 머리에는 짧은 섹션 이름만 둔다 (세부 제목 breadcrumb 은 빼서 군더더기 제거, #105)
        del title_txt, title_style

        num_box = slide.shapes.add_textbox(Inches(11.75), Inches(0.13), Inches(1.03), Inches(0.26))
        ntf = num_box.text_frame
        ntf.margin_right = Inches(0.0)
        ntf.margin_top = Inches(0.0)
        np = ntf.paragraphs[0]
        np.text = f"{slide_number:02d} / {total_slides:02d}" if total_slides else f"{slide_number:02d}"
        np.font.name = FONT_FAMILY
        np.font.size = TYPO_FOOTNOTE
        np.font.bold = True
        np.font.color.rgb = COLOR_INK_SUBTLE

    def _draw_headcopy(
        self, slide: Slide, headcopy: str, *, style: dict[str, Any] | None = None
    ) -> None:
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
        p.font.size = TYPO_ACTION_TITLE if (len(cleaned) <= 44 and "\n" not in cleaned) else TYPO_ACTION_TITLE_LONG
        p.font.bold = True
        p.font.color.rgb = COLOR_INK
        _apply_style_to_paragraph(p, style, apply_runs=False)

        divider = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.55), Inches(_HEADCOPY_RULE_TOP), Inches(12.23), Inches(RULE_IN))
        divider.fill.solid()
        divider.fill.fore_color.rgb = COLOR_LINE
        divider.line.fill.background()

    @staticmethod
    def _kpi_sub_text(kpi: dict[str, Any]) -> str:
        basis = str(kpi.get("basis") or "")
        if not basis and str(kpi.get("source_url") or "").startswith(("http://", "https://")):
            basis = str(kpi.get("source_name") or "") or _format_url_label(str(kpi["source_url"]))
        sub_parts = [str(kpi.get("delta") or ""), basis]
        return ", ".join(s for s in sub_parts if s)

    @classmethod
    def _kpi_strip_height(cls, kpis: list[dict[str, Any]]) -> float:
        """KPI 아래 설명(증감·출처)이 한 줄에 안 들어가면 띠를 높여 글자가 잘리거나 넘치지 않게 한다."""
        items = kpis[:4]
        if not items:
            return 0.86
        card_w = (12.23 - 0.24 * (len(items) - 1)) / len(items)
        usable_pt = (card_w - 0.24) * 72
        lines = max(
            max(1, -(-int(text_pt_width(cls._kpi_sub_text(k), 11)) // max(1, int(usable_pt))))
            for k in items
        )
        return 0.94 + 0.19 * (min(lines, 3) - 1)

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
            _hrule(slide, Inches(left), Inches(top), Inches(card_w))

            tb = slide.shapes.add_textbox(Inches(left), Inches(top + 0.08), Inches(card_w), Inches(height - 0.10))
            tf = tb.text_frame
            tf.word_wrap = True
            tf.margin_left = Inches(0.0)
            tf.margin_top = Inches(0.0)

            p1 = tf.paragraphs[0]
            p1.text = str(kpi.get("label") or "")
            p1.font.name = FONT_FAMILY
            p1.font.size = TYPO_LABEL
            p1.font.bold = True
            p1.font.color.rgb = COLOR_INK_SUBTLE

            p2 = tf.add_paragraph()
            p2.space_before = Pt(2)
            p2.text = display_cell_text(kpi.get("value"))
            p2.font.name = FONT_FAMILY
            p2.font.size = TYPO_KPI_VALUE
            p2.font.bold = True
            p2.font.color.rgb = COLOR_EMPHASIS if idx == 0 else COLOR_INK

            sub = self._kpi_sub_text(kpi)
            if sub:
                p3 = tf.add_paragraph()
                p3.space_before = Pt(2)
                p3.font.name = FONT_FAMILY
                p3.font.size = Pt(11)
                delta_str = str(kpi.get("delta") or "").strip()
                if delta_str.startswith("+"):
                    p3.font.color.rgb = COLOR_INK
                elif delta_str.startswith("-"):
                    p3.font.color.rgb = COLOR_NEGATIVE
                else:
                    p3.font.color.rgb = COLOR_INK_MUTED
                basis_str = str(kpi.get("basis") or "").strip()
                url = str(kpi.get("source_url") or "").strip()
                if url.startswith(("http://", "https://")):
                    # 출처(basis)를 원문 링크로: 증감은 일반 글자, 출처 부분만 밑줄 링크
                    if delta_str:
                        p3.text = f"{delta_str}, " if basis_str else delta_str
                    _add_hyperlink_run(
                        p3,
                        label=basis_str or str(kpi.get("source_name") or "") or _format_url_label(url),
                        url=url,
                        size=Pt(11),
                        bold=False,
                    )
                else:
                    p3.text = sub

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
        assets = [
            a for a in (draft.visual_assets_json or [])
            if isinstance(a, dict)
            and a.get("asset_type") not in {"READING_GUIDE", "SLIDE_STYLE", "EVIDENCE_INDEX"}
        ]
        if not assets:
            return None
        first = assets[0]
        asset_type = first.get("asset_type")
        meta = first.get("metadata") or {}
        sid = str(draft.id or f"s{draft.slide_order}")[:8]
        if asset_type == "DATALAB_TREND_CHART":
            decoupling = meta.get("decoupling") if isinstance(meta.get("decoupling"), dict) else None
            if decoupling and decoupling.get("is_decoupled"):
                dual_path = build_decoupling_dual_chart(
                    decoupling=decoupling,
                    output_path=self.work_dir / f"decouple_{sid}.png",
                )
                if dual_path is not None:
                    return dual_path
            if search_series:
                return build_datalab_trend_chart(
                    series_list=search_series,
                    output_path=self.work_dir / f"trend_{sid}.png",
                    title=str(first.get("title") or "검색 관심도 추이"),
                    annotate_peaks=bool(meta.get("peaks")),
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
        if asset_type == "PRESS_BRAND_TOPIC_STACKED":
            topic_path = build_press_brand_topic_chart(
                rows=list(meta.get("rows") or []),
                topics=list(meta.get("topics") or []),
                title=str(first.get("title") or "브랜드별 언론 보도량 및 주제 구성"),
                output_path=self.work_dir / f"press_bt_{sid}.png",
            )
            if topic_path is not None:
                return topic_path
            items = list(meta.get("items") or [])
            if items:
                return build_press_brand_chart(
                    items=items,
                    title=str(first.get("title") or "브랜드별 언론 보도량 비교"),
                    output_path=self.work_dir / f"press_b_{sid}.png",
                )
            return None
        if asset_type == "MARKET_SIZE_SERIES":
            return build_market_size_series_chart(
                items=list(meta.get("items") or []),
                unit=str(meta.get("unit") or ""),
                title=str(first.get("title") or "연도별 시장 규모"),
                output_path=self.work_dir / f"mkt_{sid}.png",
            )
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
                channels=list(meta.get("channels") or []),
                title=str(first.get("title") or "수집 VOC 감성 비율 (100% 누적)"),
                output_path=self.work_dir / f"voc_{sid}.png",
            )
        if asset_type == "SENTIMENT_STACKED_BAR":
            return build_consumer_sentiment_chart(
                positive=0,
                negative=0,
                neutral=0,
                brands=list(meta.get("brands") or []),
                title=str(first.get("title") or "브랜드별 VOC 감성 비율 (100% 누적)"),
                output_path=self.work_dir / f"voc_brand_{sid}.png",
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
        # 한 장 행 수는 덱 저장 때 나눠 두었다 (slide_pagination). 부록만 행이 짧아 더 많이 싣는다.
        rows = list(table_data.get("rows") or [])[: APPENDIX_ROWS_PER_PAGE if allow_hyperlinks else MAX_TABLE_ROWS]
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
        row_budget = height / max(1, n_rows)
        effective_h = min(height, max(2.2, n_rows * min(1.05, max(0.68, row_budget * 0.92))))
        shape = slide.shapes.add_table(n_rows, n_cols, Inches(left), Inches(top), Inches(width), Inches(effective_h))
        tbl = shape.table
        col_widths = self._compute_proportional_col_widths(headers, rows, width)
        for c_idx, col_w in enumerate(col_widths):
            tbl.columns[c_idx].width = Inches(col_w)

        hdr_sz = Pt(13.5) if (len(rows) <= 4 and n_cols <= 4 and height >= 3.2) else (Pt(13) if n_cols <= 4 else TYPO_TABLE_HEADER)
        if len(rows) <= 4 and n_cols <= 3 and height >= 3.6:
            cell_sz = Pt(14)
        elif len(rows) <= 5 and n_cols <= 4:
            cell_sz = Pt(13)
        elif len(rows) <= 7 and n_cols <= 4:
            cell_sz = TYPO_TABLE_CELL
        else:
            cell_sz = Pt(11)
        pad_v = Inches(0.10 if (effective_h / max(1, n_rows)) >= 0.85 else 0.07)
        max_cell_chars = 78 if n_cols <= 3 else (52 if n_cols == 4 else 40)

        for c_idx, h in enumerate(headers):
            cell = tbl.cell(0, c_idx)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = Inches(0.10)
            cell.margin_right = Inches(0.10)
            cell.margin_top = pad_v
            cell.margin_bottom = pad_v
            cell.fill.solid()
            cell.fill.fore_color.rgb = COLOR_INK if allow_hyperlinks else COLOR_SURFACE
            p = cell.text_frame.paragraphs[0]
            p.text = smart_truncate(str(h), 26)
            p.font.name = FONT_FAMILY
            p.font.size = hdr_sz
            p.font.bold = True
            p.font.color.rgb = COLOR_WHITE if allow_hyperlinks else COLOR_INK

        pct_token_re = re.compile(r"(\(?[+-]?\d+(?:\.\d+)?%\)?)")
        for r_idx, row in enumerate(rows, start=1):
            for c_idx in range(n_cols):
                raw_val = str(row[c_idx]).strip() if c_idx < len(row) else "-"
                cell = tbl.cell(r_idx, c_idx)
                cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                cell.margin_left = Inches(0.10)
                cell.margin_right = Inches(0.10)
                cell.margin_top = pad_v
                cell.margin_bottom = pad_v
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
                            color=COLOR_INK_MUTED,
                            bold=True,
                        )
                    else:
                        p.text = _format_url_label(raw_val).replace(" ↗", "")
                        p.font.name = FONT_FAMILY
                        p.font.size = cell_sz
                        p.font.color.rgb = COLOR_INK_MUTED
                else:
                    disp_txt = smart_truncate(display_cell_text(raw_val), max_cell_chars)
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
                                    run.font.color.rgb = COLOR_INK
                                elif is_price_ctx or "(" in seg:
                                    run.font.color.rgb = COLOR_EMPHASIS
                                elif "-" in seg:
                                    run.font.color.rgb = COLOR_NEGATIVE
                                else:
                                    run.font.color.rgb = COLOR_INK
                            else:
                                run.font.bold = any(u in seg for u in ("만", "억", "원"))
                                run.font.color.rgb = COLOR_INK if run.font.bold else COLOR_INK_MUTED
                    else:
                        p.text = disp_txt
                        p.font.name = FONT_FAMILY
                        p.font.size = cell_sz
                        p.font.bold = c_idx == 0
                        p.font.color.rgb = COLOR_INK if c_idx == 0 else COLOR_INK_MUTED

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
        top_rule = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(left), Inches(top), Inches(width), Inches(RULE_IN))
        top_rule.fill.solid()
        top_rule.fill.fore_color.rgb = COLOR_LINE
        top_rule.line.fill.background()

        items = bullets[:4]
        if not items:
            return
        is_full_width = width >= 8.0
        list_top = top + 0.08
        row_h = max(0.75, (height - 0.10) / len(items))
        if is_full_width:
            claim_sz = Pt(16) if row_h >= 1.25 else Pt(14.5)
            quote_sz = Pt(12) if row_h >= 1.25 else Pt(11)
        else:
            claim_sz = Pt(14) if row_h >= 1.15 else TYPO_BODY
            quote_sz = Pt(10.5)
        for idx, b in enumerate(items):
            ry = list_top + idx * row_h
            claim_txt = smart_truncate(polish_korean_ppt_style(str(b.get("claim") or "")), 120)
            tb = slide.shapes.add_textbox(Inches(left), Inches(ry), Inches(width), Inches(row_h - 0.06))
            tb.name = "insight-panel"
            tf = tb.text_frame
            tf.word_wrap = True
            tf.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf.margin_left = Inches(0.0)
            tf.margin_right = Inches(0.04)
            tf.margin_top = Inches(0.02)

            p = tf.paragraphs[0]
            r_claim = p.add_run()
            r_claim.text = claim_txt
            r_claim.font.name = FONT_FAMILY
            r_claim.font.size = claim_sz
            r_claim.font.bold = True
            r_claim.font.color.rgb = COLOR_INK

            quote = smart_truncate(clean_slide_text(str(b.get("evidence_quote") or "")), 72)
            if quote and quote not in claim_txt:
                qp = tf.add_paragraph()
                qp.space_before = Pt(4)
                qp.text = quote
                qp.font.name = FONT_FAMILY
                qp.font.size = quote_sz
                qp.font.color.rgb = COLOR_INK_MUTED

            if idx < len(items) - 1:
                sep = slide.shapes.add_shape(
                    MSO_SHAPE.RECTANGLE,
                    Inches(left),
                    Inches(ry + row_h - 0.04),
                    Inches(width),
                    Inches(RULE_IN),
                )
                sep.fill.solid()
                sep.fill.fore_color.rgb = COLOR_LINE
                sep.line.fill.background()

    @staticmethod
    def _top_band_height(bullets: list[dict[str, Any]]) -> float:
        """SNS TOP 5 위 발견 띠 높이: 가장 긴 문장의 줄 수만큼 (13.5pt 기준)."""
        items = bullets[:3]
        col_w = (12.23 - 0.34 * max(0, len(items) - 1)) / max(1, len(items))
        usable = col_w * 72.0 * 0.86
        lines = max(
            [
                sum(
                    max(1, math.ceil(text_pt_width(seg, 13.5) / usable))
                    for seg in (smart_truncate(polish_korean_ppt_style(str(b.get("claim") or "")), 84).split("\n"))
                    if seg.strip()
                )
                for b in items
            ]
            or [1]
        )
        return lines * 13.5 * 1.3 / 72.0 + 0.24

    def _draw_top_insight_band(
        self, slide: Slide, bullets: list[dict[str, Any]], *, top: float, height: float
    ) -> None:
        """SNS TOP 5 위쪽 발견 띠 (#105): 번호 붙은 글자 3개, 띠 전체 아래에 회색 선 하나."""
        items = bullets[:3]
        if not items:
            return
        col_gap = 0.34
        col_w = (12.23 - col_gap * max(0, len(items) - 1)) / len(items)
        texts = [smart_truncate(polish_korean_ppt_style(str(b.get("claim") or "")), 84) for b in items]
        size = min(fit_font_pt([(t, 1.0, 0.0)], col_w, height - 0.16, max_pt=13.5) for t in texts)
        for idx, txt in enumerate(texts):
            cx = 0.55 + idx * (col_w + col_gap)
            _text_block(slide, cx, top + 0.04, col_w, height - 0.12, [(txt, size, True, COLOR_INK)])
        _rule_at(slide, 0.55, top + height, 12.23)

    @staticmethod
    def _bottom_strip_height(bullets: list[dict[str, Any]]) -> float:
        """하단 핵심 발견 띠 높이: 가장 긴 결론이 차지하는 줄 수만큼 (0.72~1.52in)."""
        items = bullets[:3]
        if not items:
            return 0.0
        col_gap = 0.34 if len(items) > 1 else 0.0
        col_w = (12.23 - col_gap * max(0, len(items) - 1)) / len(items)
        size = TYPO_INSIGHT.pt
        usable = col_w * 72.0 * 0.86
        lines = max(
            sum(
                max(1, math.ceil(text_pt_width(seg.strip(), size) / usable))
                for seg in (smart_truncate(polish_korean_ppt_style(str(b.get("claim") or "")), 78).split("\n"))
                if seg.strip()
            )
            or 1
            for b in items
        )
        return max(0.72, min(1.52, lines * size * 1.28 / 72.0 + 0.30))

    def _draw_bottom_insight_strip(
        self,
        slide: Slide,
        bullets: list[dict[str, Any]],
        *,
        top: float,
        height: float,
        style_map: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        """Clean borderless bottom 3-column insight summary without web boxes or inline hyperlinks."""
        items = bullets[:3]
        if not items:
            return
        top_line = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.55), Inches(top), Inches(12.23), Inches(RULE_IN))
        top_line.fill.solid()
        top_line.fill.fore_color.rgb = COLOR_LINE
        top_line.line.fill.background()

        # 띠 라벨('핵심 발견')·원 번호 없이 결론 글자만, 열 간격으로 나눈다 (#105)
        col_start = 0.55
        col_total = 12.23
        col_gap = 0.34 if len(items) > 1 else 0.0
        col_w = (col_total - col_gap * max(0, len(items) - 1)) / len(items)

        for idx, b in enumerate(items):
            cx = col_start + idx * (col_w + col_gap)
            claim = smart_truncate(polish_korean_ppt_style(str(b.get("claim") or "")), 78)
            is_bridge = str(b.get("source_name") or "") == "파트 연결 안내" or "PART " in claim
            box = slide.shapes.add_textbox(
                Inches(cx),
                Inches(top + 0.10),
                Inches(col_w),
                Inches(height - 0.18),
            )
            box.name = "insight-strip"  # 라벨 없이도 띠를 찾을 수 있게 (테스트·후처리)
            tf = box.text_frame
            tf.word_wrap = True
            tf.margin_left = Inches(0.0)
            tf.margin_top = Inches(0.0)
            p = tf.paragraphs[0]
            p.line_spacing = 1.1
            txt_run = p.add_run()
            txt_run.text = f"→ {claim}" if is_bridge else claim
            txt_run.font.name = FONT_FAMILY
            txt_run.font.size = TYPO_INSIGHT
            txt_run.font.bold = True
            txt_run.font.color.rgb = COLOR_INK
            b_style = (style_map or {}).get(f"bullet.{idx}.claim")
            if b_style:
                b_align = _ALIGN_MAP.get(str(b_style.get("align") or "").lower())
                if b_align is not None:
                    p.alignment = b_align
                raw_sz = b_style.get("fontSize")
                if isinstance(raw_sz, (int, float)):
                    txt_run.font.size = Pt(max(9.0, min(32.0, round(float(raw_sz) * 0.85, 1))))
                if isinstance(b_style.get("bold"), bool):
                    txt_run.font.bold = b_style["bold"]
                if isinstance(b_style.get("italic"), bool):
                    txt_run.font.italic = b_style["italic"]
                if isinstance(b_style.get("underline"), bool):
                    txt_run.font.underline = b_style["underline"]
                b_rgb = _parse_hex_rgb(b_style.get("color"))
                if b_rgb is not None:
                    txt_run.font.color.rgb = b_rgb

    def _draw_asis_tobe(
        self, slide: Slide, data: dict[str, Any], *, top: float, height: float
    ) -> None:
        columns = [
            ("현재 진단", list(data.get("as_is_points") or []), COLOR_INK_MUTED),
            ("핵심 과제", list(data.get("key_issues") or []), COLOR_EMPHASIS),
            ("개선 방향", list(data.get("to_be_directions") or []), COLOR_INK),
        ]
        margin_x = 0.55
        gap = 0.34
        col_w = (12.23 - gap * 2) / 3.0

        for idx, (col_title, items, accent_color) in enumerate(columns):
            left = margin_x + idx * (col_w + gap)

            hdr_tb = slide.shapes.add_textbox(Inches(left), Inches(top + 0.12), Inches(col_w), Inches(0.36))
            htf = hdr_tb.text_frame
            htf.margin_left = Inches(0.0)
            htf.margin_top = Inches(0.0)
            hp = htf.paragraphs[0]
            hp.text = col_title
            hp.font.name = FONT_FAMILY
            hp.font.size = Pt(14)
            hp.font.bold = True
            hp.font.color.rgb = accent_color if idx == 1 else COLOR_INK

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
                p.font.color.rgb = COLOR_INK

            if idx < 2:
                div = slide.shapes.add_shape(
                    MSO_SHAPE.RECTANGLE,
                    Inches(left + col_w + gap / 2.0),
                    Inches(top + 0.10),
                    Inches(RULE_IN),
                    Inches(height - 0.25),
                )
                div.fill.solid()
                div.fill.fore_color.rgb = COLOR_LINE
                div.line.fill.background()

    @staticmethod
    def _draw_baseline_rule(slide: Slide, left: float, top: float, width: float) -> None:
        rule = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(left),
            Inches(top),
            Inches(width),
            Inches(RULE_IN),
        )
        rule.fill.solid()
        rule.fill.fore_color.rgb = COLOR_LINE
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
        is_two_col_contrast = (
            len(headers) == 2
            and ("긍정" in headers[0] or "이유" in headers[0])
            and ("부정" in headers[1] or "이탈" in headers[1] or "우려" in headers[1] or "허들" in headers[1])
        )

        def _extract_src_quote(raw_text: str, default_src: str) -> tuple[str, str]:
            cleaned = clean_slide_text(raw_text)
            m = re.match(r"^\[([^\]]{1,24})\]\s*(.+)$", cleaned)
            if m:
                return m.group(1).strip(), polish_korean_ppt_style(m.group(2).strip(), convert_endings=False)
            return default_src, polish_korean_ppt_style(cleaned, convert_endings=False)

        if is_two_col_contrast:
            for row in rows:
                if not isinstance(row, list) or len(row) < 2:
                    continue
                raw_p = clean_slide_text(str(row[0] or ""))
                raw_n = clean_slide_text(str(row[1] or ""))
                if raw_p and raw_p != "-" and "추가 긍정 원문" not in raw_p:
                    pos_quotes.append(_extract_src_quote(raw_p, "긍정 실사용"))
                if raw_n and raw_n != "-" and "보완 수집 필요" not in raw_n:
                    neg_quotes.append(_extract_src_quote(raw_n, "부정, 우려"))
        else:
            sent_idx = next((idx for h, idx in col_indices.items() if "감성" in h or "긍/부정" in h or "유형" in h or "구분" in h), -1)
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
                    quote = ", ".join(clean_slide_text(str(c)) for c in row if clean_slide_text(str(c)))
                if not quote or quote == "-":
                    continue
                target_list = neg_quotes if any(tok in sentiment for tok in ("부정", "불만", "우려", "이슈", "허들", "-")) else pos_quotes
                src_out, q_out = _extract_src_quote(quote, source or "소비자 반응")
                target_list.append((src_out, q_out))

        if not pos_quotes and not neg_quotes:
            return

        gap = 0.34
        col_w = (12.23 - gap) / 2.0
        columns = [
            ("긍정 소비자 반응", COLOR_INK, pos_quotes[:4], 0.55),
            ("부정 및 개선 요구 반응", COLOR_NEGATIVE, neg_quotes[:4], 0.55 + col_w + gap),
        ]
        # 두 열이 같은 행 격자를 쓴다: 행 높이 = (본문 높이 - 머리) / 더 많은 쪽 건수 (#105)
        header_h = 0.52
        n_rows = max(1, len(columns[0][2]), len(columns[1][2]))
        row_h = (height - header_h) / n_rows
        texts = [
            (smart_truncate(src, 42), f'"{smart_truncate(q, 92)}"')
            for _, _, items, _ in columns
            for src, q in items
        ]
        body = min(
            [fit_font_pt([(a, 0.75, 0.0), (b, 1.0, 0.3)], col_w, row_h - 0.20, max_pt=14.0) for a, b in texts]
            or [16.0]
        )
        head_pt = min(15.0, body + 1.0)

        for label, accent, items, col_left in columns:
            _rule_at(slide, col_left, top, col_w)
            _text_block(slide, col_left, top + 0.12, col_w, header_h - 0.14,
                        [(f"{label} ({len(items)}건)", head_pt, True, accent)])
            if not items:
                _rule_at(slide, col_left, top + header_h, col_w)
                _text_block(slide, col_left, top + header_h + 0.14, col_w, row_h - 0.20,
                            [("-", body, False, COLOR_INK_SUBTLE)])
                continue
            for idx, (src, quote_text) in enumerate(items):
                ry = top + header_h + idx * row_h
                _rule_at(slide, col_left, ry, col_w)
                _text_block(slide, col_left, ry + 0.14, col_w, row_h - 0.20, [
                    # 출처 줄(키워드·건수·채널)은 본문이 작아져도 9pt 아래로 내리지 않는다 (#152)
                    (smart_truncate(src, 42), max(9.0, round(body * 0.75 * 2) / 2), True, accent),
                    (f'"{smart_truncate(quote_text, 92)}"', body, False, COLOR_INK, body * 0.3),
                ])

    @staticmethod
    def _draw_row_table(
        slide: Slide,
        headers: list[str],
        rows: list[list[Any]],
        *,
        left: float,
        top: float,
        width: float,
        height: float,
        header_colors: list[RGBColor] | None = None,
        cell_colors: list[RGBColor] | None = None,
        highlight_rows: set[int] | None = None,
    ) -> None:
        """항목마다 한 줄인 비교표. 첫 칸은 항목 이름, 나머지 값 칸은 같은 폭으로 나눠 본문 높이를 고르게 채운다.
        값이 없으면 '-' 하나만 쓰고, 글자는 자르지 않고 줄바꿈한다."""
        rows = [r for r in rows if isinstance(r, list) and r][:6]
        if not rows:
            return
        n_cols = max(len(headers), max(len(r) for r in rows), 2)
        headers = (list(headers) + [""] * n_cols)[:n_cols]
        highlight_rows = highlight_rows or set()

        label_w = min(2.3, width * 0.2)
        value_w = (width - label_w) / (n_cols - 1)
        col_x = [left] + [left + label_w + value_w * i for i in range(n_cols - 1)]
        col_w = [label_w] + [value_w] * (n_cols - 1)
        pad = 0.14

        def _line(y: float, color: RGBColor, weight: float) -> None:
            ln = slide.shapes.add_connector(1, Inches(left), Inches(y), Inches(left + width), Inches(y))
            ln.line.color.rgb = color
            ln.line.width = Pt(LINE_PT)

        def _cell(x: float, y: float, w: float, h: float, text: str, size: Any, bold: bool, color: RGBColor) -> None:
            box = slide.shapes.add_textbox(Inches(x + pad), Inches(y), Inches(w - pad * 2), Inches(h))
            tf = box.text_frame
            tf.word_wrap = True
            tf.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = Inches(0.0)
            para = tf.paragraphs[0]
            para.text = text
            para.font.name = FONT_FAMILY
            para.font.size = size
            para.font.bold = bold
            para.font.color.rgb = color

        header_h = 0.42
        for c in range(n_cols):
            hc = (header_colors[c] if header_colors and c < len(header_colors) else None) or COLOR_INK_SUBTLE
            _cell(col_x[c], top, col_w[c], header_h, headers[c], TYPO_LABEL, True, hc)
        _line(top + header_h, COLOR_INK, 1.5)

        row_h = min(1.35, (height - header_h) / len(rows))
        for r_idx, row in enumerate(rows):
            y = top + header_h + r_idx * row_h
            cells = (list(row) + [""] * n_cols)[:n_cols]
            for c in range(n_cols):
                text = display_cell_text(cells[c])
                if c > 0 and text != "-":
                    text = polish_korean_ppt_style(text)
                if c == 0:
                    color = COLOR_EMPHASIS if r_idx in highlight_rows else COLOR_INK
                else:
                    color = (cell_colors[c] if cell_colors and c < len(cell_colors) else None) or (
                        COLOR_INK if c == 1 else COLOR_INK_MUTED
                    )
                _cell(col_x[c], y, col_w[c], row_h, text, TYPO_BODY, c <= 1, color)
            if r_idx < len(rows) - 1:
                _line(y + row_h, COLOR_LINE, 0.75)

    @classmethod
    def _draw_competitor_detail_cards(
        cls,
        slide: Slide,
        table_json: dict[str, Any] | None,
        left: float,
        top: float,
        width: float,
        height: float,
    ) -> None:
        """3-3: 경쟁사 1:1 비교표 — 비교 항목 | 경쟁사 현황 | 자사 대비 의미."""
        headers = [clean_slide_text(str(h)) for h in ((table_json or {}).get("headers") or [])]
        rows = list((table_json or {}).get("rows") or [])
        cls._draw_row_table(slide, headers, rows, left=left, top=top, width=width, height=height)

    def _draw_channel_cards(
        self, slide: Slide, table_json: dict[str, Any], *, top: float, height: float
    ) -> None:
        """1-4: owned channel cards — follower count vs top-post average views, with the gap drawn as bars."""
        rows = [r for r in (table_json.get("rows") or []) if isinstance(r, list) and r][:6]
        if not rows:
            return
        cols = min(3, len(rows))
        n_rows = (len(rows) + cols - 1) // cols
        gap = 0.34
        card_w = (12.23 - gap * (cols - 1)) / cols
        has_views = any(channel_view_metrics(r)["avg"] for r in rows)
        # 본문 높이를 행 수로 나눠 다 쓴다 (#105). 기준 높이 대비 배율로 위치·글자를 함께 키운다.
        card_h = (height - gap * (n_rows - 1)) / n_rows
        k = max(0.8, min(1.6, card_h / (3.0 if has_views else 1.9)))
        fk = min(k, 1.15)
        f_title = Pt(round(TYPO_PANEL_TITLE.pt * fk * 2) / 2)
        f_label = Pt(round(TYPO_LABEL.pt * fk * 2) / 2)
        f_value = Pt(round(TYPO_KPI_VALUE.pt * fk * 2) / 2)
        f_note = Pt(round(max(TYPO_FOOTNOTE.pt * fk, 10.0) * 2) / 2)
        icon_dir = self.work_dir / "icons"

        def _text(left: float, tp: float, w: float, h: float, lines: list[tuple[str, Any, bool, Any]]) -> None:
            box = slide.shapes.add_textbox(Inches(left), Inches(tp), Inches(w), Inches(h))
            tf = box.text_frame
            tf.word_wrap = True
            tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = Inches(0.0)
            for i, (txt, size, bold, color) in enumerate(lines):
                para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
                para.text = txt
                para.font.name = FONT_FAMILY
                para.font.size = size
                para.font.bold = bold
                para.font.color.rgb = color

        for idx, row in enumerate(rows):
            cx = 0.55 + (idx % cols) * (card_w + gap)
            cy = top + (idx // cols) * (card_h + gap)
            _hrule(slide, Inches(cx), Inches(cy), Inches(card_w))

            platform = clean_slide_text(str(row[0]))
            key = normalize_channel_key(platform)
            try:
                icon_path = render_channel_icon(key, icon_dir, size_px=64)
                slide.shapes.add_picture(str(icon_path), Inches(cx), Inches(cy + 0.20 * k), width=Inches(0.42 * fk), height=Inches(0.42 * fk))
            except Exception:
                pass
            head_lines = [(CHANNEL_SPECS.get(key, {}).get("label") or platform or "-", f_title, True, COLOR_INK)]
            if len(row) > 1:
                head_lines.append((smart_truncate(clean_slide_text(str(row[1])), 28), f_label, False, COLOR_INK_MUTED))
            _text(cx + 0.54 * fk, cy + 0.16 * k, max(1.0, card_w - 2.2), 0.56 * fk, head_lines)

            m = channel_view_metrics(row)
            followers_txt = display_cell_text(row[2]) if len(row) > 2 else "-"
            if m["ratio"] and m["ratio"] >= 2:
                pill = slide.shapes.add_textbox(
                    Inches(cx + card_w - 1.8), Inches(cy + 0.22 * k), Inches(1.8), Inches(0.36 * fk)
                )
                ptf = pill.text_frame
                ptf.margin_left = ptf.margin_right = ptf.margin_top = ptf.margin_bottom = Inches(0.0)
                pp = ptf.paragraphs[0]
                pp.text = f"팔로워의 {m['ratio_text']}"
                pp.alignment = PP_ALIGN.RIGHT
                pp.font.name = FONT_FAMILY
                pp.font.size = f_label
                pp.font.bold = True
                pp.font.color.rgb = COLOR_EMPHASIS

            if not has_views:
                _text(cx, cy + card_h - 0.92 * fk, card_w, 0.80 * fk, [
                    ("팔로워 / 구독자", f_label, False, COLOR_INK_SUBTLE),
                    (followers_txt, f_value, True, COLOR_EMPHASIS if idx == 0 else COLOR_INK),
                ])
                continue

            half = (card_w) / 2
            _text(cx, cy + 0.86 * k, half - 0.1, 0.80 * fk, [
                ("팔로워 / 구독자", f_label, False, COLOR_INK_SUBTLE),
                (followers_txt, f_value, True, COLOR_INK),
            ])
            _text(cx + half, cy + 0.86 * k, half, 0.80 * fk, [
                ("인기 게시물 평균 조회", f_label, False, COLOR_INK_SUBTLE),
                (m["avg_text"] or "-", f_value, True, COLOR_EMPHASIS if m["avg"] else COLOR_INK_SUBTLE),
            ])

            # 팔로워 vs 평균 조회 막대
            label_w = 0.95 * fk
            track_w = card_w - label_w
            bar_top = cy + 1.86 * k
            # 둘 중 큰 값을 100% 로 둔다 (평균 조회가 팔로워보다 적은 계정도 비율대로).
            r = m["ratio"]
            f_frac = (1.0 / r) if r and r > 1 else 1.0
            v_frac = (min(r, 1.0) if r else 1.0) if m["avg"] else 0.0
            bars = [("팔로워", f_frac, COLOR_INK_SUBTLE), ("평균 조회", v_frac, COLOR_EMPHASIS)] if m["avg"] else []
            for b_i, (b_label, b_frac, b_color) in enumerate(bars):
                by = bar_top + b_i * 0.30 * k
                bar_h = 0.14 * fk
                _text(cx, by - 0.02, label_w, 0.24 * fk, [(b_label, f_note, False, COLOR_INK_MUTED)])
                track = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(cx + label_w), Inches(by + 0.03), Inches(track_w), Inches(bar_h))
                track.fill.solid()
                track.fill.fore_color.rgb = COLOR_SURFACE
                track.line.fill.background()
                if b_frac > 0:
                    bar = slide.shapes.add_shape(
                        MSO_SHAPE.RECTANGLE, Inches(cx + label_w), Inches(by + 0.03),
                        Inches(max(0.04, track_w * b_frac)), Inches(bar_h),
                    )
                    bar.fill.solid()
                    bar.fill.fore_color.rgb = b_color
                    bar.line.fill.background()

            if m["basis"]:
                _text(cx, cy + card_h - 0.38 * fk, card_w, 0.26 * fk, [
                    (smart_truncate(m["basis"], 40), f_note, False, COLOR_INK_SUBTLE)
                ])

    @staticmethod
    def _draw_scenario_cards(
        slide: Slide, table_json: dict[str, Any], *, top: float, height: float
    ) -> None:
        """4-1: 사용 장면별 열 — 제목 아래 제약·얻는 것·잃는 것 3칸을 같은 높이로 나눠 본문을 채운다 (#105).

        세 열이 같은 격자를 써서 칸 구분선이 한 줄로 맞는다. 빈 칸은 "-".
        """
        rows = [r for r in (table_json.get("rows") or []) if isinstance(r, list) and r][:3]
        if not rows:
            return
        gap = 0.34
        col_w = (12.23 - gap * (len(rows) - 1)) / len(rows)
        title_h = 0.66
        slot_h = (height - title_h) / 3.0
        slots = (("제약", COLOR_INK_MUTED), ("얻는 것", COLOR_INK), ("잃는 것", COLOR_NEGATIVE))

        data: list[tuple[str, list[str]]] = []
        for row in rows:
            cells = [clean_slide_text(str(c)) for c in row] + ["-"] * 4
            vals = [
                smart_truncate(polish_korean_ppt_style(v), 60) if v and v != "-" else "-"
                for v in cells[1:4]
            ]
            data.append((smart_truncate(cells[0], 30), vals))

        body = min(
            fit_font_pt([(lbl, 0.72, 0.0), (v, 1.0, 0.3)], col_w, slot_h - 0.20, max_pt=14.0)
            for _, vals in data
            for (lbl, _), v in zip(slots, vals)
        )
        label_pt = max(10.5, round(body * 0.75 * 2) / 2)
        title_pt = min(
            [round(body * 1.2 * 2) / 2]
            + [fit_font_pt([(t, 1.0, 0.0)], col_w, title_h - 0.16, max_pt=17.0) for t, _ in data]
        )

        for idx, (scene, vals) in enumerate(data):
            cx = 0.55 + idx * (col_w + gap)
            _rule_at(slide, cx, top, col_w)
            _text_block(slide, cx, top + 0.14, col_w, title_h - 0.16,
                        [(scene, title_pt, True, COLOR_EMPHASIS if idx == 0 else COLOR_INK)])
            for k, ((lbl, color), val) in enumerate(zip(slots, vals)):
                sy = top + title_h + k * slot_h
                _rule_at(slide, cx, sy, col_w)
                _text_block(slide, cx, sy + 0.14, col_w, slot_h - 0.20, [
                    (lbl, label_pt, True, color),
                    (val, body, False, COLOR_INK if val != "-" else COLOR_INK_SUBTLE, body * 0.3),
                ])

    @staticmethod
    def _draw_reading_guide_bar(slide: Slide, guide_text: str, *, top: float) -> None:
        _hrule(slide, Inches(0.55), Inches(top), Inches(12.23))

        tb = slide.shapes.add_textbox(Inches(0.55), Inches(top + 0.03), Inches(12.23), Inches(0.28))
        tf = tb.text_frame
        tf.word_wrap = True
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        tf.margin_left = Inches(0.0)
        tf.margin_top = Inches(0.0)
        p = tf.paragraphs[0]
        r1 = p.add_run()
        r1.text = "읽는 법 | "
        r1.font.name = FONT_FAMILY
        r1.font.size = Pt(9.5)
        r1.font.bold = True
        r1.font.color.rgb = COLOR_INK

        r2 = p.add_run()
        r2.text = smart_truncate(clean_slide_text(guide_text), 110)
        r2.font.name = FONT_FAMILY
        r2.font.size = Pt(9.5)
        r2.font.color.rgb = COLOR_INK_MUTED

    @classmethod
    def _draw_brand_voc_cards(
        cls,
        slide: Slide,
        table_json: dict[str, Any] | None,
        *,
        left: float,
        top: float,
        width: float,
        height: float,
        own_brand: str = "",
    ) -> None:
        """4-4: 브랜드별 소비자 인식 비교표 — 브랜드 | 긍정 | 우려 | 의미. 자사 표시는 실제 자사 브랜드 줄에만."""
        raw_headers = [clean_slide_text(str(h)) for h in ((table_json or {}).get("headers") or [])]
        defaults = ["브랜드", "긍정", "우려", "의미"]
        headers = [(raw_headers[i] if i < len(raw_headers) and raw_headers[i] else defaults[i]) for i in range(4)]
        rows = [r for r in ((table_json or {}).get("rows") or []) if isinstance(r, list) and r][:6]
        own_key = "".join((own_brand or "").split()).lower()
        own_rows = {
            i for i, r in enumerate(rows)
            if own_key and "".join(str(r[0] or "").split()).lower().startswith(own_key)
        }
        cls._draw_row_table(
            slide,
            headers,
            [(list(r) + ["", "", "", ""])[:4] for r in rows],
            left=left,
            top=top,
            width=width,
            height=height,
            header_colors=[COLOR_INK_SUBTLE, COLOR_INK, COLOR_NEGATIVE, COLOR_INK_SUBTLE],
            cell_colors=[COLOR_INK, COLOR_INK, COLOR_NEGATIVE, COLOR_INK_MUTED],
            highlight_rows=own_rows,
        )

    @staticmethod
    def _draw_hashtag_3way_board(
        slide: Slide,
        hashtag_3way: dict[str, Any],
        *,
        top: float,
        height: float,
    ) -> None:
        columns = [
            ("자사 브랜드 태그", list(hashtag_3way.get("own_tags") or []), COLOR_EMPHASIS),
            ("경쟁사 태그", list(hashtag_3way.get("competitor_tags") or []), COLOR_INK),
            ("행동, 포맷 트렌드 태그", list(hashtag_3way.get("behavior_trend_tags") or []), COLOR_INK),
        ]
        gap = 0.34
        col_w = (12.23 - gap * 2) / 3.0
        banner_h = 0.60
        col_h = max(1.6, height - banner_h - 0.12)
        header_h = 0.54

        def _tag_texts(t_idx: int, item: dict[str, Any]) -> tuple[str, str]:
            tag_lbl = f"{t_idx + 1}. {smart_truncate(str(item.get('tag') or ''), 20)}"
            cnt = int(item.get("count") or 0)
            share = float(item.get("share_pct") or 0.0)
            return tag_lbl, f"{cnt}건 ({share:.1f}%)"

        lists = [tags[:6] for _, tags, _ in columns]
        n_rows = max(1, max(len(t) for t in lists))
        row_h = (col_h - header_h) / n_rows
        # 세 열이 같은 행 격자 — 태그와 건수가 한 줄에 들어가는 가장 큰 크기
        size = min(14.0, max(10.0, round(row_h * 72 * 0.48 * 2) / 2))
        all_rows = [_tag_texts(i, it) for t in lists for i, it in enumerate(t)]
        while size > 10.0 and any(
            text_pt_width(a, size) + text_pt_width(b, size) + size * 2 > col_w * 72 * 0.94 for a, b in all_rows
        ):
            size -= 0.5
        head_pt = min(15.0, size + 1.0)

        for idx, (col_title, tags, accent) in enumerate(columns):
            cx = 0.55 + idx * (col_w + gap)
            _rule_at(slide, cx, top, col_w)
            _text_block(slide, cx, top + 0.12, col_w, header_h - 0.14,
                        [(col_title, head_pt, True, accent)])
            items = tags[:6]
            if not items:
                _rule_at(slide, cx, top + header_h, col_w)
                _text_block(slide, cx, top + header_h, col_w, row_h,
                            [("-", size, False, COLOR_INK_SUBTLE)], anchor=MSO_ANCHOR.MIDDLE)
                continue
            for t_idx, item in enumerate(items):
                ry = top + header_h + t_idx * row_h
                _rule_at(slide, cx, ry, col_w)
                tag_txt, cnt_txt = _tag_texts(t_idx, item)
                first = t_idx == 0
                _text_block(slide, cx, ry, col_w, row_h,
                            [(tag_txt, size, first, accent if first else COLOR_INK)], anchor=MSO_ANCHOR.MIDDLE)
                _text_block(slide, cx, ry, col_w, row_h,
                            [(cnt_txt, size, first, accent if first else COLOR_INK_MUTED, 0, PP_ALIGN.RIGHT)],
                            anchor=MSO_ANCHOR.MIDDLE)

        align_pct = float(hashtag_3way.get("owned_format_alignment_pct") or 0.0)
        diag = smart_truncate(str(hashtag_3way.get("format_gap_diagnosis") or "소비자 행동 트렌드와 자사 콘텐츠 포맷 비교"), 88)
        label = f"자사 채널 포맷 일치율 {align_pct:.1f}%  |  "
        b_top = top + col_h + 0.12
        b_size = 16.0
        while b_size > 11.0 and text_pt_width(label + diag, b_size) > 12.23 * 72 * 0.94:
            b_size -= 0.5
        _rule_at(slide, 0.55, b_top, 12.23)
        box = slide.shapes.add_textbox(Inches(0.55), Inches(b_top), Inches(12.23), Inches(banner_h))
        btf = box.text_frame
        btf.word_wrap = True
        btf.vertical_anchor = MSO_ANCHOR.MIDDLE
        btf.margin_left = btf.margin_right = btf.margin_top = btf.margin_bottom = Inches(0.0)
        bp = btf.paragraphs[0]
        r_lbl = bp.add_run()
        r_lbl.text = label
        r_lbl.font.name = FONT_FAMILY
        r_lbl.font.size = Pt(b_size)
        r_lbl.font.bold = True
        r_lbl.font.color.rgb = COLOR_EMPHASIS
        r_diag = bp.add_run()
        r_diag.text = diag
        r_diag.font.name = FONT_FAMILY
        r_diag.font.size = Pt(b_size)
        r_diag.font.color.rgb = COLOR_INK

    @staticmethod
    def _draw_screen_annotated(
        slide: Slide,
        asset: dict[str, Any],
        *,
        top: float,
        height: float,
    ) -> None:
        meta = dict(asset.get("metadata") or {})
        ch_type = str(meta.get("channel_type") or "WEB").upper()
        domain = str(meta.get("domain") or "수집 원문")
        pub_at = str(meta.get("published_at") or "-")
        screen_title = str(meta.get("screen_title") or asset.get("title") or "원문 화면")
        snippet = str(meta.get("screen_snippet") or asset.get("caption") or "")
        badges = [str(b) for b in (meta.get("metrics_badges") or []) if str(b).strip()][:3]
        annotations = [a for a in (meta.get("annotations") or []) if isinstance(a, dict)][:3]
        local_path = asset.get("local_path")

        left_x = 0.55
        left_w = 6.93  # 열 간격 0.34 (다른 장표와 같게)
        right_x = 7.82
        right_w = 4.96

        chrome = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(left_x),
            Inches(top),
            Inches(left_w),
            Inches(0.36),
        )
        ctf = chrome.text_frame
        ctf.vertical_anchor = MSO_ANCHOR.MIDDLE
        cp = ctf.paragraphs[0]
        cp.text = f"[{ch_type}]  {smart_truncate(domain, 34)}  |  {pub_at}"
        cp.font.name = FONT_FAMILY
        cp.font.size = Pt(11)
        cp.font.bold = True
        cp.font.color.rgb = COLOR_INK_MUTED
        _uncard(slide, chrome)

        has_img = bool(local_path and Path(str(local_path)).exists())
        zone1_y = top + 0.46
        zone1_h = min(1.55, height * 0.40)

        # Zone ①: Headline / Thumbnail Band with anchored pin 1
        if has_img:
            img_w = 2.40
            img_h = max(0.85, zone1_h - 0.08)
            try:
                slide.shapes.add_picture(
                    str(local_path),
                    Inches(left_x),
                    Inches(zone1_y),
                    width=Inches(img_w),
                    height=Inches(img_h),
                )
            except Exception:
                has_img = False

        txt_x = left_x + (2.56 if has_img else 0.0)
        txt_w = left_w - (2.56 if has_img else 0.0)

        tb_title = slide.shapes.add_textbox(
            Inches(txt_x), Inches(zone1_y), Inches(txt_w), Inches(zone1_h - 0.06)
        )
        ttf = tb_title.text_frame
        ttf.word_wrap = True
        ttf.margin_left = ttf.margin_right = ttf.margin_top = Inches(0.0)
        tp = ttf.paragraphs[0]
        tp.text = smart_truncate(screen_title, 70)
        tp.font.name = FONT_FAMILY
        tp.font.size = Pt(fit_font_pt([(tp.text, 1.0, 0.0)], txt_w, zone1_h - 0.10, max_pt=16.0, min_pt=12.0))
        tp.font.bold = True
        tp.font.color.rgb = COLOR_INK

        # Zone ②: Metrics Band directly beneath headline/thumbnail
        zone2_y = zone1_y + zone1_h + 0.12
        zone2_h = 0.56
        _hrule(slide, Inches(left_x), Inches(zone2_y), Inches(left_w))
        if badges:
            pill_w = min(2.00, (left_w - 0.20) / len(badges))
            for b_i, b_txt in enumerate(badges):
                px = left_x + b_i * (pill_w + 0.10)
                pill = slide.shapes.add_textbox(
                    Inches(px),
                    Inches(zone2_y + 0.12),
                    Inches(pill_w),
                    Inches(0.32),
                )
                ptf = pill.text_frame
                ptf.vertical_anchor = MSO_ANCHOR.MIDDLE
                ptf.margin_left = Inches(0.0)
                pp = ptf.paragraphs[0]
                pp.alignment = PP_ALIGN.LEFT
                pp.text = smart_truncate(b_txt, 22)
                pp.font.name = FONT_FAMILY
                pp.font.size = Pt(12)
                pp.font.bold = True
                pp.font.color.rgb = COLOR_INK

        # Zone ③: Caption / Excerpt Box
        zone3_y = zone2_y + zone2_h + 0.12
        zone3_h = max(0.70, (top + height - 0.16) - zone3_y)
        _hrule(slide, Inches(left_x), Inches(zone3_y), Inches(left_w))
        tb_snip = slide.shapes.add_textbox(
            Inches(left_x),
            Inches(zone3_y + 0.08),
            Inches(left_w),
            Inches(zone3_h - 0.16),
        )
        stf = tb_snip.text_frame
        stf.word_wrap = True
        stf.margin_left = Inches(0.0)
        stf.margin_right = stf.margin_top = Inches(0.0)
        sp = stf.paragraphs[0]
        sp.text = smart_truncate(snippet, 135)
        sp.font.name = FONT_FAMILY
        sp.font.size = Pt(fit_font_pt([(sp.text, 1.0, 0.0)], left_w, zone3_h - 0.20, max_pt=14.0))
        sp.font.color.rgb = COLOR_INK_MUTED

        # 오른쪽 설명: 본문 높이를 건수로 똑같이 나눈다 (#105)
        n_ann = max(1, len(annotations))
        ann_h = height / n_ann
        ann_texts = [
            (smart_truncate(str(a.get("label") or f"포인트 {i + 1}"), 26), smart_truncate(str(a.get("detail") or ""), 78))
            for i, a in enumerate(annotations)
        ]
        ann_pt = min(
            [fit_font_pt([(l, 1.0, 0.0), (d, 0.85, 0.3)], right_w - 0.44, ann_h - 0.22, max_pt=14.0) for l, d in ann_texts]
            or [12.0]
        )
        for idx, ann in enumerate(annotations):
            ay = top + idx * ann_h
            _hrule(slide, Inches(right_x), Inches(ay), Inches(right_w))

            badge = slide.shapes.add_textbox(
                Inches(right_x),
                Inches(ay + 0.14),
                Inches(0.40),
                Inches(0.40),
            )
            btf = badge.text_frame
            btf.vertical_anchor = MSO_ANCHOR.TOP
            btf.margin_left = btf.margin_right = btf.margin_top = Inches(0.0)
            bp = btf.paragraphs[0]
            bp.alignment = PP_ALIGN.LEFT
            bp.text = str(ann.get("num") or idx + 1)
            bp.font.name = FONT_FAMILY
            bp.font.size = Pt(ann_pt)
            bp.font.bold = True
            bp.font.color.rgb = COLOR_INK

            atb = slide.shapes.add_textbox(
                Inches(right_x + 0.44),
                Inches(ay + 0.14),
                Inches(right_w - 0.44),
                Inches(ann_h - 0.22),
            )
            atf = atb.text_frame
            atf.word_wrap = True
            atf.vertical_anchor = MSO_ANCHOR.TOP
            atf.margin_left = atf.margin_right = atf.margin_top = Inches(0.0)
            p1 = atf.paragraphs[0]
            p1.text = ann_texts[idx][0]
            p1.font.name = FONT_FAMILY
            p1.font.size = Pt(ann_pt)
            p1.font.bold = True
            p1.font.color.rgb = COLOR_INK
            p2 = atf.add_paragraph()
            p2.space_before = Pt(ann_pt * 0.3)
            p2.text = ann_texts[idx][1]
            p2.font.name = FONT_FAMILY
            p2.font.size = Pt(round(ann_pt * 0.85 * 2) / 2)
            p2.font.color.rgb = COLOR_INK_MUTED

        SlideBuilder._draw_baseline_rule(slide, left=left_x, top=top + height, width=left_w)
        SlideBuilder._draw_baseline_rule(slide, left=right_x, top=top + height, width=right_w)

    @staticmethod
    def _draw_product_showcase_cards(
        slide: Slide,
        table_json: dict[str, Any] | None,
        *,
        top: float,
        height: float,
        showcase_items: list[dict[str, Any]] | None = None,
    ) -> None:
        """1-2: one full-width row per product — [image] name | spec list | target·launch | [reviews].

        제품 수와 상관없이 같은 행 레이아웃을 쓰고, 회색 스펙 박스를 장표 높이에 맞춰 늘리지 않는다 (#41).
        제품 이미지·후기는 PRODUCT_SHOWCASE 에셋에 있을 때만 열을 만든다 (없으면 기존 3열).
        """
        raw_rows = [r for r in ((table_json or {}).get("rows") or []) if isinstance(r, list) and r]
        if not raw_rows:
            return
        hollow_markers = {"", "-", "확인 못 함", "미확인", "n/a", "none", "null"}
        filtered_rows = [
            r for r in raw_rows
            if len(r) > 1 and clean_slide_text(str(r[1] or "")).strip().lower() not in hollow_markers
        ]
        rows = (filtered_rows or raw_rows)[:4]

        def _cell(row: list[Any], i: int) -> str:
            # 'A / -' 처럼 일부만 빈 값인 칸은 빈 조각을 뗀다
            val = clean_slide_text(str(row[i])) if len(row) > i else ""
            parts = [p.strip() for p in re.split(r"\s+/\s+", val)]
            parts = [p for p in parts if p.lower() not in hollow_markers]
            return " / ".join(parts)

        extras = [showcase_item_for_row(showcase_items or [], _cell(r, 0), i) for i, r in enumerate(rows)]
        any_image = any(e.get("local_path") and Path(str(e["local_path"])).exists() for e in extras)
        any_review = any(e.get("reviews") for e in extras)

        gap = 0.0  # 행 사이는 구분선 하나로 나눈다
        # 본문 높이를 제품 수로 똑같이 나눈다 (#105). 글자는 행 높이에 맞춰 키운다.
        row_h = (height - gap * (len(rows) - 1)) / len(rows)
        k = max(0.85, min(1.45, row_h / (2.1 if (any_image or any_review) else 1.75)))
        img_size = min(row_h - 0.28, 1.7) if any_image else 0.0  # 스펙 칸 폭을 지킨다
        img_x = 0.55
        name_x = img_x + img_size + 0.24 if any_image else 0.55
        name_w = 2.0 if any_image else 3.0
        side_w = 2.2 if any_review else 3.05
        review_w = 2.7 if any_review else 0.0
        spec_x = name_x + name_w + 0.12
        right_edge = 12.78
        review_x = right_edge - review_w
        side_x = (review_x - 0.14 - side_w) if any_review else (right_edge - side_w)
        spec_w = side_x - 0.16 - spec_x

        for idx, row in enumerate(rows):
            ry = top + idx * (row_h + gap)
            is_primary = idx == 0
            accent = COLOR_EMPHASIS if is_primary else COLOR_INK
            extra = extras[idx]

            _hrule(slide, Inches(0.55), Inches(ry), Inches(12.23))

            # 제품 이미지 (있는 행만, 비율 유지)
            if any_image:
                path = extra.get("local_path")
                if path:
                    add_contained_image(
                        slide, image_path=str(path), box_left=img_x, box_top=ry + 0.14,
                        box_width=img_size, box_height=img_size,
                    )

            # 제품명
            ntb = slide.shapes.add_textbox(Inches(name_x), Inches(ry + 0.12), Inches(name_w), Inches(row_h - 0.24))
            ntf = ntb.text_frame
            ntf.word_wrap = True
            ntf.margin_left = Inches(0.0)
            ntf.vertical_anchor = MSO_ANCHOR.MIDDLE
            p0 = ntf.paragraphs[0]
            p0.text = f"{idx + 1:02d}" + ("  주력 라인업" if is_primary else "")
            p0.font.name = FONT_FAMILY
            p0.font.size = Pt(round(10 * min(k, 1.1) * 2) / 2)
            p0.font.bold = True
            p0.font.color.rgb = COLOR_EMPHASIS if is_primary else COLOR_INK_SUBTLE
            p1 = ntf.add_paragraph()
            p1.space_before = Pt(3)
            p1.text = smart_truncate(_cell(row, 0) or "-", 34)
            p1.font.name = FONT_FAMILY
            p1.font.size = Pt(round(14 * min(k, 1.1) * 2) / 2)
            p1.font.bold = True
            p1.font.color.rgb = COLOR_INK

            # 핵심 스펙 목록 (' / ' 구분)
            specs = split_spec_points(_cell(row, 1))
            spec_box = slide.shapes.add_shape(
                MSO_SHAPE.ROUNDED_RECTANGLE, Inches(spec_x), Inches(ry + 0.12), Inches(spec_w), Inches(row_h - 0.24)
            )
            spec_box.fill.background()
            spec_box.line.fill.background()
            stf = spec_box.text_frame
            stf.word_wrap = True
            stf.vertical_anchor = MSO_ANCHOR.MIDDLE
            stf.margin_left = Inches(0.0)
            stf.margin_right = Inches(0.12)
            sp0 = stf.paragraphs[0]
            sp0.text = "핵심 스펙 및 차별점"
            sp0.font.name = FONT_FAMILY
            sp0.font.size = Pt(round(9.5 * min(k, 1.1) * 2) / 2)
            sp0.font.bold = True
            sp0.font.color.rgb = accent
            spec_lines = [smart_truncate(polish_korean_ppt_style(x, convert_endings=False), 40) for x in (specs or ["-"])]
            if row_h < 1.25:
                # 제품이 많아 행이 낮으면 스펙을 한 줄로 이어 쓴다 (넘침 방지)
                spec_lines = [", ".join(spec_lines)]
            spec_shown = spec_lines if row_h < 1.25 else [f"• {x}" for x in spec_lines]
            spec_pt = fit_font_pt(
                [("핵심 스펙 및 차별점", 0.8, 0.0)] + [(x, 1.0, 0.25) for x in spec_shown],
                spec_w - 0.12, row_h - 0.30, max_pt=round(13 * min(k, 1.1) * 2) / 2,
            )
            for line in spec_lines:
                sp = stf.add_paragraph()
                sp.space_before = Pt(spec_pt * 0.25)
                sp.text = line if row_h < 1.25 else f"• {line}"
                sp.font.name = FONT_FAMILY
                sp.font.size = Pt(spec_pt)
                sp.font.bold = True
                sp.font.color.rgb = COLOR_INK
            for _para in stf.paragraphs:  # 도형 기본 가운데 정렬 해제
                _para.alignment = PP_ALIGN.LEFT

            # 타깃·출시
            side_items = [(lbl, _cell(row, i)) for lbl, i in (("주요 고객, 위치", 2), ("출시 시기, 가격대", 3))]
            side_items = [(lbl, val) for lbl, val in side_items if val]
            if side_items:
                stb = slide.shapes.add_textbox(Inches(side_x), Inches(ry + 0.12), Inches(side_w), Inches(row_h - 0.24))
                ttf = stb.text_frame
                ttf.word_wrap = True
                ttf.margin_left = Inches(0.0)
                ttf.vertical_anchor = MSO_ANCHOR.MIDDLE
                first = True
                for lbl, val in side_items:
                    lp = ttf.paragraphs[0] if first else ttf.add_paragraph()
                    if not first:
                        lp.space_before = Pt(6)
                    first = False
                    lp.text = lbl
                    lp.font.name = FONT_FAMILY
                    lp.font.size = Pt(round(9.5 * min(k, 1.1) * 2) / 2)
                    lp.font.bold = True
                    lp.font.color.rgb = COLOR_INK_SUBTLE
                    vp = ttf.add_paragraph()
                    vp.space_before = Pt(1)
                    vp.text = smart_truncate(polish_korean_ppt_style(val, convert_endings=False), 40)
                    vp.font.name = FONT_FAMILY
                    vp.font.size = Pt(round(10.5 * min(k, 1.1) * 2) / 2)
                    vp.font.color.rgb = COLOR_INK

            # 소비자 후기 (원문 인용 또는 출처가 있는 후기 요약)
            reviews = [r for r in (extra.get("reviews") or []) if isinstance(r, dict) and r.get("text")][:2]
            if any_review and reviews:
                rbox = slide.shapes.add_shape(
                    MSO_SHAPE.ROUNDED_RECTANGLE, Inches(review_x), Inches(ry + 0.12), Inches(review_w), Inches(row_h - 0.24)
                )
                rbox.fill.background()
                rbox.line.fill.background()
                rtf = rbox.text_frame
                rtf.word_wrap = True
                rtf.vertical_anchor = MSO_ANCHOR.MIDDLE
                rtf.margin_left = Inches(0.0)
                rtf.margin_right = Inches(0.0)
                is_summary = all(r.get("kind") == "SUMMARY" for r in reviews)
                rv_pt = fit_font_pt(
                    [("소비자 후기", 0.9, 0.0)]
                    + [("＋ " + smart_truncate(clean_slide_text(str(r["text"])), 52 if len(reviews) > 1 else 80) + "  " + str(r.get("source_name") or "")[:18], 1.0, 0.4) for r in reviews],
                    review_w, row_h - 0.30, max_pt=round(12 * min(k, 1.1) * 2) / 2,
                )
                rp0 = rtf.paragraphs[0]
                rp0.text = "소비자 후기 요약" if is_summary else "소비자 후기"
                rp0.font.name = FONT_FAMILY
                rp0.font.size = Pt(round(9.5 * min(k, 1.1) * 2) / 2)
                rp0.font.bold = True
                rp0.font.color.rgb = COLOR_INK_SUBTLE
                for rv in reviews:
                    tone = str(rv.get("tone") or "")
                    rp = rtf.add_paragraph()
                    rp.space_before = Pt(4)
                    mark = rp.add_run()
                    mark.text = "＋ " if tone == "POSITIVE" else "－ " if tone == "NEGATIVE" else "- "
                    mark.font.name = FONT_FAMILY
                    mark.font.size = Pt(rv_pt)
                    mark.font.bold = True
                    mark.font.color.rgb = COLOR_INK if tone == "POSITIVE" else COLOR_NEGATIVE if tone == "NEGATIVE" else COLOR_INK_SUBTLE
                    body = rp.add_run()
                    body.text = smart_truncate(clean_slide_text(str(rv["text"])), 52 if len(reviews) > 1 else 80)
                    body.font.name = FONT_FAMILY
                    body.font.size = Pt(rv_pt)
                    body.font.color.rgb = COLOR_INK
                    src = str(rv.get("source_name") or "").strip()
                    if src:
                        srun = rp.add_run()
                        srun.text = f"  {smart_truncate(localize_system_tokens(src), 18)}"
                        srun.font.name = FONT_FAMILY
                        srun.font.size = Pt(9)
                        srun.font.color.rgb = COLOR_INK_SUBTLE
                for _para in rtf.paragraphs:
                    _para.alignment = PP_ALIGN.LEFT

    def _draw_case_study_board(
        self,
        slide: Slide,
        asset: dict[str, Any],
        *,
        top: float,
        height: float,
    ) -> None:
        meta = dict(asset.get("metadata") or {})
        frames = [f for f in (meta.get("frames") or []) if isinstance(f, dict)][:3]
        hero_val = str(meta.get("hero_metric_value") or "").strip()
        hero_lbl = str(meta.get("hero_metric_label") or "").strip()
        exec_pts = [str(p) for p in (meta.get("execution_points") or []) if str(p).strip()][:3]
        voc_bubbles = [b for b in (meta.get("voc_bubbles") or []) if isinstance(b, dict)][:3]
        has_left = bool(hero_val) or bool(exec_pts)
        has_right = bool(voc_bubbles)

        # 비어 있는 영역은 그리지 않는다 (가짜 컷·고정 지표 금지, #39)
        frame_h = height * 0.30 if frames else 0.0
        bot_top = top + (frame_h + 0.14 if frames else 0.0)
        bot_h = max(1.2, height - (frame_h + 0.14 if frames else 0.0))

        # Top 38%: 3 visual campaign/benchmark cuts
        f_gap = 0.34
        f_w = (12.23 - f_gap * 2) / 3.0
        for idx, fr in enumerate(frames):
            fx = 0.55 + idx * (f_w + f_gap)
            box = slide.shapes.add_shape(
                MSO_SHAPE.ROUNDED_RECTANGLE,
                Inches(fx),
                Inches(top),
                Inches(f_w),
                Inches(frame_h),
            )
            _uncard(slide, box)

            lp = fr.get("local_path")
            drew_img = False
            if lp and Path(str(lp)).exists():
                try:
                    slide.shapes.add_picture(
                        str(lp),
                        Inches(fx),
                        Inches(top + 0.14),
                        width=Inches(1.15),
                        height=Inches(max(0.55, frame_h - 0.24)),
                    )
                    drew_img = True
                except Exception:
                    drew_img = False

            tx_x = fx + (1.27 if drew_img else 0.0)
            tx_w = f_w - (1.27 if drew_img else 0.0)
            ftb = slide.shapes.add_textbox(
                Inches(tx_x), Inches(top + 0.14), Inches(tx_w), Inches(frame_h - 0.20)
            )
            ftf = ftb.text_frame
            ftf.word_wrap = True
            ftf.margin_left = Inches(0.0)
            ftf.margin_top = Inches(0.0)
            cap_raw = clean_slide_text(str(fr.get("caption") or ""))
            if re.search(r"좋아요|조회", cap_raw):
                cap_raw = normalize_sns_metric(cap_raw)
            cap_txt = smart_truncate(cap_raw, 34)
            f_body = fit_font_pt(
                [(str(fr.get("tag") or ""), 0.8, 0.0), (str(fr.get("title") or "-")[:42], 1.0, 0.25)]
                + ([(cap_txt, 0.85, 0.2)] if cap_txt else []),
                tx_w, frame_h - 0.20, max_pt=13.0,
            )
            p_tag = ftf.paragraphs[0]
            p_tag.text = smart_truncate(clean_slide_text(str(fr.get("tag") or "")) or f"CUT 0{idx + 1}", 24)
            p_tag.font.name = FONT_FAMILY
            p_tag.font.size = Pt(max(10.0, round(f_body * 0.8 * 2) / 2))
            p_tag.font.bold = True
            p_tag.font.color.rgb = COLOR_EMPHASIS if idx == 0 else COLOR_INK

            p_ttl = ftf.add_paragraph()
            p_ttl.space_before = Pt(f_body * 0.25)
            p_ttl.text = smart_truncate(clean_slide_text(str(fr.get("title") or "")) or "-", 42)
            p_ttl.font.name = FONT_FAMILY
            p_ttl.font.size = Pt(f_body)
            p_ttl.font.bold = True
            p_ttl.font.color.rgb = COLOR_INK

            if cap_txt:
                p_cap = ftf.add_paragraph()
                p_cap.space_before = Pt(f_body * 0.2)
                p_cap.text = cap_txt
                p_cap.font.name = FONT_FAMILY
                p_cap.font.size = Pt(max(10.0, round(f_body * 0.85 * 2) / 2))
                p_cap.font.color.rgb = COLOR_INK_MUTED

        # 아래 띠 (#105): 왼쪽(대표 지표 → 진행 방식)과 오른쪽(소비자 반응)이 한 행 격자를 쓴다.
        # 머리 띠 높이가 같고, 행 수 = max(진행 방식, 소비자 반응), 행마다 위 구분선이 양쪽에서 같은 y.
        col_gap = 0.34
        half_w = (12.23 - col_gap) / 2.0
        left_x = 0.55
        right_x = left_x + half_w + col_gap
        left_w = half_w if has_right else 12.23
        right_w = half_w if has_left else 12.23
        if not has_left:
            right_x = 0.55

        hero_txt = smart_truncate(hero_val, 26) if hero_val else ""
        hero_lbl_txt = smart_truncate(hero_lbl, 38) if hero_lbl else ""
        hero_h = 0.80 if hero_txt else 0.0
        label_h = 0.36
        band_h = hero_h + label_h
        exec_rows = [f"{i + 1}. {smart_truncate(t, 66)}" for i, t in enumerate(exec_pts)]
        voc_rows: list[tuple[str, str, Any]] = []
        for bub in voc_bubbles:
            tone = str(bub.get("tone") or "neutral")
            accent = COLOR_INK if tone == "positive" else COLOR_NEGATIVE if tone == "negative" else COLOR_INK_MUTED
            # 채널 키('news_press' 등)가 그대로 보이지 않게 사람이 읽는 채널 이름으로
            raw_src = str(bub.get("source") or "").strip()
            src_label = (
                CHANNEL_SPECS.get(normalize_channel_key(raw_src), {}).get("label")
                or localize_system_tokens(raw_src)
                or "소비자"
            )
            voc_rows.append((smart_truncate(src_label, 24), f'"{smart_truncate(clean_slide_text(str(bub.get("quote") or "")), 66)}"', accent))
        n_rows = max(1, len(exec_rows) if has_left else 0, len(voc_rows))
        row_h = (bot_h - band_h) / n_rows
        rows_top = bot_top + band_h

        # 양쪽 같은 글자 크기 (14pt 상한, 넘칠 때만 줄임)
        fits = [fit_font_pt([(t, 1.0, 0.0)], left_w, row_h - 0.20, max_pt=14.0) for t in exec_rows]
        fits += [fit_font_pt([(f"{a2}  {b2}", 1.0, 0.0)], right_w, row_h - 0.20, max_pt=14.0) for a2, b2, _ in voc_rows]
        body = min(fits or [14.0])
        if has_left:
            _rule_at(slide, left_x, bot_top, left_w)
            if hero_txt:
                v_pt = fit_font_pt([(hero_txt, 1.0, 0.0)], left_w, hero_h * 0.55, max_pt=30.0, min_pt=16.0)
                paras: list[tuple[Any, ...]] = [(hero_txt, v_pt, True, COLOR_EMPHASIS)]
                if hero_lbl_txt:
                    paras.append((hero_lbl_txt, 11.0, True, COLOR_INK_MUTED, 2))
                _text_block(slide, left_x, bot_top + 0.10, left_w, hero_h - 0.10, paras)
            if exec_rows:
                _text_block(slide, left_x, bot_top + hero_h + 0.08, left_w, label_h - 0.10,
                            [("진행 방식", 12.0, True, COLOR_INK)])
            for r_i, txt in enumerate(exec_rows):
                ry = rows_top + r_i * row_h
                _rule_at(slide, left_x, ry, left_w)
                _text_block(slide, left_x, ry + 0.12, left_w, row_h - 0.18, [(txt, body, False, COLOR_INK)])

        if has_right:
            _rule_at(slide, right_x, bot_top, right_w)
            # 머리 글자는 왼쪽 '진행 방식' 과 같은 줄(머리 띠 아래쪽)에 둔다
            _text_block(slide, right_x, bot_top + hero_h + 0.08, right_w, label_h - 0.10,
                        [("소비자 반응", 12.0, True, COLOR_INK)])
            for r_i, (src, quote, accent) in enumerate(voc_rows):
                ry = rows_top + r_i * row_h
                _rule_at(slide, right_x, ry, right_w)
                # 출처와 인용을 한 문단에 (출처 굵게) — 줄 수를 아껴 왼쪽과 같은 크기를 유지
                box = slide.shapes.add_textbox(Inches(right_x), Inches(ry + 0.12), Inches(right_w), Inches(row_h - 0.18))
                tf = box.text_frame
                tf.word_wrap = True
                tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = Inches(0.0)
                para = tf.paragraphs[0]
                for txt, bold, color in ((f"{src}  ", True, accent), (quote, False, COLOR_INK)):
                    run = para.add_run()
                    run.text = txt
                    run.font.name = FONT_FAMILY
                    run.font.size = Pt(body)
                    run.font.bold = bold
                    run.font.color.rgb = color

    def _draw_trend_case_detail(
        self,
        slide: Slide,
        draft: SlideDraft,
        *,
        top: float,
        height: float,
    ) -> None:
        """Render brand-by-brand Part 5 deep-dive: structured 4-band playbook on left, real photos on right."""
        case_asset = next(
            (
                a for a in (draft.visual_assets_json or [])
                if isinstance(a, dict) and a.get("asset_type") == "TREND_CASE_DETAIL"
            ),
            {},
        )
        meta = dict(case_asset.get("metadata") or {})
        raw_imgs = meta.get("reference_images") if isinstance(meta.get("reference_images"), list) else []
        valid_imgs: list[tuple[Path, str]] = []
        for img in raw_imgs:
            if not isinstance(img, dict):
                continue
            lp = str(img.get("local_path") or "").strip()
            if not lp:
                continue
            p = Path(lp)
            if p.exists() and p.is_file():
                cap = clean_slide_text(str(img.get("caption") or img.get("channel") or ""))[:42]
                valid_imgs.append((p, cap))
            if len(valid_imgs) >= 2:
                break

        has_imgs = len(valid_imgs) > 0
        left_x = 0.55
        left_w = 7.75 if has_imgs else 12.23
        cur_y = top

        # Compact meta line (campaign name · target / channel)
        camp_name = polish_korean_ppt_style(str(meta.get("campaign_name") or ""), convert_endings=False)
        tgt_ch = polish_korean_ppt_style(str(meta.get("target_channel") or ""), convert_endings=False)
        meta_parts = [p for p in (camp_name, tgt_ch) if p]
        if meta_parts:
            mtb = slide.shapes.add_textbox(Inches(left_x), Inches(cur_y), Inches(left_w), Inches(0.32))
            mtf = mtb.text_frame
            mtf.word_wrap = True
            mtf.margin_left = mtf.margin_right = mtf.margin_top = mtf.margin_bottom = Inches(0.0)
            mp = mtf.paragraphs[0]
            mp.text = smart_truncate("  |  ".join(meta_parts), 86)
            mp.font.name = FONT_FAMILY
            mp.font.size = Pt(12.5)
            mp.font.bold = True
            mp.font.color.rgb = COLOR_INK_MUTED
            cur_y += 0.38

        # 수상작 사례 장표는 5~6개 항목, 5-3 트렌드 사례는 4개
        max_rows = 6 if draft.slide_type == "AWARD_CASE_DETAIL" else 4
        rows = [
            r for r in ((draft.table_json or {}).get("rows") or [])
            if isinstance(r, list) and len(r) >= 2
        ][:max_rows]
        avail_h = max(1.8, (top + height) - cur_y)
        row_h = avail_h / max(1, len(rows))
        label_w = 2.05 if has_imgs else 2.45
        body_x = left_x + label_w + 0.16
        body_w = max(2.5, left_w - label_w - 0.16)
        label_sz = Pt(13.5 if row_h >= 0.95 else 12.5)
        body_sz = Pt(13.0 if row_h >= 0.95 else 12.0)

        for idx, row in enumerate(rows):
            ry = cur_y + idx * row_h
            is_apply = idx == len(rows) - 1 or "적용" in str(row[0])
            _hrule(slide, Inches(left_x), Inches(ry), Inches(left_w))
            ltb = slide.shapes.add_textbox(
                Inches(left_x), Inches(ry + 0.12), Inches(label_w), Inches(max(0.35, row_h - 0.18))
            )
            ltf = ltb.text_frame
            ltf.word_wrap = True
            ltf.margin_left = ltf.margin_right = ltf.margin_top = ltf.margin_bottom = Inches(0.0)
            lp_para = ltf.paragraphs[0]
            lp_para.text = clean_slide_text(str(row[0]))[:24]
            lp_para.font.name = FONT_FAMILY
            lp_para.font.size = label_sz
            lp_para.font.bold = True
            lp_para.font.color.rgb = COLOR_EMPHASIS if is_apply else COLOR_INK

            btb = slide.shapes.add_textbox(
                Inches(body_x), Inches(ry + 0.10), Inches(body_w), Inches(max(0.45, row_h - 0.16))
            )
            btf = btb.text_frame
            btf.word_wrap = True
            btf.margin_left = btf.margin_right = btf.margin_top = btf.margin_bottom = Inches(0.0)
            bp = btf.paragraphs[0]
            bp.text = smart_truncate(clean_slide_text(str(row[1])), 185) or "-"
            bp.font.name = FONT_FAMILY
            bp.font.size = body_sz
            bp.font.bold = is_apply
            bp.font.color.rgb = COLOR_INK

        _hrule(slide, Inches(left_x), Inches(top + height), Inches(left_w))

        if has_imgs:
            img_x = 8.58
            img_w = 4.20
            hdr_tb = slide.shapes.add_textbox(Inches(img_x), Inches(top), Inches(img_w), Inches(0.28))
            htf = hdr_tb.text_frame
            htf.margin_left = htf.margin_right = htf.margin_top = htf.margin_bottom = Inches(0.0)
            hp = htf.paragraphs[0]
            hp.text = "사례 참고 이미지"
            hp.font.name = FONT_FAMILY
            hp.font.size = Pt(11)
            hp.font.bold = True
            hp.font.color.rgb = COLOR_INK_SUBTLE

            gallery_top = top + 0.34
            gallery_h = max(1.6, height - 0.34)
            gap = 0.16
            slot_h = (gallery_h - gap * (len(valid_imgs) - 1)) / len(valid_imgs)
            for i_idx, (img_path, cap_txt) in enumerate(valid_imgs):
                sy = gallery_top + i_idx * (slot_h + gap)
                pic_h = max(0.85, slot_h - 0.28)
                try:
                    add_contained_image(
                        slide,
                        image_path=img_path,
                        box_left=img_x,
                        box_top=sy,
                        box_width=img_w,
                        box_height=pic_h,
                    )
                except Exception:
                    continue
                if cap_txt:
                    ctb = slide.shapes.add_textbox(
                        Inches(img_x), Inches(sy + pic_h + 0.04), Inches(img_w), Inches(0.22)
                    )
                    ctf = ctb.text_frame
                    ctf.word_wrap = False
                    ctf.margin_left = ctf.margin_right = ctf.margin_top = ctf.margin_bottom = Inches(0.0)
                    cp_cap = ctf.paragraphs[0]
                    cp_cap.text = cap_txt
                    cp_cap.font.name = FONT_FAMILY
                    cp_cap.font.size = Pt(9.5)
                    cp_cap.font.color.rgb = COLOR_INK_MUTED

    @staticmethod
    def _draw_footnote(
        slide: Slide, footnote: str, *, style: dict[str, Any] | None = None
    ) -> None:
        if not footnote:
            return
        tb = slide.shapes.add_textbox(Inches(0.55), Inches(6.92), Inches(12.23), Inches(0.38))
        tf = tb.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.text = clean_slide_text(footnote)
        p.font.name = FONT_FAMILY
        p.font.size = TYPO_FOOTNOTE
        p.font.color.rgb = COLOR_INK_SUBTLE
        _apply_style_to_paragraph(p, style, apply_runs=False)
