from __future__ import annotations

from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt


SLIDE_WIDTH = Inches(13.333)
SLIDE_HEIGHT = Inches(7.5)

# Division 4 Design System Palette (matches Frontend Light UI + Black Main + Orange Accent)
COLOR_BLACK = RGBColor(17, 17, 17)         # #111111 Primary ink, cover, table header
COLOR_ORANGE = RGBColor(233, 80, 31)       # #E9501F Point accent (restrained)
COLOR_WHITE = RGBColor(255, 255, 255)      # #FFFFFF Slide surface
COLOR_SURFACE = RGBColor(250, 250, 250)    # #FAFAFA Subtle card fill
COLOR_ACCENT_SOFT = RGBColor(255, 243, 238)  # #FFF3EE Orange tint (highlight fill)
COLOR_MUTED_BG = COLOR_SURFACE  # 호환용 별칭
COLOR_BORDER = RGBColor(229, 229, 229)     # #E5E5E5 1px divider
COLOR_BORDER_STRONG = COLOR_BORDER  # 호환용 별칭
COLOR_TEXT_MAIN = RGBColor(17, 17, 17)     # #111111
COLOR_TEXT_SUB = RGBColor(74, 74, 74)      # #4A4A4A
COLOR_TEXT_MUTED = RGBColor(140, 140, 140) # #8C8C8C

# Semantic feedback accents
COLOR_GREEN = COLOR_BLACK  # 긍정도 검정 (웹과 동일, 색 수 최소화)
COLOR_AMBER = COLOR_ORANGE  # 경고도 주황 하나로
COLOR_RED = RGBColor(220, 38, 38)          # #DC2626 Negative / Risk

# Backward-compatible aliases for existing helpers/tests
COLOR_NAVY = COLOR_BLACK
COLOR_TEAL = COLOR_ORANGE
COLOR_CORAL = COLOR_RED
COLOR_SLATE_900 = COLOR_TEXT_MAIN
COLOR_SLATE_700 = COLOR_TEXT_SUB
COLOR_SLATE_500 = COLOR_TEXT_MUTED
COLOR_CARD_BG = COLOR_SURFACE
COLOR_HEADCOPY_BG = COLOR_SURFACE

# 두께·라운드는 한 가지씩 (웹 1px 선, 8px 라운드와 같은 기준)
LINE_PT = 0.75   # 모든 테두리·구분선
RULE_IN = 0.0104  # 사각형으로 그리는 구분선 높이 (1px)
RADIUS_IN = 0.08  # 모든 둥근 도형의 반경

FONT_FAMILY = "Pretendard"

# Division 4 Official Typography Scale (16:9 PPTX pt <-> Web px parity)
TYPO_DISPLAY = Pt(36)             # Cover & Section Divider title (Bold)
TYPO_SECTION = Pt(22)             # Index part titles & Divider subtitle (SemiBold)
TYPO_KPI_VALUE = Pt(22)           # KPI headline numeric figure (Bold/ExtraBold)
TYPO_SLIDE_TITLE = Pt(18)         # Legacy title size
TYPO_ACTION_TITLE = Pt(20)        # Hero Action Title (headcopy <= 44 chars)
TYPO_ACTION_TITLE_LONG = Pt(17.5) # Hero Action Title (longer headcopy)
TYPO_HEADCOPY = Pt(13.5)          # Cover/Divider subtitle
TYPO_PANEL_TITLE = Pt(13.5)       # Chart/Panel/Index row title (Bold)
TYPO_BODY = Pt(12.5)              # Insight bullets & AS-IS/TO-BE text (Medium)
# 장표의 결론(하단 '핵심 발견')은 본문·표보다 커야 한다.
# 위계: TYPO_ACTION_TITLE(헤드카피) > TYPO_INSIGHT(핵심 결론) > TYPO_BODY > TYPO_TABLE_CELL
TYPO_INSIGHT = Pt(13)             # Bottom key-takeaway strip (Bold)
TYPO_TABLE_HEADER = Pt(11.5)      # Table header cells (SemiBold)
TYPO_TABLE_CELL = Pt(11.5)        # Table data cells (Regular)
TYPO_BREADCRUMB = Pt(10)          # Quiet top breadcrumb
TYPO_LABEL = Pt(10.5)             # Labels, KPI labels (SemiBold)
TYPO_FOOTNOTE = Pt(9.5)           # Source footnotes, hyperlinks, page counter (Regular)

SECTION_BADGE_LABELS: dict[str, str] = {
    "0_OVERVIEW": "0. 핵심 요약",
    "1_OWN": "1. 자사 분석",
    "2_MARKET": "2. 시장 분석",
    "3_COMPETITOR": "3. 경쟁사 분석",
    "4_CONSUMER": "4. 소비자 분석",
    "5_SUMMARY_CONCLUSION": "5. 현황 요약 · 결론",
}
