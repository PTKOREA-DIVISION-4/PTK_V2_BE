from __future__ import annotations

from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt


SLIDE_WIDTH = Inches(13.333)
SLIDE_HEIGHT = Inches(7.5)

# Division 4 디자인 토큰 — 프런트엔드와 같은 이름·값 (#105)
# 회색 단계
COLOR_INK = RGBColor(17, 17, 17)           # #111111 본문·제목 (긍정도 이 색: 따로 긍정 색을 두지 않는다)
COLOR_INK_MUTED = RGBColor(74, 74, 74)     # #4A4A4A 보조 글자·라벨
COLOR_INK_SUBTLE = RGBColor(140, 140, 140) # #8C8C8C 출처·각주·빈 값
COLOR_LINE = RGBColor(229, 229, 229)       # #E5E5E5 1px 구분선
COLOR_SURFACE = RGBColor(250, 250, 250)    # #FAFAFA 표 머리·막대 트랙
COLOR_WHITE = RGBColor(255, 255, 255)      # #FFFFFF 장표 바탕
# 의미 색 — 꼭 필요한 곳에만 쓴다
COLOR_EMPHASIS = RGBColor(233, 80, 31)     # #E9501F 묶음에서 가장 중요한 하나 (1위·자사·핵심 지표)
COLOR_NEGATIVE = RGBColor(220, 38, 38)     # #DC2626 감소·부정 반응·잃는 것·위험·오류

# 호환용 별칭 (예전 이름 → 의미 토큰)
COLOR_BLACK = COLOR_INK
COLOR_ORANGE = COLOR_EMPHASIS
COLOR_ACCENT_SOFT = RGBColor(255, 243, 238)  # #FFF3EE (차트 전용 연주황)
COLOR_MUTED_BG = COLOR_SURFACE
COLOR_BORDER = COLOR_LINE
COLOR_BORDER_STRONG = COLOR_LINE
COLOR_TEXT_MAIN = COLOR_INK
COLOR_TEXT_SUB = COLOR_INK_MUTED
COLOR_TEXT_MUTED = COLOR_INK_SUBTLE
COLOR_GREEN = COLOR_INK  # 긍정은 검정
COLOR_AMBER = COLOR_EMPHASIS
COLOR_RED = COLOR_NEGATIVE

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
TYPO_DISPLAY = Pt(38)             # Cover & Section Divider title (Bold)
TYPO_SECTION = Pt(24)             # Index part titles & Divider subtitle (SemiBold)
TYPO_KPI_VALUE = Pt(26)           # KPI headline numeric figure (Bold/ExtraBold)
TYPO_SLIDE_TITLE = Pt(20)         # Legacy title size
TYPO_ACTION_TITLE = Pt(22)        # Hero Action Title (headcopy <= 44 chars)
TYPO_ACTION_TITLE_LONG = Pt(19.5) # Hero Action Title (longer headcopy)
TYPO_HEADCOPY = Pt(14.5)          # Cover/Divider subtitle
TYPO_PANEL_TITLE = Pt(14.5)       # Chart/Panel/Index row title (Bold)
TYPO_BODY = Pt(13.5)              # Insight bullets & AS-IS/TO-BE text (Medium)
# 장표의 결론(하단 '핵심 발견')은 본문·표보다 커야 한다.
# 위계: TYPO_ACTION_TITLE(헤드카피) > TYPO_INSIGHT(핵심 결론) > TYPO_BODY > TYPO_TABLE_CELL
TYPO_INSIGHT = Pt(14.5)           # Bottom key-takeaway strip (Bold)
TYPO_TABLE_HEADER = Pt(12.5)      # Table header cells (SemiBold)
TYPO_TABLE_CELL = Pt(12.5)        # Table data cells (Regular)
TYPO_BREADCRUMB = Pt(10.5)        # Quiet top breadcrumb
TYPO_LABEL = Pt(11.5)             # Labels, KPI labels (SemiBold)
TYPO_FOOTNOTE = Pt(10)            # Source footnotes, hyperlinks, page counter (Regular)

SECTION_BADGE_LABELS: dict[str, str] = {
    "0_OVERVIEW": "0. 핵심 요약",
    "1_OWN": "1. 자사 분석",
    "2_MARKET": "2. 시장 분석",
    "3_COMPETITOR": "3. 경쟁사 분석",
    "4_CONSUMER": "4. 소비자 분석",
    "5_TREND_BENCHMARK": "5. 트렌드 동향 분석",
    "5_SUMMARY_CONCLUSION": "6. 현황 요약 및 결론",
}
