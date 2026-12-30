from __future__ import annotations

import re
from collections import Counter
from typing import Any
from urllib.parse import urlparse

from app.models.collection import DataLabSeries, MediaAsset, RawSourceItem, SnsTopPost
from app.models.factbook import FactItem, SlideDraft
from app.models.project import CompetitorTarget, Project
from app.schemas.common import SectionCode, SummarySplitMode
from app.services.award_case_service import AWARD_CASE_CHANNEL, AWARD_ITEM_LABELS, AWARD_PAGE_KEYS, NO_PUBLIC_DATA
from app.services.brand_exclusion import project_excluded_brands, strip_excluded
from app.services.consumer_voc_service import (
    KEYWORD_MIN_COUNT,
    REPRESENTATIVE_RULE,
    REPRESENTATIVE_RULE_SHORT,
    SMALL_SAMPLE_TOTAL,
    pick_representative,
    rank_voc_keywords,
    reaction_quote,
)
from app.services.creative_analysis_service import SEASON_MEME_CHANNEL, aggregate_scores, select_posts_for_analysis
from app.services.datalab_metrics_service import DataLabMetricsService
from app.services.localization import (
    channel_label,
    classify_web_url,
    is_empty_kpi_value,
    refine_channel,
    site_name,
    localize_system_tokens,
    normalize_percentage_precision,
    trim_to_complete_phrase,
)
from app.services.plain_language import apply_plain_language, strip_middle_dots
from app.services.press_metrics_service import PressMetricsService
from app.services.evidence_map import (
    AI_SUMMARY_METHOD,
    DATA_QUAL,
    DATA_QUANT,
    ELEMENT_BULLETS,
    ELEMENT_CHART,
    ELEMENT_TABLE,
    consumer_ai_reference_sources,
    evidence_group,
    is_voc_source,
)
from app.services.project_labels import market_label
from app.services.sns_ranking_service import SnsRankingService
from app.services.translation_service import KO_QUOTE_KEY, TRANSLATION_MARK
from app.services.text_cleanup import SNS_BLANK_GLYPH_RE, clean_sns_text, strip_blog_chrome

PART_LABELS: dict[str, tuple[str, str]] = {
    SectionCode.OVERVIEW.value: ("PART 0", "핵심 요약"),
    SectionCode.OWN.value: ("PART 1", "자사 분석 (제품·SNS·언론보도)"),
    SectionCode.MARKET.value: ("PART 2", "시장 분석 (규모·수요·플레이어)"),
    SectionCode.COMPETITOR.value: ("PART 3", "경쟁사 분석 (1:1 심층·SNS·마케팅 근거)"),
    SectionCode.CONSUMER.value: ("PART 4", "소비자 분석 (타깃·자사 반응 원인·브랜드 인식)"),
    SectionCode.TREND_BENCHMARK.value: ("PART 5", "트렌드 동향 분석 (타겟·유사 카테고리 성공 사례)"),
    SectionCode.SUMMARY_CONCLUSION.value: ("PART 6", "종합 요약 · 전략 방향 · 출처"),
}

MARKETING_6_AXES: tuple[tuple[str, list[str]], ...] = (
    ("디지털 캠페인", ["캠페인", "광고", "영상", "브랜드필름", "tv", "모델"]),
    ("온라인 이벤트", ["이벤트", "프로모션", "할인", "기획전", "증정", "라이브"]),
    ("소셜 콘텐츠", ["인스타", "유튜브", "릴스", "쇼츠", "sns", "공식 계정"]),
    ("인플루언서 협업", ["협업", "협찬", "크리에이터", "인플루언서", "유튜버", "앰버서더"]),
    ("입소문, 커뮤니티", ["후기", "커뮤니티", "블로그", "카페", "입소문", "바이럴"]),
    ("미디어, 홍보", ["보도", "뉴스", "팝업", "기사", "런칭", "언론"]),
)

# 인스타그램·유튜브 외에 자사 TOP 5 장표를 따로 만드는 플랫폼 (게시물이 있을 때만)
GLOBAL_OWN_SNS_PLATFORMS = ("TIKTOK", "X", "FACEBOOK")
SNS_PLATFORM_KO = {"INSTAGRAM": "인스타그램", "YOUTUBE": "유튜브", "TIKTOK": "틱톡", "X": "X", "FACEBOOK": "페이스북"}


def voc_quote_text(src: RawSourceItem) -> str:
    """장표 인용문: 해외 원문은 한국어 번역에 (번역) 표시, 그 밖에는 원문 인용."""
    ko = (src.metadata_json or {}).get(KO_QUOTE_KEY) if isinstance(src.metadata_json, dict) else None
    if ko:
        return f"{TRANSLATION_MARK} {ko}"
    # 블로그 화면 문구·블로그 이름이 섞인 발췌는 지우고 인용한다 (#154)
    return strip_blog_chrome(src.evidence_quote) or src.title or ""


def voc_reaction_text(src: RawSourceItem) -> str:
    """대표 발화 인용: 원문과 대조해 확인된 반응 문장이 있으면 그것, 없으면 기본 인용문 (#154)."""
    return reaction_quote(src) or voc_quote_text(src)


def voc_full_text(src: RawSourceItem) -> str:
    """펼쳐 보기용 전문: 번역이 있으면 번역 뒤에 원문을 붙인다."""
    ko = (src.metadata_json or {}).get(KO_QUOTE_KEY) if isinstance(src.metadata_json, dict) else None
    original = strip_blog_chrome(src.evidence_quote or src.content) or src.title or ""
    if ko:
        return f"{TRANSLATION_MARK} {ko} (원문: {original})"
    return original


def score_to_marketing_grade(score: int) -> str:
    return {5: "최상", 4: "우수", 3: "보통", 2: "약함", 1: "미미"}.get(max(1, min(5, int(score))), "미미")


def _extract_source_images(sources: list[RawSourceItem], *, limit: int = 2) -> list[dict[str, Any]]:
    """Collect archived DOCUMENT_IMAGE / SNS_THUMBNAIL paths attached to RawSourceItems."""
    out: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for s in sources:
        for m in getattr(s, "media_assets", None) or []:
            lp = getattr(m, "local_path", None)
            if not lp or not getattr(m, "is_valid", True) or lp in seen_paths:
                continue
            seen_paths.add(lp)
            out.append(
                {
                    "local_path": lp,
                    "caption": smart_truncate(clean_slide_text(getattr(m, "caption", None) or s.title), 46),
                    "source_url": s.source_url,
                    "channel": channel_label(s.channel),
                }
            )
            if len(out) >= limit:
                return out
    return out


_JARGON_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("단일 분석 타겟:", ""),
    ("단일 분석 타겟 :", ""),
    ("단일 분석 타겟", "분석 대상"),
    ("단일 브랜드·제품 원칙:", ""),
    ("단일 브랜드·제품 원칙", "주력 제품 기준"),
    ("단일 브랜드·단일 주력 제품 원칙 적용", "브랜드·주력 제품 기준"),
    ("비교 경쟁 세트", "주요 경쟁사"),
    ("경쟁 세트", "주요 경쟁사"),
    ("수집·검증 원천", "조사 출처"),
    ("관찰된 특징", "핵심 발견"),
    ("트랙 분기:", ""),
    ("트랙 분기", "분석 방향"),
    ("확인 못 함 (원문 수치 구조화)", "-"),
    ("확인 못 함 (원문 구조화 필요)", "-"),
    ("확인 못 함 (수집 원문 부족 — 추가 리서치 권장)", ""),
    ("확인 못 함 (공식 계정 URL 또는 기간 내 게시물 부족)", ""),
    ("제공된 자료에 따르면", ""),
    ("수집된 자료에 따르면", ""),
)

# 실질 명사(체언) 자체가 '함/음/임'으로 끝나는 단어는 동사/형용사 명사형과 구분해 유지한다.
_REAL_NOUN_M_WHITELIST: frozenset[str] = frozenset(
    {
        "포함", "결함", "경험", "쏠림", "흐름", "움직임", "책임", "모임", "믿음", "묶음",
        "느낌", "부담", "가감", "보람", "바램", "바람", "위임", "사임", "전임", "신임",
        "선임", "담임", "후임", "취임", "마음", "음식", "이름", "그림", "도움", "기쁨",
        "아쉬움", "어려움", "가벼움", "무거움", "부드러움",
    }
)

_ENDING_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:할\s+수|수)\s*(?:있다|있습니다|있음)(?=\.?\s*$)"), "가능"),
    (re.compile(r"(?:할\s+수|수)\s*(?:없다|없습니다|없음)(?=\.?\s*$)"), "불가"),
    (re.compile(r"(격차|차이|비중|규모|영향)(?:가|이)?\s*(?:더\s*)?(?:크다|큽니다|큼)(?=\.?\s*$)"), r"\1 확대"),
    (re.compile(r"더\s*(?:크다|큽니다|큼)(?=\.?\s*$)"), "격차 확대"),
    (re.compile(r"(?:로|으로)\s+(?:바꾼다|바꿉니다|바꾸다|바꿈)(?=\.?\s*$)"), " 전환"),
    (re.compile(r"([가-힣]+)(?:을|를)\s+(?:바꾼다|바꿉니다|바꾸다|바꿈)(?=\.?\s*$)"), r"\1 전환"),
    (re.compile(r"(?:바꾼다|바꿉니다|바꾸다|바꿈)(?=\.?\s*$)"), "전환"),
    (re.compile(r"불가(?:하다|합니다|함)(?=\.?\s*$)"), "불가"),
    (re.compile(r"필요(?:하다|합니다|함)(?=\.?\s*$)"), "필요"),
    (re.compile(r"시급(?:하다|합니다|함)(?=\.?\s*$)"), "시급"),
    (re.compile(r"가능(?:하다|합니다|함)(?=\.?\s*$)"), "가능"),
    (re.compile(r"중요(?:하다|합니다|함)(?=\.?\s*$)"), "핵심 과제"),
    (re.compile(r"유효(?:하다|합니다|함)(?=\.?\s*$)"), "유효 전략"),
    (re.compile(r"부족(?:하다|합니다|함)(?=\.?\s*$)"), "부족"),
    (re.compile(r"다양(?:하다|합니다|함)(?=\.?\s*$)"), "다양한 구성"),
    (re.compile(r"뚜렷(?:하다|합니다|함)(?=\.?\s*$)"), "선명한 양상"),
    (re.compile(r"우세(?:하다|합니다|함)(?=\.?\s*$)"), "우위"),
    (re.compile(r"양호(?:하다|합니다|함)(?=\.?\s*$)"), "양호"),
    (re.compile(r"저조(?:하다|합니다|함)(?=\.?\s*$)"), "저조"),
    (re.compile(r"미미(?:하다|합니다|함)(?=\.?\s*$)"), "미미"),
    (re.compile(r"차지(?:한다|합니다|함)(?=\.?\s*$)"), "점유"),
    (re.compile(r"못(?:한다|합니다|함)(?=\.?\s*$)"), "불가"),
    (re.compile(r"에\s*달(?:한다|합니다|함)(?=\.?\s*$)"), " 기록"),
    (re.compile(r"(?:근거|자료|데이터|사례|정보)(?:가|이)?\s*(?:없다|없습니다|없음)(?=\.?\s*$)"), "근거 미확인"),
    (re.compile(r"([가-힣]+)(?:가|이)\s*(?:없다|없습니다|없음)(?=\.?\s*$)"), r"\1 부재"),
    (re.compile(r"([가-힣]+)(?:가|이)\s*(?:있다|있습니다|있음)(?=\.?\s*$)"), r"\1 보유"),
    (re.compile(r"(?:있다|있습니다|있음)(?=\.?\s*$)"), "존재"),
    (re.compile(r"(?:없다|없습니다|없음)(?=\.?\s*$)"), "부재"),
    (re.compile(r"(?:로|으로)\s*분석(?:된다|됩니다|됨)(?=\.?\s*$)"), " 분석"),
    (re.compile(r"(?:로|으로)\s*확인(?:된다|됩니다|됨)(?=\.?\s*$)"), " 확인"),
    (re.compile(r"(?:로|으로)\s*추정(?:된다|됩니다|됨)(?=\.?\s*$)"), " 추정"),
    (re.compile(r"(?:로|으로)\s*집계(?:된다|됩니다|됨)(?=\.?\s*$)"), " 집계"),
    (re.compile(r"(?:로|으로)\s*판단(?:된다|됩니다|됨)(?=\.?\s*$)"), " 판단"),
    (re.compile(r"(?:로|으로)\s*예상(?:된다|됩니다|됨)(?=\.?\s*$)"), " 전망"),
    (re.compile(r"(?:로|으로)\s*해석(?:된다|됩니다|됨)(?=\.?\s*$)"), " 해석"),
    (re.compile(r"(?:가|이)?\s*요구(?:된다|됩니다|됨)(?=\.?\s*$)"), " 필요"),
    (re.compile(r"분석(?:된다|됩니다|됨)(?=\.?\s*$)"), "분석"),
    (re.compile(r"확인(?:된다|됩니다|됨)(?=\.?\s*$)"), "확인"),
    (re.compile(r"추정(?:된다|됩니다|됨)(?=\.?\s*$)"), "추정"),
    (re.compile(r"집계(?:된다|됩니다|됨)(?=\.?\s*$)"), "집계"),
    (re.compile(r"판단(?:된다|됩니다|됨)(?=\.?\s*$)"), "판단"),
    (re.compile(r"예상(?:된다|됩니다|됨)(?=\.?\s*$)"), "전망"),
    (re.compile(r"해석(?:된다|됩니다|됨)(?=\.?\s*$)"), "해석"),
    (re.compile(r"([가-힣]+)(?:를|을)?\s*보(?:인다|입니다|임)(?=\.?\s*$)"), r"\1 양상"),
    (re.compile(r"보(?:인다|입니다|임)(?=\.?\s*$)"), "관측"),
    (re.compile(r"나타(?:난다|납니다|남)(?=\.?\s*$)"), "관측"),
    (re.compile(r"([가-힣]+)(?:가|이)\s*더\s*높(?:다|습니다|음)(?=\.?\s*$)"), r"\1 우위"),
    (re.compile(r"([가-힣]+)(?:가|이)\s*높(?:다|습니다|음)(?=\.?\s*$)"), r"\1 고수준"),
    (re.compile(r"([가-힣]+)(?:가|이)\s*낮(?:다|습니다|음)(?=\.?\s*$)"), r"\1 저조"),
    (re.compile(r"높(?:다|습니다|음)(?=\.?\s*$)"), "고수준"),
    (re.compile(r"낮(?:다|습니다|음)(?=\.?\s*$)"), "저조"),
    (re.compile(r"(?:크다|큽니다|큼)(?=\.?\s*$)"), "규모 확대"),
    (re.compile(r"적(?:다|습니다|음)(?=\.?\s*$)"), "소규모"),
    (re.compile(r"많(?:다|습니다|음)(?=\.?\s*$)"), "다수"),
)

_SINO_HADA_DOEDA_RE = re.compile(r"([가-힣]{2,})(?:된다|됩니다|됨|한다|합니다|함)(?=\.?\s*$)")
_COPULA_IM_RE = re.compile(r"([가-힣]{2,})(?:이다|입니다|임)(?=\.?\s*$)")
_FORBIDDEN_VERBAL_M_TAIL_RE = re.compile(
    r"(?:^|\s)([가-힣]*(?:함|됨|임|큼|바꿈|있음|없음|높음|낮음|보임|나타남|달함|많음|적음|한다|된다|이다|다))(?=[.!?]?\s*$)"
)


def _enforce_clause_nominal_ending(clause: str) -> str:
    """단일 문장/절 끝의 '~다/~함/~음/~됨/~임/~큼/~바꿈'을 순수 명사(체언) 종결로 변환한다."""
    t = clause.strip()
    if not t:
        return ""
    for pat, repl in _ENDING_REPLACEMENTS:
        if pat.search(t):
            t = pat.sub(repl, t).strip()
            break
    else:
        last_tok = t.rstrip(".").split()[-1] if t.rstrip(".").split() else ""
        if last_tok not in _REAL_NOUN_M_WHITELIST:
            if _SINO_HADA_DOEDA_RE.search(t):
                t = _SINO_HADA_DOEDA_RE.sub(r"\1", t).strip()
            elif _COPULA_IM_RE.search(t):
                t = _COPULA_IM_RE.sub(r"\1", t).strip()
    if t.endswith(".") and not t.endswith("..") and not re.search(r"\d\.$", t):
        t = t[:-1].rstrip()
    return re.sub(r"[ \t]{2,}", " ", t).strip()


def enforce_nominal_ending(text: str | None) -> str:
    """문장(복문 포함)의 끝을 순수 체언/명사구 종결형으로 통일한다."""
    t = (text or "").strip()
    if not t or t.startswith(("http://", "https://")):
        return t
    # 줄바꿈이 있는 경우 각 줄과 각 문장('.', '. ') 단위를 모두 명사 종결로 다듬는다
    out_lines: list[str] = []
    for line in t.split("\n"):
        clauses = re.split(r"(?<=[가-힣A-Za-z0-9%\)])\.\s+", line.strip())
        converted = [_enforce_clause_nominal_ending(c) for c in clauses if c.strip()]
        out_lines.append(". ".join(c for c in converted if c))
    return "\n".join(out_lines).strip()


def find_verbal_nominal_endings(text: str | None) -> list[str]:
    """문장 끝에 남은 금지 어미('~다', '~함', '~음', '~됨', '~임', '~큼', '~바꿈') 탐지 (검증/테스트용)."""
    if not text or str(text).strip().startswith(("http://", "https://")):
        return []
    hits: list[str] = []
    for line in str(text).split("\n"):
        for clause in re.split(r"(?<=[가-힣A-Za-z0-9%\)])\.\s+", line.strip()):
            c = clause.strip().rstrip(".")
            if not c:
                continue
            last_tok = c.split()[-1]
            if last_tok in _REAL_NOUN_M_WHITELIST:
                continue
            m = _FORBIDDEN_VERBAL_M_TAIL_RE.search(c)
            if m:
                hits.append(m.group(1))
    return hits


def _format_publisher_or_host(raw: str | None) -> str:
    s = clean_slide_text(raw)
    if not s:
        return "-"
    if s.startswith("http://") or s.startswith("https://"):
        try:
            host = urlparse(s).netloc.replace("www.", "")
            return host or "-"
        except Exception:
            return "-"
    return s


def _fmt_kr_num(n: int | float) -> str:
    val = int(round(n))
    if val >= 100_000_000:
        return f"{val / 100_000_000:.1f}억"
    if val >= 1_000_000:
        return f"{round(val / 10_000):,}만"
    if val >= 10_000:
        return f"{val / 10_000:.1f}만"
    return f"{val:,}"


OWN_CHANNEL_HEADERS = [
    "플랫폼",
    "계정 핸들",
    "팔로워/구독자",
    "인기 게시물 평균 조회",
    "팔로워 대비",
    "집계 기준",
]


def own_channel_view_cells(posts: list[Any], followers: int) -> list[str]:
    """1-4 카드용 [평균 조회, 팔로워 대비 배수, 집계 기준] — 조회 데이터가 없으면 '-'."""
    views = [int(getattr(p, "views", 0) or 0) for p in posts]
    views = [v for v in views if v > 0]
    if not views:
        return ["-", "-", "-"]
    avg = sum(views) / len(views)
    ratio = "-"
    if followers > 0:
        r = avg / followers
        ratio = f"{r:,.0f}배" if r >= 10 else (f"{r:.1f}배" if r >= 1 else f"{r:.2f}배")
    basis = f"인기 게시물 {len(views)}건 · 최고 {_fmt_kr_num(max(views))}회"
    return [f"{_fmt_kr_num(avg)}회", ratio, basis]


# 예전 버전이 각주에 자동으로 넣던 팀 이름 문구. 문장 전체가 이 문구와 똑같을 때만
# 지금 기본값("PTKOREA")으로 바꿔 보여 준다. 사용자가 직접 쓴 글은 건드리지 않는다.
LEGACY_AUTO_FOOTNOTE_RE = re.compile(
    r"PTKOREA\s+(?:DIVISION\s*4\s*·\s*FACTBOOK\s*\|\s*[^|]*|Division\s*4\s+Factbook)"
)


def replace_legacy_auto_footnote(text: str | None) -> str | None:
    """Swap only the old auto-generated footnote for the current default; leave user text alone."""
    if text and LEGACY_AUTO_FOOTNOTE_RE.fullmatch(text.strip()):
        return "PTKOREA"
    return text


_CIRCLED_NUM_RE = re.compile(r"[\u2460-\u2473\u24ea-\u24ff\u2776-\u2793]\s*")


def clean_slide_text(text: str | None) -> str:
    """Remove markdown emphasis and perplexity citation brackets while keeping URLs and signs intact."""
    if not text:
        return ""
    cleaned = SNS_BLANK_GLYPH_RE.sub("", text)  # 인스타 빈 글자 들여쓰기 (렌더 단계 정리)
    cleaned = _CIRCLED_NUM_RE.sub("", cleaned)  # ①❶➀ 같은 원 번호 기호는 쓰지 않는다 (#105)
    cleaned = cleaned.replace("\xa0", " ").replace("**", "").replace("__", "").replace("`", "")
    cleaned = re.sub(r"\[(\d{1,2})\](?=\s|$|[.,;:\)])", "", cleaned)
    cleaned = cleaned.replace("###", "").replace("##", "").replace("# ", "")
    cleaned = re.sub(r"\.{2,}", "…", cleaned)
    cleaned = strip_middle_dots(cleaned)
    cleaned = re.sub(r"\r\n?", "\n", cleaned)
    cleaned = re.sub(r"[ \t]*\n+[ \t]*", "\n", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
    return cleaned


def polish_korean_ppt_style(text: str | None, *, convert_endings: bool = True) -> str:
    """Replace AI/system jargon and convert prose ~다/~함/~음 endings to pure PPT noun endings."""
    t = clean_slide_text(text)
    if not t:
        return ""
    if t.startswith("http://") or t.startswith("https://"):
        return t
    for old, new in _JARGON_REPLACEMENTS:
        if old in t:
            t = t.replace(old, new)
    t = re.sub(r"[ \t]{2,}", " ", t).strip()
    if convert_endings and t:
        t = enforce_nominal_ending(t)
    return t


def smart_truncate(text: str | None, max_len: int) -> str:
    """Trim text cleanly at a sentence/clause/word boundary without leaving awkward ellipsis fragments."""
    t = clean_slide_text(text)
    if len(t) <= max_len:
        return t
    return trim_to_complete_phrase(t, max_len)


def drop_mostly_empty_columns(
    table: dict[str, Any] | None, *, threshold: float = 0.80, is_appendix: bool = False
) -> dict[str, Any] | None:
    """Drop columns (other than the first key column) whose missing/empty ratio exceeds threshold."""
    if is_appendix or not isinstance(table, dict):
        return table
    headers = list(table.get("headers") or [])
    rows = [r for r in (table.get("rows") or []) if isinstance(r, list)]
    if len(headers) < 3 or not rows:
        return table
    keep_indices = [0]
    for c_idx in range(1, len(headers)):
        missing = sum(
            1
            for r in rows
            if c_idx >= len(r) or str(r[c_idx] or "").strip() in {"", "-", "확인 못 함", "미확인", "없음"}
        )
        if (missing / len(rows)) < threshold:
            keep_indices.append(c_idx)
    if len(keep_indices) == len(headers) or len(keep_indices) < 2:
        return table
    return {
        "headers": [headers[i] for i in keep_indices],
        "rows": [[r[i] if i < len(r) else "-" for i in keep_indices] for r in rows],
    }


def format_post_metrics_caption(p: SnsTopPost) -> str:
    """Format compact, non-wrapping Korean engagement metrics for executive slides."""
    # 인스타그램 사진 게시물은 조회수가 공개되지 않는다 → 줄마다 지표 모양이 같도록 "조회 -" 로 둔다
    parts: list[str] = [f"조회 {_fmt_kr_num(p.views)}" if p.views > 0 else "조회 -"]
    parts.append(f"좋아요 {_fmt_kr_num(p.likes)}")
    parts.append(f"댓글 {_fmt_kr_num(p.comments)}")
    return "\u2003".join(parts)


def facts_to_bullets(
    facts: list[FactItem], *, limit: int = 3, fallback_claim: str
) -> list[dict[str, Any]]:
    bullets: list[dict[str, Any]] = []
    seen_claims: set[str] = set()
    for f in facts:
        claim = smart_truncate(polish_korean_ppt_style(f.claim_text), 115)
        if not claim or claim in seen_claims:
            continue
        seen_claims.add(claim)
        bullets.append(
            {
                "claim": claim,
                "evidence_quote": smart_truncate(clean_slide_text(f.evidence_quote), 95) or None,
                "source_name": f.source_name,
                "source_url": f.source_url,
                "fact_id": f.id,
            }
        )
        if len(bullets) >= limit:
            break
    if not bullets:
        bullets.append(
            {
                "claim": polish_korean_ppt_style(fallback_claim),
                "evidence_quote": None,
                "source_name": None,
                "source_url": None,
                "fact_id": None,
            }
        )
    return bullets


# 장표 유형별 본문 구성 규칙 (#39).
# 같은 숫자를 KPI·표·차트에 반복하지 않도록, 아래 유형은 LLM 응답이 표·KPI 를 돌려줘도 최종 장표에서 뺀다.
TABLE_FREE_SLIDE_TYPES: frozenset[str] = frozenset(
    {
        "OWN_PROFILE",  # KPI 카드와 같은 수치를 반복
        "OWN_CREATOR_COLLABS",  # 썸네일 카드로 대체
        "MARKET_DEMAND_TREND",  # 3-1 과 같은 SoS·증감 표 → 차트 피크 주석으로 대체
        "COMPETITOR_MATRIX",  # SoS 를 KPI·표·차트로 3번 반복
        "COMPETITOR_MARKETING_6",  # 히트맵과 중복 (셀 근거는 히트맵 메타데이터로 이동)
        "COMPETITOR_MARKETING_DETAIL",  # 케이스 보드가 같은 내용을 보여줌
        "CONSUMER_VOC",  # 채널 비중은 막대 차트로 대체
        "CONSUMER_TRENDS_SOCIAL",  # 해시태그 3갈래 비주얼과 중복
    }
)
KPI_FREE_SLIDE_TYPES: frozenset[str] = frozenset(
    {
        "COMPETITOR_MATRIX",
        "CONSUMER_VOC",
    }
)


def apply_slide_layout_policy(slide: SlideDraft) -> SlideDraft:
    """Strip tables/KPIs that duplicate the slide's chart or cards (see TABLE_FREE_SLIDE_TYPES)."""
    if slide.slide_type in TABLE_FREE_SLIDE_TYPES:
        slide.table_json = None
    if slide.slide_type in KPI_FREE_SLIDE_TYPES:
        slide.kpi_cards_json = []
    return slide


def _clean_and_localize(text: str | None, *, convert_endings: bool = True) -> str:
    s = polish_korean_ppt_style(text, convert_endings=convert_endings)
    s = localize_system_tokens(s)
    return normalize_percentage_precision(s)


# 장표의 빈 값은 '-' 하나로 쓴다 (사용자 지시 2026-11-30). 아래 문구는 모두 '-' 로 바꾼다.
MISSING_VALUE_MARKERS: frozenset[str] = frozenset(
    {
        "-", "–", "—", "확인 못 함", "확인못함", "미확인", "확인 불가", "확인불가", "n/a", "na", "none", "null",
        "데이터 없음", "데이터 찾지 못함", "자료 없음", "정보 없음", "수집 0건", "결과 없음", "해당 없음 (미확인)",
    }
)


def is_missing_value(text: Any) -> bool:
    """빈 칸·'확인 못 함'·'N/A' 처럼 실제 값이 없는 표기인지."""
    t = re.sub(r"\s+", " ", str(text or "")).strip().strip("·:").strip()
    if not t:
        return True
    low = t.lower()
    if low in MISSING_VALUE_MARKERS:
        return True
    # '확인 못 함 (사유)' 처럼 사유가 붙은 표기
    return bool(re.match(r"^(확인 ?못 ?함|미확인|확인 ?불가|데이터 (없음|찾지 못함))\s*[\(\[]", t))


def normalize_missing_cell(text: Any) -> str:
    """빈 값 표기를 '-' 로 통일하고, 값이 있으면 그대로 돌려준다."""
    return "-" if is_missing_value(text) else str(text)


# 장표 내용에 검색량(데이터랩) 지표가 하나라도 있는지 보는 단어.
_SEARCH_METRIC_WORDS = ("검색", "데이터랩", "SoS", "쇼핑 클릭", "쇼핑 관심")


def _slide_uses_search_metrics(slide: SlideDraft) -> bool:
    """차트·핵심 지표·본문·표 어디에든 데이터랩 검색 지표가 쓰였는지."""
    if any(str(a.get("asset_type") or "").startswith("DATALAB") for a in (slide.visual_assets_json or [])):
        return True
    texts: list[str] = [slide.headcopy or ""]
    for k in slide.kpi_cards_json or []:
        texts += [str(k.get("label") or ""), str(k.get("basis") or ""), str(k.get("delta") or "")]
    for b in slide.bullets_json or []:
        texts += [str(b.get("claim") or ""), str(b.get("quote") or "")]
    table = slide.table_json or {}
    texts += [str(h) for h in (table.get("headers") or [])]
    blob = " ".join(texts)
    return any(w in blob for w in _SEARCH_METRIC_WORDS)


def align_footnote_with_content(slide: SlideDraft) -> None:
    """장표에 검색 지표가 없는데 각주에 데이터랩 출처·산출 기준이 남아 있으면 그 부분만 뺀다.

    처음 장표 틀에는 검색 점유율 지표가 있었지만 AI 가 실적 지표로 바꾼 경우처럼,
    본문과 맞지 않는 출처 설명이 남지 않게 한다.
    """
    fn = slide.footnote or ""
    if "데이터랩" not in fn or _slide_uses_search_metrics(slide):
        return
    parts = [p.strip() for p in fn.split("|")]
    kept: list[str] = []
    for part in parts:
        if "상대지수" in part or part.startswith("기간:"):
            continue
        part = re.sub(r"\s*및\s*(네이버\s*)?데이터랩", "", part)
        part = re.sub(r"(네이버\s*)?데이터랩\s*및\s*", "", part)
        part = re.sub(r"(네이버\s*)?데이터랩(\s*\([^)]*\))?", "", part).strip()
        if part in ("", "출처:"):
            continue
        kept.append(part)
    slide.footnote = " | ".join(kept) if kept else "출처: 웹 리서치"


def sanitize_slide_draft(slide: SlideDraft) -> SlideDraft:
    """Apply clean_slide_text, localization, precision normalization, and empty-KPI/column hygiene."""
    apply_slide_layout_policy(slide)
    # 전문 용어 → 쉬운 말 (AI 문장·고정 문구 모두). 글자 수 제한보다 먼저 적용해 바뀐 길이로 자른다
    apply_plain_language(slide)
    slide.title = smart_truncate(_clean_and_localize(slide.title, convert_endings=False), 120)
    slide.headcopy = _clean_and_localize(slide.headcopy)[:220]
    slide.footnote = (
        normalize_percentage_precision(localize_system_tokens(clean_slide_text(slide.footnote)))[:480]
        if slide.footnote
        else None
    )
    align_footnote_with_content(slide)
    if slide.bullets_json:
        slide.bullets_json = [
            {
                **b,
                "claim": smart_truncate(_clean_and_localize(b.get("claim")), 110),
                "evidence_quote": smart_truncate(_clean_and_localize(b.get("evidence_quote")), 100)
                or None,
                "source_name": smart_truncate(localize_system_tokens(b.get("source_name")), 40) or None,
            }
            for b in slide.bullets_json
        ]
    if slide.kpi_cards_json:
        filtered_kpis: list[dict[str, Any]] = []
        for k in slide.kpi_cards_json:
            val = normalize_percentage_precision(localize_system_tokens(clean_slide_text(k.get("value"))))[:26]
            if is_empty_kpi_value(val):
                continue
            filtered_kpis.append(
                {
                    **k,
                    "label": _clean_and_localize(k.get("label"), convert_endings=False)[:28],
                    "value": val,
                    "delta": normalize_percentage_precision(localize_system_tokens(clean_slide_text(k.get("delta"))))[:34] or None,
                    "basis": localize_system_tokens(clean_slide_text(k.get("basis")))[:KPI_BASIS_MAX] or None,
                }
            )
        slide.kpi_cards_json = filtered_kpis
    if slide.table_json and isinstance(slide.table_json, dict):
        is_app = slide.slide_type == "APPENDIX_SOURCES"
        is_verbatim_quote_tbl = slide.slide_type == "CONSUMER_VOC_VOICES"
        rows = slide.table_json.get("rows") or []
        polished_rows = []
        for row in rows:
            if not isinstance(row, list):
                continue
            row_cells: list[str] = []
            for c_idx, cell in enumerate(row):
                raw_s = str(cell)
                if raw_s.startswith(("http://", "https://")):
                    row_cells.append(raw_s)
                    continue
                is_quote_cell = is_verbatim_quote_tbl or raw_s.lstrip().startswith(("[", "\"", "'", "“", "‘"))
                should_convert = (not is_app) and (not is_quote_cell) and c_idx > 0
                row_cells.append(_clean_and_localize(raw_s, convert_endings=should_convert))
            polished_rows.append(row_cells)
        if not is_app:
            polished_rows = [
                [cell if c_idx == 0 else normalize_missing_cell(cell) for c_idx, cell in enumerate(row)]
                for row in polished_rows
            ]
        normalized_tbl = {
            "headers": [localize_system_tokens(str(h)) for h in (slide.table_json.get("headers") or [])],
            "rows": polished_rows,
        }
        slide.table_json = drop_mostly_empty_columns(normalized_tbl, is_appendix=is_app)
    if slide.as_is_to_be_json and isinstance(slide.as_is_to_be_json, dict):
        a2b = slide.as_is_to_be_json
        slide.as_is_to_be_json = {
            **a2b,
            "as_is_points": [_clean_and_localize(x) for x in (a2b.get("as_is_points") or []) if clean_slide_text(x)],
            "key_issues": [_clean_and_localize(x) for x in (a2b.get("key_issues") or []) if clean_slide_text(x)],
            "to_be_directions": [_clean_and_localize(x) for x in (a2b.get("to_be_directions") or []) if clean_slide_text(x)],
        }
    return slide


def make_section_divider(
    *,
    project_id: str,
    section_code: str,
    order: int,
    part_title: str,
    subtitle: str,
    slide_topics: list[str],
    kpi_chips: list[dict[str, Any]],
    footnote: str,
) -> SlideDraft:
    del slide_topics, kpi_chips
    return SlideDraft(
        project_id=project_id,
        section_code=section_code,
        slide_order=order,
        slide_type="SECTION_DIVIDER",
        title=part_title,
        headcopy=subtitle,
        kpi_cards_json=[],
        bullets_json=[],
        footnote=footnote,
    )


def recompute_index_slide(deck: list[SlideDraft]) -> None:
    """Update slide_order sequentially (1..N) and populate concise INDEX table with exact page ranges."""
    for idx, slide in enumerate(deck, start=1):
        slide.slide_order = idx

    index_slide = next((s for s in deck if s.slide_type == "INDEX"), None)
    if index_slide is None:
        return

    has_cover = any(s.slide_type == "COVER" for s in deck)
    page_offset = 0 if has_cover else 1

    ranges: dict[str, tuple[int, int, int, list[str]]] = {}
    for s in deck:
        if s.slide_type in {"COVER", "INDEX"}:
            continue
        pdf_page = s.slide_order + page_offset
        sec = s.section_code
        if sec not in ranges:
            ranges[sec] = (pdf_page, pdf_page, 1, [s.title])
        else:
            start_p, _, cnt, titles = ranges[sec]
            if s.slide_type != "SECTION_DIVIDER":
                titles.append(s.title)
            ranges[sec] = (start_p, pdf_page, cnt + 1, titles)

    rows: list[list[str]] = []
    for sec_enum in SectionCode:
        sec_code = sec_enum.value
        if sec_code not in ranges:
            continue
        part_tag, part_desc = PART_LABELS[sec_code]
        start_p, end_p, cnt, _ = ranges[sec_code]
        page_str = f"p.{start_p}" if start_p == end_p else f"p.{start_p} ~ p.{end_p}"
        rows.append([part_tag, part_desc, f"{cnt}장", page_str])

    total_pdf_pages = len(deck) + page_offset
    index_slide.title = "목차"
    index_slide.headcopy = f"총 {total_pdf_pages}페이지 구성"
    index_slide.kpi_cards_json = []
    index_slide.table_json = {
        "headers": ["PART", "핵심 분석 영역", "장표 수", "페이지"],
        "rows": rows,
    }
    index_slide.bullets_json = []


# KPI 카드 아래 '범위, 기간, 출처' 설명 최대 길이 (합성·정리 단계 공통)
KPI_BASIS_MAX = 48

# 링크를 붙이지 않는 출처 (내부 집계·검색 지표라 원문 URL 이 없다)
_NON_LINK_SOURCE_TOKENS = (
    "데이터랩",
    "datalab",
    "조사 설계",
    "조사 계획",
    "qc",
    "팩트북",
    "입력값",
    "확인 못 함",
    "결과 없음",
    "pressmetrics",
)


def normalize_source_url(url: Any) -> str:
    """수집 URL 과 대조하기 위한 비교 키. 스킴·www·끝 슬래시·#조각·utm 파라미터 차이는 같은 문서로 본다."""
    raw = str(url or "").strip()
    if not raw.startswith(("http://", "https://")):
        return ""
    parsed = urlparse(raw)
    host = parsed.netloc.lower().removeprefix("www.")
    if not host:
        return ""
    query = "&".join(
        q for q in parsed.query.split("&") if q and not q.lower().startswith("utm_")
    )
    key = f"{host}{parsed.path.rstrip('/')}"
    return f"{key}?{query}" if query else key


def _is_non_link_source(name: Any) -> bool:
    low = str(name or "").lower()
    return any(tok in low for tok in _NON_LINK_SOURCE_TOKENS)


def attach_verified_source_urls(
    slides: list[SlideDraft],
    sources: list[RawSourceItem],
    sns_posts: list[SnsTopPost],
    facts: list[FactItem] | None = None,
) -> None:
    """bullet·KPI 출처 링크를 실제 수집한 URL(원문·인용·SNS·팩트)과 일치할 때만 남긴다.

    정확한 출처를 모르면 링크를 비운다. 같은 섹션의 다른 링크를 돌려 붙이거나
    여러 후보 중 하나를 임의로 고르지 않는다 (눌렀을 때 무관한 문서가 열리는 것 방지).
    """
    known: dict[str, str] = {}

    def _remember(u: Any) -> str:
        key = normalize_source_url(u)
        if key:
            known.setdefault(key, str(u).strip())
        return key

    # (섹션, 채널) → 그 채널의 서로 다른 URL. 하나뿐일 때만 출처명으로 매칭한다
    urls_by_channel_sec: dict[tuple[str, str], list[str]] = {}

    def _add_channel_url(sec: str, ch: str, u: str) -> None:
        lst = urls_by_channel_sec.setdefault((sec, ch), [])
        if u not in lst:
            lst.append(u)

    for src in sources:
        candidates: list[str] = []
        if src.source_url and src.source_url.startswith("http"):
            candidates.append(src.source_url.strip())
        meta = src.metadata_json or {}
        if isinstance(meta, dict):
            for cit in meta.get("citations") or []:
                c_str = str(cit).strip()
                if c_str.startswith("http"):
                    candidates.append(c_str)
        for u in candidates:
            if _remember(u):
                _add_channel_url(src.section_code, src.channel.lower(), u)

    for post in sns_posts:
        if post.post_url and post.post_url.startswith("http"):
            u = post.post_url.strip()
            if _remember(u):
                sec = SectionCode.OWN.value if post.owner_type == "OWN" else SectionCode.COMPETITOR.value
                _add_channel_url(sec, post.platform.lower(), u)

    fact_url_by_id: dict[str, str] = {}
    for f in facts or []:
        if f.source_url and _remember(f.source_url):
            fact_url_by_id[str(f.id)] = str(f.source_url).strip()

    def _verified(u: Any) -> str | None:
        key = normalize_source_url(u)
        return known.get(key) if key else None

    for s in slides:
        if s.slide_type in {"COVER", "INDEX", "SECTION_DIVIDER", "DATA_GAP"}:
            continue
        if s.bullets_json:
            new_bullets: list[dict[str, Any]] = []
            for b in s.bullets_json:
                nb = dict(b)
                src_name = str(nb.get("source_name") or "").lower()
                if _is_non_link_source(src_name):
                    nb["source_url"] = None
                    new_bullets.append(nb)
                    continue
                url = _verified(nb.get("source_url"))
                fid = nb.get("fact_id")
                if not url and fid and str(fid) in fact_url_by_id:
                    url = fact_url_by_id[str(fid)]
                if not url and src_name:
                    for (sec, ch), lst in urls_by_channel_sec.items():
                        if sec == s.section_code and len(lst) == 1 and (ch in src_name or src_name in ch):
                            url = lst[0]
                            break
                nb["source_url"] = url
                new_bullets.append(nb)
            s.bullets_json = new_bullets
        if s.kpi_cards_json:
            new_kpis: list[dict[str, Any]] = []
            for k in s.kpi_cards_json:
                if not isinstance(k, dict):
                    new_kpis.append(k)
                    continue
                nk = dict(k)
                if nk.get("source_url"):
                    nk["source_url"] = (
                        None
                        if _is_non_link_source(nk.get("source_name")) or _is_non_link_source(nk.get("basis"))
                        else _verified(nk.get("source_url"))
                    )
                new_kpis.append(nk)
            s.kpi_cards_json = new_kpis


def _sns_cards_for_posts(
    posts: list[SnsTopPost],
    asset_by_id: dict[str, MediaAsset],
    *,
    follower_count: int | None = None,
    transcript_by_url: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    t_map = transcript_by_url or {}
    cards: list[dict[str, Any]] = []
    for p in posts[:5]:
        raw_cap = clean_sns_text(p.caption)
        transcript = t_map.get(p.post_url, "")
        fallback_info = SnsRankingService.summarize_post_fallback(
            p, followers=follower_count, transcript=transcript
        )
        summary_txt = polish_korean_ppt_style(fallback_info["content_summary"]) or smart_truncate(raw_cap, 44)
        why_txt = polish_korean_ppt_style(fallback_info["why_trending"])
        cards.append(
            {
                "asset_type": "SNS_TOP5_CARD",
                "title": f"TOP {p.rank_order} | {p.brand_label}",
                "local_path": (
                    asset_by_id[p.media_asset_id].local_path
                    if p.media_asset_id in asset_by_id
                    else None
                ),
                "caption": format_post_metrics_caption(p),
                "annotation_text": summary_txt,
                "metadata": {
                    "is_collab": p.is_creator_collab,
                    "post_url": p.post_url,
                    "platform": p.platform,
                    "brand_label": p.brand_label,
                    "views": p.views,
                    "likes": p.likes,
                    "comments": p.comments,
                    "content_summary": summary_txt,
                    "why_trending": why_txt,
                    "original_caption": raw_cap[:240],
                },
            }
        )
    return cards


BREAKOUT_FOOTNOTE = (
    "기준: 설정 기간 내 계정별 게시물 중앙값 대비 반응 2배 이상 게시물을 배수 순 정렬 "
    "(조회수 미제공 채널은 좋아요·댓글·공유 합). 일평균 = 수집 시점까지 게시 후 경과일 기준 (ScrapeCreators)"
)
BREAKOUT_RECENT_FOOTNOTE = (
    " · 최근 증가 = 직전 수집 대비 증가량, 최근 증가 배수 = 하루 평균 증가량의 계정 중앙값 대비"
)


def _breakout_basis(p: SnsTopPost) -> str:
    """지표 기준 — 수집 때 계정 단위로 정한 값, 없으면 조회수 유무로 추정."""
    return p.growth_basis or ("views" if p.views > 0 else "reactions")


def _breakout_basis_word(p: SnsTopPost) -> str:
    return "조회" if _breakout_basis(p) == "views" else "반응"


def _recent_is_lead(p: SnsTopPost) -> bool:
    """최근 증가 배수가 누적 배수보다 커서 급성장 근거가 '최근 증가' 인지."""
    return float(p.recent_growth_ratio or 0) > float(p.breakout_ratio or 0)


def _recent_delta_text(p: SnsTopPost) -> str:
    """직전 수집 대비 증가 — '직전 수집 대비 +1.2만 (+35%)'. 의미 있는 증가(최근 증가 배수가 붙은 경우)만, 아니면 빈 문자열."""
    if not p.recent_growth_ratio or p.recent_delta is None or p.recent_delta <= 0:
        return ""
    pct = f" (+{p.recent_growth_pct:.0f}%)" if p.recent_growth_pct else ""
    return f"직전 수집 대비 +{_fmt_kr_num(p.recent_delta)}{pct}"


def _breakout_lead_text(p: SnsTopPost) -> str:
    if _recent_is_lead(p):
        return f"최근 증가 {p.recent_growth_ratio:.1f}배"
    return f"평소 대비 {float(p.breakout_ratio or 0):.1f}배"


def format_breakout_caption(p: SnsTopPost) -> str:
    """급성장 카드 지표 한 줄 — 급성장 배수, 직전 수집 대비 증가(있으면), 하루 평균, 공유."""
    parts: list[str] = []
    if SnsRankingService.breakout_score(p) > 0:
        parts.append(_breakout_lead_text(p))
    recent = _recent_delta_text(p)
    if recent:
        parts.append(recent)
    elif p.views_per_day:
        parts.append(f"일평균 {_breakout_basis_word(p)} {_fmt_kr_num(p.views_per_day)}")
    if p.shares and not recent:
        parts.append(f"공유 {_fmt_kr_num(p.shares)}")
    return "\u2003".join(parts) or format_post_metrics_caption(p)


def build_breakout_slide(
    *,
    project: Project,
    section_code: str,
    order: int,
    slide_type: str,
    title: str,
    scope_label: str,
    breakout_posts: list[SnsTopPost],
    top_posts: list[SnsTopPost],
    asset_by_id: dict[str, MediaAsset],
) -> SlideDraft | None:
    """계정 평소 대비 반응이 급증한 게시물 장표 — 누적 TOP 5 에 없던 게시물을 따로 표시한다."""
    posts = sorted(
        (p for p in breakout_posts if SnsRankingService.breakout_score(p) > 0),
        key=lambda p: (SnsRankingService.breakout_score(p), float(p.views_per_day or 0)),
        reverse=True,
    )[:5]
    if not posts:
        return None
    top_urls = {p.post_url for p in top_posts}
    cards = _sns_cards_for_posts(posts, asset_by_id)
    for idx, (card, p) in enumerate(zip(cards, posts), start=1):
        outside_top = p.post_url not in top_urls
        card["title"] = f"급성장 {idx} | {p.brand_label}"
        card["caption"] = format_breakout_caption(p)
        card["metadata"].update(
            {
                "rank_kind": "BREAKOUT",
                "breakout_ratio": p.breakout_ratio,
                "views_per_day": p.views_per_day,
                "shares": p.shares,
                "growth_basis": _breakout_basis(p),
                "outside_cumulative_top": outside_top,
                "recent_delta": p.recent_delta,
                "recent_growth_pct": p.recent_growth_pct,
                "recent_interval_hours": p.recent_interval_hours,
                "recent_growth_ratio": p.recent_growth_ratio,
                "breakout_reason": "RECENT" if _recent_is_lead(p) else "CUMULATIVE",
            }
        )
    outside_cnt = sum(1 for p in posts if p.post_url not in top_urls)
    lead = posts[0]
    headcopy = (
        f"{scope_label} 최대 급성장: {lead.brand_label} {SNS_PLATFORM_KO.get(lead.platform.upper(), lead.platform)} "
        f"게시물 {_breakout_lead_text(lead)} ({_breakout_basis_word(lead)} 기준)"
    )
    if outside_cnt:
        headcopy += f" — 누적 TOP 5 밖 급성장 {outside_cnt}건"
    bullets: list[dict[str, Any]] = []
    for idx, p in enumerate(posts[:3], start=1):
        plat_ko = SNS_PLATFORM_KO.get(p.platform.upper(), p.platform)
        tags = [_breakout_lead_text(p)]
        recent = _recent_delta_text(p)
        if recent:
            tags.append(recent)
        elif p.views_per_day:
            tags.append(f"일평균 {_breakout_basis_word(p)} {_fmt_kr_num(p.views_per_day)}")
        if p.post_url not in top_urls:
            tags.append("누적 TOP 5 밖")
        bullets.append(
            {
                "claim": f"급성장 {idx} ({p.brand_label} {plat_ko}, {' · '.join(tags)}): {smart_truncate(clean_sns_text(p.caption), 56)}",
                "evidence_quote": None,
                "source_name": f"{p.brand_label} {p.platform}",
                "source_url": p.post_url,
                "fact_id": None,
            }
        )
    has_recent = any(_recent_delta_text(p) for p in posts)
    return SlideDraft(
        project_id=project.id,
        section_code=section_code,
        slide_order=order,
        slide_type=slide_type,
        title=title,
        headcopy=headcopy,
        kpi_cards_json=[],
        bullets_json=bullets,
        visual_assets_json=cards,
        footnote=BREAKOUT_FOOTNOTE + (BREAKOUT_RECENT_FOOTNOTE if has_recent else ""),
    )


KEYWORD_TREND_FOOTNOTE = (
    "기준: 틱톡·유튜브 키워드·해시태그 검색 중 검색어 포함·기간 내 게시물, 하루 평균 조회 순(최근 증가 2배 이상 우선)"
)


def format_keyword_caption(p: SnsTopPost) -> str:
    """키워드 발굴 카드 지표 — 하루 평균 조회, 최근 증가(의미 있을 때), 누적 조회."""
    parts: list[str] = []
    recent = _recent_delta_text(p)
    if recent:
        parts.append(f"최근 증가 {p.recent_growth_ratio:.1f}배")
        parts.append(recent)
    elif p.views_per_day:
        parts.append(f"일평균 {_breakout_basis_word(p)} {_fmt_kr_num(p.views_per_day)}")
    parts.append(f"조회 {_fmt_kr_num(p.views)}" if p.views > 0 else f"좋아요 {_fmt_kr_num(p.likes)}")
    return "\u2003".join(parts)


def build_keyword_trend_slide(
    *,
    project: Project,
    order: int,
    posts: list[SnsTopPost],
    asset_by_id: dict[str, MediaAsset],
) -> SlideDraft | None:
    """키워드·해시태그로 찾은 공식 계정 밖 인기·급성장 콘텐츠 장표 (최대 5개)."""
    ranked = sorted(posts, key=lambda p: p.rank_order)[:5]
    if not ranked:
        return None
    cards = _sns_cards_for_posts(ranked, asset_by_id)
    for idx, (card, p) in enumerate(zip(cards, ranked), start=1):
        author = (p.key_takeaway or "").split(" | ")[0] if (p.key_takeaway or "").startswith("@") else ""
        card["title"] = f"{idx} | {p.brand_label}" + (f" · {author}" if author else "")
        card["caption"] = format_keyword_caption(p)
        if "공식 게시물" in str(card.get("annotation_text") or ""):
            # 본문이 비었거나 해시태그뿐이라 요약 대체 문구가 '공식 게시물' 로 나온 경우 — 공식 계정 밖 콘텐츠다
            plat_ko = {"tiktok": "틱톡", "youtube": "유튜브", "instagram": "인스타그램"}.get((p.platform or "").lower(), p.platform or "SNS")
            card["annotation_text"] = f"{author or p.brand_label} {plat_ko} 게시물 (본문 미기재)"
            card["metadata"]["content_summary"] = card["annotation_text"]
        if (p.likes or 0) + (p.comments or 0) == 0 and (p.views or 0) > 0:
            # 유튜브 검색 결과는 반응 수를 주지 않는다 — '반응률 0%·광고 부스팅' 으로 읽히지 않게 조회 기준 문구로 바꾼다
            card["metadata"]["why_trending"] = f"반응 수 미제공, 게시 후 하루 평균 조회 {_fmt_kr_num(p.views_per_day or 0)} 기준 확산"
        card["metadata"].update(
            {
                "brand_label": f"{p.brand_label} · {author}" if author else p.brand_label,
                "rank_kind": "KEYWORD",
                "matched_term": p.brand_label,
                "author": author.lstrip("@"),
                "views_per_day": p.views_per_day,
                "shares": p.shares,
                "growth_basis": _breakout_basis(p),
                "recent_delta": p.recent_delta,
                "recent_growth_pct": p.recent_growth_pct,
                "recent_growth_ratio": p.recent_growth_ratio,
            }
        )
    terms: list[str] = []
    for p in ranked:
        if p.brand_label not in terms:
            terms.append(p.brand_label)
    plat_counts: dict[str, int] = {}
    for p in ranked:
        plat_counts[p.platform.upper()] = plat_counts.get(p.platform.upper(), 0) + 1
    lead = ranked[0]
    lead_plat = SNS_PLATFORM_KO.get(lead.platform.upper(), lead.platform)
    headcopy = (
        f"'{lead.brand_label}' {lead_plat} 콘텐츠가 하루 평균 {_breakout_basis_word(lead)} "
        f"{_fmt_kr_num(lead.views_per_day or 0)}로 가장 빠르게 확산"
    )
    if any(_recent_delta_text(p) for p in ranked):
        headcopy = f"'{lead.brand_label}' {lead_plat} 콘텐츠 {format_keyword_caption(lead).split(chr(0x2003))[0]} — 최근 급증 콘텐츠 발굴"
    bullets: list[dict[str, Any]] = []
    for idx, p in enumerate(ranked[:3], start=1):
        plat_ko = SNS_PLATFORM_KO.get(p.platform.upper(), p.platform)
        bullets.append(
            {
                "claim": f"{idx}위 ('{p.brand_label}' {plat_ko}, {format_keyword_caption(p).replace(chr(0x2003), ' · ')}): "
                f"{smart_truncate(clean_sns_text(p.caption), 56)}",
                "evidence_quote": None,
                "source_name": f"{p.platform} 키워드 검색",
                "source_url": p.post_url,
                "fact_id": None,
            }
        )
    plat_summary = " · ".join(f"{SNS_PLATFORM_KO.get(k, k)} {v}건" for k, v in plat_counts.items())
    return SlideDraft(
        project_id=project.id,
        section_code=SectionCode.TREND_BENCHMARK.value,
        slide_order=order,
        slide_type="KEYWORD_SNS_TRENDS",
        title="5-1. 트렌드 동향 분석 — 키워드·해시태그 인기·급성장 콘텐츠 (공식 계정 밖)",
        headcopy=headcopy,
        kpi_cards_json=[],
        bullets_json=bullets,
        visual_assets_json=cards,
        footnote=f"{KEYWORD_TREND_FOOTNOTE} · 검색어: {', '.join(terms[:4])} · {plat_summary}",
    )


CREATIVE_FOOTNOTE = (
    "기준: SNS 장표 게시물의 썸네일·캡션·지표를 Claude가 5기준(비주얼·연출, 기획·스토리텔링, 시즌·문화 맥락, "
    "밈·트렌드 활용, 참여·확산 유도) 1~5점으로 평가, 셀 = 묶음별 평균 반올림"
)


def _creative_fallback_headcopy(aggregate: dict[str, Any], brand_name: str) -> str:
    """종합이 없을 때 — 자사와 다른 묶음의 평균 격차가 가장 큰 기준, 자사 평가가 없으면 최고 점수 기준."""
    best_gap: tuple[float, str, str, float, float] | None = None
    top: tuple[float, str, str] | None = None
    for row in aggregate.get("rows") or []:
        cells = {c["brand"]: c["avg"] for c in row.get("scores") or []}
        for g, v in cells.items():
            if top is None or v > top[0]:
                top = (v, row["axis"], g)
        own = cells.get(brand_name)
        if own is None:
            continue
        for g, v in cells.items():
            if g == brand_name:
                continue
            gap = v - own
            if best_gap is None or gap > best_gap[0]:
                best_gap = (gap, row["axis"], g, own, v)
    if best_gap and best_gap[0] >= 0.5:
        gap, axis, g, own, v = best_gap
        return f"자사 {axis} {own:.1f}점 — {g} {v:.1f}점 대비 {gap:.1f}점 낮아 크리에이티브 보강 필요"
    if top:
        return f"{top[2]} 콘텐츠 {top[1]} {top[0]:.1f}점으로 크리에이티브 최고 수준"
    return "SNS 콘텐츠 크리에이티브 5기준 비교"


def build_creative_analysis_slide(
    *,
    project: Project,
    order: int,
    posts: list[SnsTopPost],
    creative: dict[str, Any] | None,
    asset_by_id: dict[str, MediaAsset],
) -> SlideDraft | None:
    """5기준 × 묶음(자사·경쟁사·키워드 발굴) 평균 히트맵 + 기준별 최고 사례 표 (평가 3건 이상일 때만)."""
    analyses = (creative or {}).get("analyses") or {}
    if not analyses:
        return None
    targets = select_posts_for_analysis(posts)
    thumbs = {
        p.post_url: asset_by_id[p.media_asset_id].local_path
        for p in targets
        if p.media_asset_id in asset_by_id and asset_by_id[p.media_asset_id].local_path
    }
    agg = aggregate_scores(targets, analyses, brand_name=project.brand_name, thumbnail_by_url=thumbs)
    if agg["analyzed"] < 3 or not agg["groups"]:
        return None
    insight = (creative or {}).get("insight") or {}
    # 표는 차트 옆 좁은 칸에 들어가므로 3열로 압축한다 (한 장에 5기준이 다 들어가게)
    rows = [
        [
            b["label"],
            f"{b['group']} · {SNS_PLATFORM_KO.get((b['platform'] or '').upper(), b['platform'])} {b['score']}점",
            b["reason"] or "-",
        ]
        for b in agg["best"]
    ]
    patterns = [p for p in (insight.get("patterns") or []) if p][:3]
    if patterns:
        bullets = [
            # Claude 가 이미 명사 종결로 쓴 문장 — 문체 변환('못함'→'불가' 등)을 하지 않는다
            {"claim": p, "evidence_quote": None, "source_name": "크리에이티브 5기준 평가",
             "source_url": None, "fact_id": None}
            for p in patterns
        ]
    else:
        bullets = [
            {
                "claim": polish_korean_ppt_style(f"{b['label']} 최고: {b['group']} {b['score']}점 — {b['reason']}"),
                "evidence_quote": None,
                "source_name": "크리에이티브 5기준 평가",
                "source_url": b["post_url"],
                "fact_id": None,
            }
            for b in agg["best"][:3]
        ]
    counts = " · ".join(f"{g} {n}건" for g, n in agg["group_counts"].items())
    return SlideDraft(
        project_id=project.id,
        section_code=SectionCode.TREND_BENCHMARK.value,
        slide_order=order,
        slide_type="SNS_CREATIVE_ANALYSIS",
        title="5-1. 트렌드 동향 분석 — SNS 콘텐츠 크리에이티브 5기준 비교 (자사·경쟁사·키워드 발굴)",
        headcopy=insight.get("headcopy") or _creative_fallback_headcopy(agg, project.brand_name),
        kpi_cards_json=[],
        table_json={"headers": ["기준", "최고 평가 (묶음·플랫폼·점수)", "평가 근거"], "rows": rows},
        visual_assets_json=[
            {
                "asset_type": "MARKETING_HEATMAP",
                "title": "크리에이티브 5기준 × 묶음별 평균 (1~5점)",
                "caption": "1~5점 = 미흡·약함·보통·우수·탁월, 묶음별 게시물 평가 평균",
                "metadata": {"brands": agg["groups"], "rows": agg["rows"], "kind": "CREATIVE_5"},
            }
        ],
        bullets_json=bullets,
        footnote=f"{CREATIVE_FOOTNOTE} · 평가 {agg['analyzed']}건 ({counts})",
    )


def build_season_meme_slide(
    *,
    project: Project,
    order: int,
    creative: dict[str, Any] | None,
) -> SlideDraft | None:
    """시즌·문화 맥락·밈 활용 우수 사례 표 (리서치 인용 출처가 있는 사례 2건 이상일 때만)."""
    cases = [c for c in ((creative or {}).get("insight") or {}).get("cases") or [] if c.get("source_url")]
    if len(cases) < 2:
        return None
    # 자사 적용 시사점은 핵심 발견 띠(출처 URL 포함)로 보내고 표는 4열로 둔다 (한 장에 들어가게)
    rows = [
        [
            f"{c['brand']} '{c['campaign']}'",
            c.get("season_context") or "-",
            c.get("meme_usage") or "-",
            c.get("performance") or "공개 수치 없음",
        ]
        for c in cases
    ]
    bullets = [
        {
            "claim": f"{c['brand']}: {c.get('implication') or c.get('meme_usage')}",
            "evidence_quote": None,
            "source_name": "시즌·밈 우수 사례 리서치",
            "source_url": c["source_url"],
            "fact_id": None,
        }
        for c in cases[:3]
    ]
    brands = []
    for c in cases:
        if c["brand"] not in brands:
            brands.append(c["brand"])
    domains = []
    for c in cases:
        d = re.sub(r"^https?://(www\.)?", "", c["source_url"]).split("/")[0]
        if d and d not in domains:
            domains.append(d)
    return SlideDraft(
        project_id=project.id,
        section_code=SectionCode.TREND_BENCHMARK.value,
        slide_order=order,
        slide_type="SEASON_MEME_CASES",
        title="5-1. 트렌드 동향 분석 — 시즌·문화 맥락·밈 활용 우수 사례",
        headcopy=f"{'·'.join(brands[:3])} 등 {len(cases)}개 사례 — 시즌·문화 맥락을 밈·참여 포맷으로 재해석해 확산",
        kpi_cards_json=[],
        table_json={"headers": ["브랜드·캠페인", "시즌·문화 맥락", "밈·트렌드 활용", "공개 성과"], "rows": rows},
        visual_assets_json=[],
        bullets_json=bullets,
        footnote=f"출처: Perplexity 시즌·밈 우수 사례 리서치 ({', '.join(domains[:4])})",
    )


AWARD_FOOTNOTE_PREFIX = "출처: AI 웹 검색 광고제 수상작 리서치·케이스 필름"


def _domains(urls: list[str], limit: int = 4) -> list[str]:
    out: list[str] = []
    for u in urls:
        d = re.sub(r"^https?://(www\.)?", "", u or "").split("/")[0]
        if d and d not in out:
            out.append(d)
    return out[:limit]


def build_award_case_slides(
    *,
    project: Project,
    order: int,
    award_cases: list[dict[str, Any]] | None,
) -> list[SlideDraft]:
    """5-4. 광고제 수상작 Case Study — 사례 비교 개요 1장 + 사례당 2장(기획 / 실행·성과). 사례가 없으면 빈 목록."""
    cases = [c for c in (award_cases or []) if isinstance(c.get("items"), dict)]
    if not cases:
        return []

    def _text(c: dict[str, Any], key: str) -> str:
        return str((c["items"].get(key) or {}).get("text") or NO_PUBLIC_DATA)

    def _url(c: dict[str, Any], key: str) -> str | None:
        return (c["items"].get(key) or {}).get("source_url")

    slides: list[SlideDraft] = []
    all_sources = [u for c in cases for u in (c.get("sources") or [])]
    overview_rows = [
        [f"{c['brand']} '{c['campaign']}'", c.get("award") or "-", _text(c, "creative_idea"), _text(c, "performance")]
        for c in cases
    ]
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.TREND_BENCHMARK.value,
            slide_order=order,
            slide_type="AWARD_CASE_OVERVIEW",
            title="5-4. 광고제 수상작 Case Study — 수상 캠페인 비교 개요",
            headcopy=f"{'·'.join(c['brand'] for c in cases[:3])} 등 수상작 {len(cases)}건 — 아이디어·성과와 {project.brand_name} 적용 시사점",
            kpi_cards_json=[],
            table_json={"headers": ["브랜드·캠페인", "수상", "핵심 아이디어", "성과"], "rows": overview_rows},
            visual_assets_json=[],
            bullets_json=[
                {
                    "claim": f"{c['brand']}: {_text(c, 'implication')}",
                    "evidence_quote": None,
                    "source_name": "광고제 수상작 리서치",
                    "source_url": _url(c, "implication") or _url(c, "why"),
                    "fact_id": None,
                }
                for c in cases[:3]
            ],
            footnote=f"{AWARD_FOOTNOTE_PREFIX} ({', '.join(_domains(all_sources))})",
        )
    )
    order += 1

    total = len(cases)
    page_titles = ["기획 (배경·목적·인사이트·아이디어·USP)", "실행·성과 (스토리텔링·제작·차별점·선정 이유·성과·시사점)"]
    for c_idx, c in enumerate(cases, start=1):
        for p_idx, keys in enumerate(AWARD_PAGE_KEYS):
            rows = [[AWARD_ITEM_LABELS[k], _text(c, k)] for k in keys]
            page_sources = [u for u in (_url(c, k) for k in keys) if u]
            slides.append(
                SlideDraft(
                    project_id=project.id,
                    section_code=SectionCode.TREND_BENCHMARK.value,
                    slide_order=order,
                    slide_type="AWARD_CASE_DETAIL",
                    title=f"5-4 ({c_idx}/{total}). 광고제 수상작 Case Study — {c['brand']} '{c['campaign']}' {page_titles[p_idx]}",
                    headcopy=(c.get("headline") or f"{c['brand']} '{c['campaign']}' 수상 캠페인 분석") if p_idx == 0 else (
                        f"선정 이유: {_text(c, 'why')}"
                    ),
                    kpi_cards_json=[],
                    table_json={"headers": ["분석 항목", "내용"], "rows": rows},
                    visual_assets_json=[
                        {
                            "asset_type": "TREND_CASE_DETAIL",
                            "title": f"{c['brand']} 수상 캠페인",
                            "caption": c.get("award") or "",
                            "metadata": {
                                "brand_name": c["brand"],
                                "area": "광고제 수상작",
                                "campaign_name": c["campaign"],
                                "target_channel": c.get("award") or "",
                                "source_url": _url(c, "why"),
                                "source_title": c.get("award") or None,
                                # 1장은 대표 이미지, 2장은 케이스 필름 썸네일을 우선
                                "reference_images": list(c.get("images") or [])[:2],
                                "case_film_url": c.get("case_film_url"),
                                "item_sources": {k: _url(c, k) for k in keys},
                                "is_award_case": True,
                            },
                        }
                    ],
                    # 항목 본문이 이미 표에 있으므로 하단 띠(bullet)는 두지 않는다 — 항목별 출처는 metadata.item_sources
                    bullets_json=[],
                    footnote=f"{AWARD_FOOTNOTE_PREFIX} ({', '.join(_domains(page_sources))})"
                    if page_sources
                    else AWARD_FOOTNOTE_PREFIX,
                )
            )
            order += 1
    return slides


def _sns_bullets_for_posts(
    posts: list[SnsTopPost], empty_claim: str, platform_label: str
) -> list[dict[str, Any]]:
    if not posts:
        return [
            {
                "claim": polish_korean_ppt_style(empty_claim),
                "evidence_quote": None,
                "source_name": platform_label,
                "source_url": None,
                "fact_id": None,
            }
        ]
    return [
        {
            "claim": f"TOP {p.rank_order} ({format_post_metrics_caption(p)}): {smart_truncate(clean_sns_text(p.caption), 56)}",
            "evidence_quote": None,
            "source_name": f"{p.brand_label} {p.platform}",
            "source_url": p.post_url,
            "fact_id": None,
        }
        for p in posts[:3]
    ]


def _filter_brand_sources(
    sources: list[RawSourceItem],
    brand: str,
    section_code: str | None = None,
    excluded: list[str] | None = None,
) -> list[RawSourceItem]:
    """brand 를 언급한 원문. excluded(분석 제외 브랜드, #156) 표기를 지운 뒤 매칭해
    'A브랜드 레드' 원문이 'A브랜드' 원문으로 잡히지 않게 한다."""
    key = brand.lower().strip()
    out: list[RawSourceItem] = []
    for s in sources:
        if section_code and s.section_code != section_code:
            continue
        haystack = f"{s.title or ''} {s.content or ''} {s.evidence_quote or ''}"
        haystack = (strip_excluded(haystack, excluded) if excluded else haystack).lower()
        if key and key in haystack:
            out.append(s)
    return out


def _filter_brand_facts(facts: list[FactItem], brand: str) -> list[FactItem]:
    key = brand.lower().strip()
    return [
        f
        for f in facts
        if key and key in f"{f.claim_text or ''} {f.evidence_quote or ''}".lower()
    ]


_PART_BRIDGES: dict[str, str] = {
    "OWN_PROFILE": "경쟁군 대비 자사 가격·마케팅·포지션 상대 비교는 PART 3에서 상세 진단함",
    "OWN_PRODUCTS_PRICE": "경쟁 브랜드별 동급 모델 가격·할인 격차는 PART 3(3-2)에서 교차 비교함",
    "MARKET_PLAYERS": "플레이어별 제품·가격·유통 상세 비교는 PART 3 경쟁사 분석에서 다룸",
    "COMPETITOR_MARKETING_6": "소비자 실사용 VOC 및 해시태그 트렌드 반응은 PART 4에서 검증함",
    "CONSUMER_TRENDS_SOCIAL": "1~4장 핵심 발견점의 인과 종합 및 실행 전략은 PART 5에서 정리함",
}


def _attach_reading_guide(
    assets: list[dict[str, Any]], guide_text: str
) -> list[dict[str, Any]]:
    if not guide_text:
        return assets
    if assets:
        first = dict(assets[0])
        meta = dict(first.get("metadata") or {})
        meta["reading_guide"] = guide_text
        first["metadata"] = meta
        return [first, *assets[1:]]
    return [
        {
            "asset_type": "READING_GUIDE",
            "title": "읽는 법",
            "caption": guide_text,
            "metadata": {"reading_guide": guide_text},
        }
    ]


def _with_bridge_bullet(
    bullets: list[dict[str, Any]], slide_type: str
) -> list[dict[str, Any]]:
    bridge = _PART_BRIDGES.get(slide_type)
    if not bridge:
        return bullets
    out = [dict(b) for b in bullets if isinstance(b, dict)]
    if any(bridge in str(b.get("claim") or "") for b in out):
        return out
    bridge_item = {
        "claim": bridge,
        "evidence_quote": None,
        "source_name": "파트 연결 안내",
        "source_url": None,
        "fact_id": None,
    }
    if len(out) >= 3:
        out[2] = bridge_item
    else:
        out.append(bridge_item)
    return out


def _build_case_study_board_asset(
    *,
    title: str,
    frames: list[dict[str, Any]],
    hero_metric_value: str,
    hero_metric_label: str,
    execution_points: list[str],
    voc_bubbles: list[dict[str, str]],
) -> dict[str, Any]:
    return {
        "asset_type": "CASE_STUDY_BOARD",
        "title": title,
        "caption": "상단 실행 컷 · 좌측 핵심 성과 및 방식 · 우측 소비자 반응",
        "metadata": {
            "frames": frames[:3],
            "hero_metric_value": clean_slide_text(hero_metric_value)[:24],
            "hero_metric_label": clean_slide_text(hero_metric_label)[:36],
            "execution_points": [smart_truncate(polish_korean_ppt_style(x), 74) for x in execution_points[:3] if clean_slide_text(x)],
            "voc_bubbles": voc_bubbles[:3],
        },
    }


def build_own_section_slides(
    *,
    project: Project,
    sources: list[RawSourceItem],
    facts_by_sec: dict[str, list[FactItem]],
    own_dl: list[DataLabSeries],
    own_sns: list[SnsTopPost],
    collab_sns: list[SnsTopPost],
    profile_sources: list[RawSourceItem],
    asset_by_id: dict[str, MediaAsset],
    start_order: int,
    own_breakout: list[SnsTopPost] | None = None,
) -> tuple[list[SlideDraft], int]:
    """Build Part 1 (Own Analysis): divider + 8 detailed slides."""
    slides: list[SlideDraft] = []
    order = start_order
    own_facts = facts_by_sec.get(SectionCode.OWN.value, [])
    own_share = own_dl[0].share_of_search_pct if own_dl else 0.0
    own_growth = own_dl[0].growth_rate_pct if own_dl else 0.0
    dl_note = own_dl[0].methodology_note if own_dl else f"출처: 네이버 데이터랩 ({project.period_start}~{project.period_end})"

    press_summary = PressMetricsService.summarize_press(
        sources=sources, brand_names=[project.brand_name]
    )
    own_followers_by_plat: dict[str, int] = {}
    for psrc in profile_sources:
        pmeta = psrc.metadata_json or {}
        if pmeta.get("owner_type") == "OWN":
            plat = str(pmeta.get("platform") or psrc.channel or "").upper()
            f_cnt = int(pmeta.get("followers") or 0)
            if f_cnt > 0 and plat:
                own_followers_by_plat[plat] = max(own_followers_by_plat.get(plat, 0), f_cnt)

    slides.append(
        make_section_divider(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            order=order,
            part_title="PART 1 · 1. 자사 분석 (제품·채널)",
            subtitle=f"{project.brand_name} '{project.product_name}'의 검색 모멘텀·제품 포트폴리오·SNS 반응·언론 보도 정리",
            slide_topics=[
                "1-1~1-3: 기업·제품의 시장 내 위치, 신제품 차별점 및 가격·할인 구조",
                "1-4~1-6: 공식 채널 규모, 인스타그램·유튜브 TOP 5 콘텐츠",
                "1-7~1-8: 크리에이터 협업 성과 및 최근 언론 보도(News/PR) 추이",
            ],
            kpi_chips=[
                {"label": "검색 점유율(SoS)", "value": f"{own_share:.1f}%", "delta": f"{own_growth:+.1f}%", "basis": "데이터랩"},
                {"label": "자사 SNS TOP", "value": f"{len(own_sns)}건", "delta": f"협업 {len(collab_sns)}건", "basis": "IG/YT 수집"},
                {"label": "언론 보도 기사", "value": f"{press_summary['total_articles']}건", "delta": "뉴스·홍보 기사 집계", "basis": "자사 언급 기준"},
            ],
            footnote=f"PART 1 범위: {project.brand_name} {project.product_name} ({project.period_start}~{project.period_end})",
        )
    )
    order += 1

    # 1-1. 자사 실적 & 포지셔닝
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            slide_order=order,
            slide_type="OWN_PROFILE",
            title="1-1. 자사 분석 — 기업 실적 및 브랜드·제품 포지셔닝",
            headcopy=(
                f"{project.brand_name} '{project.product_name}'의 검색 점유율은 {own_share:.1f}%({own_growth:+.1f}%)이며 "
                "실적·공식 포지셔닝 핵심 동인을 점검함"
            ),
            kpi_cards_json=[
                {"label": "경쟁군 검색 점유율(SoS)", "value": f"{own_share:.1f}%", "delta": f"전기 대비 {own_growth:+.1f}%", "basis": "네이버 데이터랩 합산"},
                {"label": "공식 SNS TOP 콘텐츠", "value": f"{len(own_sns)}건", "delta": f"최고 반응 {int(own_sns[0].engagement_score):,}" if own_sns else "수집 없음", "basis": "기간 내 게시물 기준"},
                {"label": "크리에이터 협업", "value": f"{len(collab_sns)}건", "delta": "유튜브/인스타 탐지", "basis": "협찬·공동작성 태그"},
            ],
            table_json=None,
            bullets_json=_with_bridge_bullet(
                facts_to_bullets(own_facts, fallback_claim=f"{project.brand_name} 실적 및 브랜드 포지셔닝 요약"),
                "OWN_PROFILE",
            ),
            footnote=f"출처: Perplexity 리서치 및 {dl_note.removeprefix('출처: ').strip()}",
        )
    )
    order += 1

    # 1-2. 신제품 출시 동향 & USP — 제품별 핵심 스펙 2~3개(' / ' 구분)와 출시·가격을 LLM 이 근거로 채운다.
    # 고정 일반론 행은 두지 않는다 (채우지 못하면 불릿만 남음).
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            slide_order=order,
            slide_type="OWN_NEW_PRODUCTS",
            title="1-2. 자사 분석 — 신제품 출시 동향 및 주력 라인업 차별점",
            headcopy=f"{project.brand_name} 최근 신제품 출시 방향성과 '{project.product_name}' 핵심 기능·소재 차별점 점검",
            table_json=None,
            visual_assets_json=[],
            bullets_json=facts_to_bullets(
                own_facts[1:] or own_facts,
                fallback_claim=f"{project.brand_name} 신규 출시 라인업 및 기술·디자인 차별점 분석",
            ),
            footnote="출처: Perplexity 브랜드 신제품 리서치 및 공식 홈페이지 공개 스펙",
        )
    )
    order += 1

    # 1-3. 가격·할인율 & 프로모션 구조
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            slide_order=order,
            slide_type="OWN_PRODUCTS_PRICE",
            title="1-3. 자사 분석 — 주요 라인업 가격대·할인율 및 프로모션 구조",
            headcopy=f"{project.brand_name} '{project.product_name}' 라인업별 공식 정가 대비 온라인 실판매가·할인 폭 구조 분석",
            table_json={
                "headers": ["라인업 (규격·용도)", "포지션·핵심 특징", "정가 → 실판매가", "할인율·성격"],
                "rows": [
                    [f"{project.product_name} 주력", "대표 라인업 포지션", "-", "-"],
                ],
            },
            visual_assets_json=_attach_reading_guide(
                [
                    {
                        "asset_type": "PRICE_DISCOUNT_BAR",
                        "title": f"{project.brand_name} 주요 라인업 정가 vs 할인가 비교 (만원)",
                        "caption": "공식 판매처·리서치 기준 가격 분포",
                        "metadata": {"unit": "만원", "items": []},
                    }
                ],
                "공식몰·주요 오픈마켓 대표 규격 기준 정가 대비 행사가 비교(용량·규격별 추가 확인 권장)",
            ),
            bullets_json=_with_bridge_bullet(
                facts_to_bullets(
                    own_facts,
                    fallback_claim=f"{project.brand_name} 정가·행사가 차이 및 유통 채널별 가격 정책 분석",
                ),
                "OWN_PRODUCTS_PRICE",
            ),
            footnote="출처: Perplexity 제품 가격 리서치 및 공식몰·주요 오픈마켓 판매 정보",
        )
    )
    order += 1

    # 1-4. Owned SNS 채널 현황
    # 1-4는 자사 장표이므로 자사 계정만 카드로 보여준다 (경쟁사 채널은 3-4에서 비교).
    # 제목이 '팔로워 대비 조회'를 말하므로 카드에도 인기 게시물 평균 조회·배수·최고 조회를 함께 둔다.
    account_rows: list[list[str]] = []
    for psrc in profile_sources:
        meta = psrc.metadata_json or {}
        if meta.get("owner_type") != "OWN":
            continue
        followers = int(meta.get("followers") or 0)
        plat_key = str(meta.get("platform") or psrc.channel or "").upper()
        account_rows.append(
            [
                str(meta.get("platform") or psrc.channel),
                f"@{psrc.author or '-'}",
                f"{followers:,}명" if followers > 0 else "-",
                *own_channel_view_cells(
                    [p for p in own_sns if p.platform.upper() == plat_key], followers
                ),
            ]
        )

    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            slide_order=order,
            slide_type="OWN_CHANNELS",
            title="1-4. 자사 분석 — 자사 공식 SNS 채널 현황 및 운영 규모",
            headcopy=(
                f"자사 공식 SNS 채널 {len(account_rows)}개의 팔로워·구독자 모수와 운영 규모 점검"
                if account_rows
                else "자사 공식 SNS 채널 운영 현황"
            ),
            table_json=(
                {"headers": OWN_CHANNEL_HEADERS, "rows": account_rows[:6]}
                if account_rows
                else None
            ),
            bullets_json=facts_to_bullets(own_facts, fallback_claim="등록 SNS 채널 URL 기준 공식 계정 규모 점검"),
            footnote="출처: 공식 SNS 프로필·게시물 (ScrapeCreators)",
        )
    )
    order += 1

    transcript_by_url: dict[str, str] = {}
    for src in sources:
        meta = src.metadata_json if isinstance(src.metadata_json, dict) else {}
        if src.source_url and meta.get("transcript_excerpt"):
            transcript_by_url[src.source_url] = str(meta["transcript_excerpt"])

    # 1-5. 공식 인스타그램 TOP 5
    ig_posts = [p for p in own_sns if p.platform.upper() == "INSTAGRAM"]
    ig_anomaly = SnsRankingService.analyze_sns_anomalies(
        ig_posts, follower_count=own_followers_by_plat.get("INSTAGRAM")
    )
    ig_cards = _sns_cards_for_posts(
        ig_posts,
        asset_by_id,
        follower_count=own_followers_by_plat.get("INSTAGRAM"),
        transcript_by_url=transcript_by_url,
    )
    if ig_cards:
        ig_cards[0]["metadata"]["anomaly"] = ig_anomaly
    ig_bullets = _sns_bullets_for_posts(
        ig_posts,
        empty_claim="자사 공식 채널 규모는 1-4 채널 현황에서 확인",
        platform_label="INSTAGRAM",
    )
    if ig_anomaly["total_views"] > 0 and len(ig_bullets) < 3:
        ig_bullets.append(
            {
                "claim": ig_anomaly["diagnostic_summary"],
                "evidence_quote": None,
                "source_name": "참여율·유료노출 진단",
                "source_url": None,
                "fact_id": None,
            }
        )
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            slide_order=order,
            slide_type="OWN_INSTAGRAM_TOP5",
            title="1-5. 자사 분석 — 공식 인스타그램 기간 내 인기 게시물 TOP 5",
            headcopy=(
                f"자사 인스타그램 최고 반응 {format_post_metrics_caption(ig_posts[0])} ({ig_anomaly['account_archetype']}) — 고성과 포맷·참여율 진단"
                if ig_posts
                else f"조사 기간({project.period_start}~{project.period_end}) 내 자사 인스타그램 인기 게시물 TOP 5"
            ),
            kpi_cards_json=[],
            bullets_json=ig_bullets,
            visual_assets_json=ig_cards,
            footnote="기준: 설정 기간 내 자사 Instagram 게시물 반응 지수 정렬 TOP 5 (ScrapeCreators)",
        )
    )
    order += 1

    # 1-6. 공식 유튜브 TOP 5
    yt_posts = [p for p in own_sns if p.platform.upper() == "YOUTUBE"]
    yt_anomaly = SnsRankingService.analyze_sns_anomalies(
        yt_posts, follower_count=own_followers_by_plat.get("YOUTUBE")
    )
    yt_cards = _sns_cards_for_posts(
        yt_posts,
        asset_by_id,
        follower_count=own_followers_by_plat.get("YOUTUBE"),
        transcript_by_url=transcript_by_url,
    )
    if yt_cards:
        yt_cards[0]["metadata"]["anomaly"] = yt_anomaly
    yt_bullets = _sns_bullets_for_posts(
        yt_posts,
        empty_claim="자사 공식 채널 규모는 1-4 채널 현황에서 확인",
        platform_label="YOUTUBE",
    )
    if yt_anomaly["total_views"] > 0 and len(yt_bullets) < 3:
        yt_bullets.append(
            {
                "claim": yt_anomaly["diagnostic_summary"],
                "evidence_quote": None,
                "source_name": "참여율·구독자 배수 진단",
                "source_url": None,
                "fact_id": None,
            }
        )
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            slide_order=order,
            slide_type="OWN_YOUTUBE_TOP5",
            title="1-6. 자사 분석 — 공식 유튜브 기간 내 인기 영상 TOP 5",
            headcopy=(
                f"자사 유튜브 TOP 1 {format_post_metrics_caption(yt_posts[0])} ({yt_anomaly['account_archetype']}) — 고조회 영상·참여 패턴 도출"
                if yt_posts
                else f"조사 기간({project.period_start}~{project.period_end}) 내 자사 유튜브 인기 영상 TOP 5"
            ),
            kpi_cards_json=[],
            bullets_json=yt_bullets,
            visual_assets_json=yt_cards,
            footnote="기준: 설정 기간 내 자사 YouTube 영상 조회·반응 정렬 TOP 5 (ScrapeCreators)",
        )
    )
    order += 1

    # 1-6. 글로벌·숏폼 공식 계정 TOP 5 — 게시물이 수집된 플랫폼만 장표를 만든다 (국내 프로젝트 구성은 그대로)
    for plat in GLOBAL_OWN_SNS_PLATFORMS:
        plat_posts = [p for p in own_sns if p.platform.upper() == plat]
        if not plat_posts:
            continue
        plat_label = SNS_PLATFORM_KO[plat]
        plat_followers = own_followers_by_plat.get(plat)
        plat_anomaly = SnsRankingService.analyze_sns_anomalies(plat_posts, follower_count=plat_followers)
        plat_cards = _sns_cards_for_posts(
            plat_posts,
            asset_by_id,
            follower_count=plat_followers,
            transcript_by_url=transcript_by_url,
        )
        if plat_cards:
            plat_cards[0]["metadata"]["anomaly"] = plat_anomaly
        plat_bullets = _sns_bullets_for_posts(
            plat_posts,
            empty_claim="자사 공식 채널 규모는 1-4 채널 현황에서 확인",
            platform_label=plat,
        )
        slides.append(
            SlideDraft(
                project_id=project.id,
                section_code=SectionCode.OWN.value,
                slide_order=order,
                slide_type="OWN_SNS_TOP5",
                title=f"1-6. 자사 분석 — 공식 {plat_label} 기간 내 인기 게시물 TOP 5",
                headcopy=(
                    f"자사 {plat_label} 최고 반응 {format_post_metrics_caption(plat_posts[0])} ({plat_anomaly['account_archetype']}) — 고성과 포맷·참여율 진단"
                ),
                kpi_cards_json=[],
                bullets_json=plat_bullets,
                visual_assets_json=plat_cards,
                footnote=f"기준: 설정 기간 내 자사 {plat_label} 게시물 반응 지수 정렬 TOP 5 (ScrapeCreators)",
            )
        )
        order += 1

    # 1-6. 급성장 콘텐츠 — 누적 반응이 아니라 계정 평소 대비 반응이 급증한 게시물 (있을 때만)
    own_breakout_slide = build_breakout_slide(
        project=project,
        section_code=SectionCode.OWN.value,
        order=order,
        slide_type="OWN_SNS_BREAKOUT",
        title="1-6. 자사 분석 — 공식 SNS 기간 내 급성장 콘텐츠 (평소 대비 반응 급증)",
        scope_label="자사",
        breakout_posts=own_breakout or [],
        top_posts=own_sns,
        asset_by_id=asset_by_id,
    )
    if own_breakout_slide is not None:
        slides.append(own_breakout_slide)
        order += 1

    # 1-7. 크리에이터 협업 & 캠페인 — 표 대신 TOP 5와 같은 썸네일 카드, 1번 카드 강조
    collab_cards = _sns_cards_for_posts(collab_sns, asset_by_id, transcript_by_url=transcript_by_url)
    for c_idx, card in enumerate(collab_cards):
        card["title"] = f"협업 {c_idx + 1} | {card['metadata'].get('brand_label') or project.brand_name}"
        card["metadata"]["is_highlight"] = c_idx == 0

    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            slide_order=order,
            slide_type="OWN_CREATOR_COLLABS",
            title="1-7. 자사 분석 — 크리에이터 협업·시딩 및 대표 캠페인 성과",
            headcopy=(
                f"{project.brand_name} '{project.product_name}' 크리에이터 협업 {len(collab_sns)}건의 반응 성과와 고성과 포맷"
                if collab_sns
                else f"{project.brand_name} 크리에이터 협업·대표 캠페인"
            ),
            table_json=None,
            visual_assets_json=collab_cards,
            bullets_json=facts_to_bullets(own_facts, fallback_claim="크리에이터 협업·팝업·대표 캠페인 성과 요약"),
            footnote="출처: ScrapeCreators 협업 탐색 및 Perplexity 브랜드 캠페인 리서치",
        )
    )
    order += 1

    # 1-8. 자사 언론 보도(News/PR) 추이
    # 자사 장표라 '브랜드' 열은 모두 자사 → 자사 기사만 싣고 브랜드 열은 뺀다.
    own_press_rows = [r for r in press_summary["sample_rows"] if r[1] in {project.brand_name, "-"}]
    press_rows = [[r[0], r[2], r[3], _format_publisher_or_host(r[4])] for r in own_press_rows[:6]]
    monthly_items = press_summary["monthly_items"]
    topic_items = press_summary["topic_items"]
    total_press = press_summary["total_articles"]
    # '일반 보도' 는 주제가 아니므로 대표 주제로 쓰지 않는다
    top_topic = next((t for t in topic_items if t["label"] != "일반 보도" and t["value"] > 0), None)
    peak_month = max(monthly_items, key=lambda m: m["value"]) if monthly_items else None
    # 지표 카드는 브랜드 보도 내용(무슨 이야기가 많았나·언제 몰렸나)만 담는다
    press_kpis: list[dict[str, Any]] = []
    if top_topic and total_press > 0:
        press_kpis.append(
            {
                "label": "가장 많이 다룬 주제",
                "value": str(top_topic["label"]),
                "delta": f"보도 중 {top_topic['value'] / total_press * 100:.1f}%",
                "basis": "국내 언론 보도",
            }
        )
    if peak_month and peak_month["value"] > 0:
        y, m = str(peak_month["label"]).split("-")
        press_kpis.append(
            {
                "label": "보도가 몰린 달",
                "value": f"{y}년 {int(m)}월",
                "delta": f"{peak_month['value']}건",
                "basis": "국내 언론 보도",
            }
        )
    topic_caption = " · ".join(f"{t['label']} {t['value']}건" for t in topic_items[:3])
    press_guide = "막대 = 월별 보도 기사 수, 표 = 최근 주요 보도"
    if monthly_items:
        press_visuals = _attach_reading_guide(
            [
                {
                    "asset_type": "PRESS_MONTHLY_BAR",
                    "title": f"{project.brand_name} 월별 언론 보도량 추이 (건)",
                    "caption": f"주요 주제: {topic_caption}" if topic_caption else "",
                    "metadata": {"unit": "건", "items": monthly_items},
                }
            ],
            press_guide,
        )
    else:
        press_visuals = _attach_reading_guide([], press_guide)

    if top_topic and peak_month:
        press_headcopy = f"{project.brand_name} 보도는 '{top_topic['label']}' 중심, {int(str(peak_month['label']).split('-')[1])}월에 보도 집중"
    elif top_topic:
        press_headcopy = f"{project.brand_name} 보도는 '{top_topic['label']}' 주제가 가장 많음"
    else:
        press_headcopy = f"조사 기간({project.period_start}~{project.period_end}) {project.brand_name} 국내 언론 보도 동향"

    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            slide_order=order,
            slide_type="OWN_PRESS_ANALYSIS",
            title="1-8. 자사 분석 — 언론 보도(News/PR) 월별 추이 및 핵심 보도 논조",
            headcopy=press_headcopy,
            kpi_cards_json=press_kpis,
            table_json=(
                {"headers": ["보도일", "주제 분류", "기사 제목", "매체"], "rows": press_rows}
                if press_rows
                else None
            ),
            visual_assets_json=press_visuals,
            bullets_json=facts_to_bullets(own_facts, fallback_claim="언론 보도 집중 시기와 핵심 브랜드 PR 메시지 요약"),
            footnote="출처: 국내 주요 언론 보도 기사",
        )
    )
    order += 1
    return slides, order


def build_market_section_slides(
    *,
    project: Project,
    facts_by_sec: dict[str, list[FactItem]],
    search_dl: list[DataLabSeries],
    dl_note: str,
    start_order: int,
) -> tuple[list[SlideDraft], int]:
    """Build Part 2 (Market Analysis): divider + 4 detailed slides."""
    slides: list[SlideDraft] = []
    order = start_order
    market_facts = facts_by_sec.get(SectionCode.MARKET.value, [])
    track_name = "리뷰 중심" if project.analysis_track == "REVIEW_CENTRIC" else "시장 지표 중심"

    slides.append(
        make_section_divider(
            project_id=project.id,
            section_code=SectionCode.MARKET.value,
            order=order,
            part_title="PART 2 · 2. 시장 분석 (규모·수요·주요 업체)",
            subtitle=f"{project.industry_category} 내 {market_label(project)} 시장의 외형 규모·검색 수요 추이·유통 변화·플레이어 구도 정리",
            slide_topics=[
                "2-1~2-2: 글로벌·국내 시장 규모 및 시즌별 검색 수요 변동 흐름",
                "2-3~2-4: 유통 채널 전환 신호·규제 체크 및 국내 플레이어 포지션",
            ],
            kpi_chips=[
                {"label": "시장 확보 팩트", "value": f"{len(market_facts)}건", "delta": project.industry_category[:18], "basis": "산업 리서치"},
                {"label": "비교 검색 시리즈", "value": f"{len(search_dl)}종", "delta": "주간 시계열", "basis": "네이버 데이터랩"},
            ],
            footnote=f"PART 2 범위: {project.industry_category} 내 {market_label(project)} 거시 환경 및 카테고리 신호",
        )
    )
    order += 1

    # 2-1. 시장 규모 & 성장률
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.MARKET.value,
            slide_order=order,
            slide_type="MARKET_OVERVIEW",
            title="2-1. 시장 분석 — 글로벌·국내 시장 규모 및 거시 성장 지표",
            headcopy=f"{market_label(project)} 시장의 외형 성장과 실수요 간 괴리 및 핵심 성장 동인 진단",
            kpi_cards_json=[],
            table_json={
                "headers": ["시장 지표/기관", "규모/수치", "비고/기준연도"],
                "rows": [["글로벌·국내 시장 규모", "-", "-"]],
            },
            # 시장 규모는 단위·기준이 다른 수치가 섞이기 쉬워 막대 차트를 기본으로 두지 않는다.
            # LLM 이 같은 단위의 연도별 시계열을 줄 때만 _apply_synthesis 에서 MARKET_SIZE_SERIES 를 붙인다.
            visual_assets_json=[],
            bullets_json=facts_to_bullets(market_facts, fallback_claim=f"{market_label(project)} 시장 규모 및 성장률"),
            footnote="출처: Perplexity 거시 리서치 인용 보고서 및 통계 자료",
        )
    )
    order += 1

    # 2-2. 시즌별 검색 관심도 및 거시 수요 흐름
    decoupling = DataLabMetricsService.detect_macro_own_decoupling(search_dl)
    dl_peaks = [
        {"label": d.group_label, "date": d.peak_date, "value": round(float(d.peak_value or 0.0), 1)}
        for d in search_dl[:5]
        if d.peak_date
    ]

    base_2_2_hc = (
        f"조사 기간({project.period_start}~{project.period_end}) 카테고리 검색 지수 파동과 성수기·이슈성 수요 피크 분석"
    )
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.MARKET.value,
            slide_order=order,
            slide_type="MARKET_DEMAND_TREND",
            title="2-2. 시장 분석 — 시즌별 검색 관심도 및 카테고리 수요 변곡점",
            headcopy=(
                f"{decoupling['headline_hint']}"
                if decoupling.get("is_decoupled")
                else base_2_2_hc
            ),
            table_json=None,
            visual_assets_json=_attach_reading_guide(
                [
                    {
                        "asset_type": "DATALAB_TREND_CHART",
                        "title": f"{market_label(project)} 카테고리 주간 검색 관심도 흐름",
                        "caption": dl_note,
                        "metadata": {"decoupling": decoupling, "peaks": dl_peaks},
                    }
                ],
                "최댓값=100 상대지수 기준; 카테고리 평균 대비 자사 성장률 격차(±12%p 이상·역방향)를 디커플링으로 판별",
            ),
            bullets_json=facts_to_bullets(market_facts, fallback_claim="검색 시계열 상 피크 구간과 시즌성 수요 드라이버 해석"),
            footnote=dl_note,
        )
    )
    order += 1

    # 2-3. 유통 신호 & 규제
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.MARKET.value,
            slide_order=order,
            slide_type="MARKET_SIGNALS",
            title="2-3. 시장 분석 — 카테고리 신호·유통 변화 및 규제 환경",
            headcopy=f"{market_label(project)} 카테고리 내 객단가·온라인 전환 신호 및 표시·광고/품질 규제 체크포인트",
            table_json={
                "headers": ["카테고리 신호/이슈", "구체적 시장 변화 및 수치", "시사점"],
                "rows": [["유통·가격 신호", "-", "-"]],
            },
            bullets_json=facts_to_bullets(market_facts[1:] or market_facts, fallback_claim="유통 채널 변화 및 규제 이슈 요약"),
            footnote="출처: Perplexity 산업 동향 및 규제 리서치",
        )
    )
    order += 1

    # 2-4. 국내 플레이어 지형
    # 가격대는 3-2 로 일원화하고, 확인되지 않은 채널 값은 넣지 않는다.
    player_rows = [
        ["자사 (주력)", project.brand_name, f"{project.product_name} 중심", "-"],
    ] + [
        ["경쟁군", c.brand_name, c.product_name, "-"]
        for c in project.competitors
    ]
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.MARKET.value,
            slide_order=order,
            slide_type="MARKET_PLAYERS",
            title="2-4. 시장 분석 — 국내 플레이어 지형 및 포지션 구분",
            headcopy=f"국내 {market_label(project)} 시장 내 {project.brand_name}와 주요 경쟁 플레이어의 포지션·유통 구조화",
            table_json={
                "headers": ["구분", "브랜드", "핵심 포지션 근거", "주력 채널"],
                "rows": player_rows[:6],
            },
            bullets_json=_with_bridge_bullet(
                facts_to_bullets(market_facts, fallback_claim="국내 주요 플레이어 유형별 경쟁 구도 요약"),
                "MARKET_PLAYERS",
            ),
            footnote="출처: Perplexity 산업 플레이어 리서치 및 공식 유통 채널 자료",
        )
    )
    order += 1
    return slides, order


def build_competitor_section_slides(
    *,
    project: Project,
    sources: list[RawSourceItem],
    facts: list[FactItem],
    facts_by_sec: dict[str, list[FactItem]],
    search_dl: list[DataLabSeries],
    sns_posts: list[SnsTopPost],
    comp_sns: list[SnsTopPost],
    asset_by_id: dict[str, MediaAsset],
    dl_note: str,
    start_order: int,
    comp_breakout: list[SnsTopPost] | None = None,
) -> tuple[list[SlideDraft], int]:
    """Build Part 3 (Competitor Analysis): divider + matrix + price + 1:1 details + SNS + Press + 6-axis heatmap + tactics."""
    slides: list[SlideDraft] = []
    order = start_order
    comp_facts = facts_by_sec.get(SectionCode.COMPETITOR.value, [])
    brands = [project.brand_name, *[c.brand_name for c in project.competitors[:4]]]
    press_summary = PressMetricsService.summarize_press(sources=sources, brand_names=brands)

    slides.append(
        make_section_divider(
            project_id=project.id,
            section_code=SectionCode.COMPETITOR.value,
            order=order,
            part_title="PART 3 · 3. 경쟁사 분석 (1:1 심층 비교·마케팅 6분야)",
            subtitle=f"{len(project.competitors)}개 직접 경쟁 제품 대상 검색 점유율(SoS)·1:1 심층 해부·SNS·보도량·마케팅 6분류 강도 대조",
            slide_topics=[
                "3-1~3-2: 경쟁 세트 SoS·쇼핑 관심도 및 동일 규격 가격 포지션",
                f"3-3: 경쟁사별({len(project.competitors[:4])}개) 1:1 제품·메시지·강약점 심층 분석",
                "3-4~3-7: 경쟁 SNS TOP 5, 언론 보도량 비교 및 마케팅 6분류 히트맵",
            ],
            kpi_chips=[
                {"label": "직접 경쟁 제품", "value": f"{len(project.competitors)}종", "delta": "1:1 동일 카테고리", "basis": "경쟁 세트"},
                {"label": "경쟁 SNS TOP", "value": f"{len(comp_sns)}건", "delta": "공식 채널 추출", "basis": "ScrapeCreators"},
                {"label": "언론 보도 비교", "value": f"{press_summary['total_articles']}건", "delta": f"{len(brands)}개 브랜드 합산", "basis": "보도 건수 집계"},
            ],
            footnote=f"PART 3 범위: {project.brand_name} vs {', '.join(c.brand_name for c in project.competitors) or '경쟁군'}",
        )
    )
    order += 1

    # 3-1. 검색 점유율(SoS) — 같은 숫자를 KPI·표로 반복하지 않고 차트 하나로 보여준다
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.COMPETITOR.value,
            slide_order=order,
            slide_type="COMPETITOR_MATRIX",
            title="3-1. 경쟁사 분석 — 브랜드별 검색 점유율(SoS)·쇼핑 관심 비교",
            headcopy=f"네이버 데이터랩 기준 {project.brand_name} vs {len(project.competitors)}개 경쟁 브랜드 검색 점유율과 쇼핑 관심 격차 비교",
            kpi_cards_json=[],
            table_json=None,
            visual_assets_json=[
                {
                    "asset_type": "DATALAB_SOS_BAR",
                    "title": "경쟁군 검색(SoS) vs 쇼핑 관심 점유율 비교 (%)",
                    "caption": dl_note,
                }
            ],
            bullets_json=facts_to_bullets(comp_facts, fallback_claim="경쟁 브랜드별 핵심 포지셔닝 및 SoS 격차 진단"),
            footnote=dl_note,
        )
    )
    order += 1

    # 3-2. 검색 포지셔닝 2x2 맵 & 가격 포지션
    pos_points = [
        {
            "label": d.group_label,
            "sos": round(float(d.share_of_search_pct or 0.0), 1),
            "growth": round(float(d.growth_rate_pct or 0.0), 1),
            "is_own": d.owner_type == "OWN",
        }
        for d in search_dl[:6]
    ]
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.COMPETITOR.value,
            slide_order=order,
            slide_type="COMPETITOR_PRICE_TREND",
            title="3-2. 경쟁사 분석 — 검색 점유율·성장률 2x2 포지셔닝",
            headcopy=f"자사({project.brand_name}) 대비 경쟁 브랜드별 검색 점유율·모멘텀 사분면 비교",
            visual_assets_json=_attach_reading_guide(
                [
                    {
                        "asset_type": "POSITIONING_MAP_2X2",
                        "title": "검색 점유율(SoS) × 성장률(%) 2x2 포지셔닝 맵",
                        "caption": dl_note,
                        "metadata": {"points": pos_points},
                    }
                ]
                if len(pos_points) >= 3
                else [
                    {
                        "asset_type": "DATALAB_SOS_BAR",
                        "title": "브랜드별 검색 점유율(SoS) 비교 (%)",
                        "caption": dl_note,
                    }
                ],
                "X축=검색 점유율(SoS %), Y축=전후반기 검색 증감률(%) · 점선은 평균 점유율과 증감 0%",
            ),
            # 가격 표는 LLM 이 실제 가격(원/만원)을 준 경우에만 _apply_synthesis 에서 채운다.
            table_json=None,
            bullets_json=facts_to_bullets(comp_facts, fallback_claim="검색 점유율·모멘텀 사분면별 경쟁 구도 분석"),
            footnote=dl_note,
        )
    )
    order += 1

    # 3-3. 경쟁사 1:1 개별 심층 분석 (up to 4 competitors; at least 1 placeholder slot if 0 competitors configured)
    brand_counts = {b["label"]: int(b.get("value", 0)) for b in press_summary["brand_items"]}
    comp_targets: list[CompetitorTarget] = list(project.competitors[:4])
    for c_idx, comp in enumerate(comp_targets, start=1):
        c_facts = _filter_brand_facts(facts, comp.brand_name) or comp_facts
        c_dl = next((d for d in search_dl if comp.brand_name.lower() in d.group_label.lower()), None)
        c_press = brand_counts.get(comp.brand_name, 0)
        slides.append(
            SlideDraft(
                project_id=project.id,
                section_code=SectionCode.COMPETITOR.value,
                slide_order=order,
                slide_type="COMPETITOR_DETAIL",
                title=f"3-3-{c_idx}. 경쟁사 1:1 심층 — {comp.brand_name} '{comp.product_name}'",
                headcopy=(
                    f"{comp.brand_name} '{comp.product_name}'의 검색 점유({c_dl.share_of_search_pct:.1f}% · {c_dl.growth_rate_pct:+.1f}%)"
                    if c_dl
                    else f"{comp.brand_name} '{comp.product_name}'의 제품 차별점·가격·SNS/PR 활동 전수 진단"
                ),
                kpi_cards_json=[
                    {"label": "검색 점유율(SoS)", "value": f"{c_dl.share_of_search_pct:.1f}%" if c_dl else "-", "delta": f"{c_dl.growth_rate_pct:+.1f}%" if c_dl else "-", "basis": "데이터랩"},
                    {"label": "언론 보도 기사", "value": f"{c_press}건", "delta": "News/PR", "basis": comp.brand_name},
                ],
                table_json={
                    "headers": ["비교 항목", f"{comp.brand_name} 현황", f"자사({project.brand_name}) 대비 시사점"],
                    "rows": [
                        ["주력 모델·스펙", comp.product_name, f"{project.product_name}과 직접 소구점 대조"],
                    ],
                },
                bullets_json=facts_to_bullets(c_facts, fallback_claim=f"{comp.brand_name} {comp.product_name}의 핵심 강점·약점 및 마케팅 전술 요약"),
                footnote=f"출처: Perplexity {comp.brand_name} 1:1 딥리서치·데이터랩·SNS·언론 보도",
            )
        )
        order += 1

    # 3-4. 경쟁사 공식 SNS TOP 5 — 경쟁사별로 분리해 한 브랜드만 노출되거나 이름이 섞이지 않게 한다
    comp_sns_by_brand: dict[str, list[SnsTopPost]] = {}
    ordered_comp_labels: list[str] = []
    preferred_order = [c.brand_name for c in project.competitors[:4]]
    for cp in comp_sns:
        bl = (cp.brand_label or "").strip() or "경쟁사"
        comp_sns_by_brand.setdefault(bl, []).append(cp)
    for pref in preferred_order:
        if pref in comp_sns_by_brand:
            ordered_comp_labels.append(pref)
    for bl in comp_sns_by_brand:
        if bl not in ordered_comp_labels:
            ordered_comp_labels.append(bl)

    comp_followers_by_brand: dict[str, int] = {}
    comp_transcript_by_url: dict[str, str] = {}
    for src in sources:
        meta = src.metadata_json if isinstance(src.metadata_json, dict) else {}
        if meta.get("is_account_profile") and meta.get("owner_type") == "COMPETITOR":
            bl = str(meta.get("brand_label") or "").strip()
            fl = int(meta.get("followers") or 0)
            if bl and fl > comp_followers_by_brand.get(bl, 0):
                comp_followers_by_brand[bl] = fl
        if src.source_url and meta.get("transcript_excerpt"):
            comp_transcript_by_url[src.source_url] = str(meta["transcript_excerpt"])

    if ordered_comp_labels:
        total_comp_sns_slides = len(ordered_comp_labels)
        for b_idx, b_label in enumerate(ordered_comp_labels, start=1):
            b_posts = sorted(
                comp_sns_by_brand[b_label],
                key=lambda p: (p.rank_order, -float(p.engagement_score or 0)),
            )[:5]
            plats = sorted({str(p.platform or "").upper() for p in b_posts if p.platform})
            plat_str = "/".join(plats) if plats else "SNS"
            prefix = f"3-4 ({b_idx}/{total_comp_sns_slides})." if total_comp_sns_slides > 1 else "3-4."
            slides.append(
                SlideDraft(
                    project_id=project.id,
                    section_code=SectionCode.COMPETITOR.value,
                    slide_order=order,
                    slide_type="COMPETITOR_SNS_TOP5",
                    title=f"{prefix} 경쟁사 분석 — {b_label} 공식 {plat_str} 인기 게시물 TOP 5",
                    headcopy=f"{b_label} 공식 {plat_str} 고성과 콘텐츠 포맷과 소비자 반응 패턴 분석",
                    kpi_cards_json=[],
                    bullets_json=_sns_bullets_for_posts(
                        b_posts,
                        empty_claim=f"{b_label} 관심도 비교는 3-1 검색 점유율에서 확인",
                        platform_label=f"{b_label} {plat_str}",
                    ),
                    visual_assets_json=_sns_cards_for_posts(
                        b_posts,
                        asset_by_id,
                        follower_count=comp_followers_by_brand.get(b_label),
                        transcript_by_url=comp_transcript_by_url,
                    ),
                    footnote=f"출처: {b_label} 공식 {plat_str} 기간 내 인기 게시물 TOP {len(b_posts)}",
                )
            )
            order += 1
    else:
        slides.append(
            SlideDraft(
                project_id=project.id,
                section_code=SectionCode.COMPETITOR.value,
                slide_order=order,
                slide_type="COMPETITOR_SNS_TOP5",
                title="3-4. 경쟁사 분석 — 경쟁사 공식 SNS 인기 게시물 TOP 5",
                headcopy="경쟁사 공식 채널 고성과 콘텐츠 포맷과 크리에이터 협업 반응 패턴 비교",
                kpi_cards_json=[],
                bullets_json=_sns_bullets_for_posts(
                    [],
                    empty_claim="경쟁 브랜드 관심도 비교는 3-1 검색 점유율에서 확인",
                    platform_label="ScrapeCreators",
                ),
                visual_assets_json=[],
                footnote="출처: 경쟁사 공식 SNS 기간 내 인기 게시물 TOP 5",
            )
        )
        order += 1

    # 3-4. 경쟁사 급성장 콘텐츠 — 경쟁사 계정별 평소 대비 반응 급증 게시물 (있을 때만)
    comp_breakout_slide = build_breakout_slide(
        project=project,
        section_code=SectionCode.COMPETITOR.value,
        order=order,
        slide_type="COMPETITOR_SNS_BREAKOUT",
        title="3-4. 경쟁사 분석 — 경쟁사 공식 SNS 기간 내 급성장 콘텐츠 (평소 대비 반응 급증)",
        scope_label="경쟁사",
        breakout_posts=comp_breakout or [],
        top_posts=comp_sns,
        asset_by_id=asset_by_id,
    )
    if comp_breakout_slide is not None:
        slides.append(comp_breakout_slide)
        order += 1

    # 3-5. 자사 vs 경쟁사 언론 보도량 비교
    brand_bar_items = [b for b in press_summary["brand_items"] if int(b.get("value", 0)) > 0]
    topic_matrix = press_summary.get("brand_topic_matrix") or {}
    # 브랜드별 대표 헤드라인 1건씩 — 같은 브랜드 기사가 표를 다 차지하지 않게 한다.
    headline_rows = [
        [r[1], r[2], r[3], _format_publisher_or_host(r[4])]
        for r in press_summary.get("brand_headline_rows") or []
    ]
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.COMPETITOR.value,
            slide_order=order,
            slide_type="COMPETITOR_PRESS",
            title="3-5. 경쟁사 분석 — 자사·경쟁사 언론 보도(News/PR) 비교",
            headcopy=f"{project.brand_name} vs 경쟁 브랜드 언론 보도 비중과 핵심 PR 이슈 대조",
            table_json=(
                {"headers": ["브랜드", "주제 분류", "대표 보도 헤드라인", "매체"], "rows": headline_rows}
                if headline_rows
                else None
            ),
            visual_assets_json=(
                [
                    {
                        "asset_type": "PRESS_BRAND_TOPIC_STACKED",
                        "title": "브랜드별 언론 보도량 · 주제 구성 (건)",
                        "caption": "브랜드별 언론 보도 주제 구성",
                        "metadata": {
                            "unit": "건",
                            "items": press_summary["brand_items"],
                            "topics": topic_matrix.get("topics") or [],
                            "rows": topic_matrix.get("rows") or [],
                        },
                    }
                ]
                if brand_bar_items
                else []
            ),
            bullets_json=facts_to_bullets(comp_facts, fallback_claim="브랜드별 홍보(PR) 주력 주제 및 언론 노출 격차 분석"),
            footnote="출처: 국내 주요 언론 보도 기사",
        )
    )
    order += 1

    # 3-6. 마케팅 활동 6분류 히트맵
    heatmap_rows: list[dict[str, Any]] = []
    brand_axis_evidence: dict[str, list[dict[str, Any]]] = {b: [] for b in brands}
    for axis_name, kws in MARKETING_6_AXES:
        scores: list[dict[str, Any]] = []
        for b in brands:
            b_srcs = _filter_brand_sources(sources, b, excluded=project_excluded_brands(project))
            matched = [
                s
                for s in b_srcs
                if any(kw in f"{s.title or ''} {s.content or ''}".lower() for kw in kws)
            ]
            score = min(5, max(1, 1 + len(matched))) if b_srcs else 1
            cell: dict[str, Any] = {"brand": b, "score": score, "evidence_count": len(matched)}
            ev_list: list[dict[str, Any]] = []
            if matched:
                ev_list = [
                    {
                        "title": smart_truncate(clean_slide_text(m.title or m.evidence_quote), 80),
                        "quote": smart_truncate(clean_slide_text(m.evidence_quote or m.title), 96),
                        "channel": channel_label(m.channel),
                        "source_url": m.source_url,
                        "thumbnail_path": next(
                            (
                                a.local_path
                                for a in (getattr(m, "media_assets", None) or [])
                                if a.is_valid and a.local_path
                            ),
                            None,
                        ),
                    }
                    for m in matched[:3]
                ]
                cell["evidence"] = ev_list
            scores.append(cell)
            top_ev = ev_list[0]["quote"] if ev_list else "-"
            brand_axis_evidence[b].append(
                {
                    "axis": axis_name,
                    "score": score,
                    "grade": score_to_marketing_grade(score),
                    "summary": top_ev,
                    "evidence": ev_list,
                }
            )
        heatmap_rows.append({"axis": axis_name, "scores": scores})

    comp_cols = list(brands)
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.COMPETITOR.value,
            slide_order=order,
            slide_type="COMPETITOR_MARKETING_6",
            title="3-6. 경쟁사 분석 — 브랜드별 마케팅 활동 6분류 강도 히트맵",
            headcopy="디지털 캠페인·이벤트·SNS·인플루언서·바이럴·PR 6개 축 기준 브랜드별 활동 집중도 비교",
            table_json=None,
            visual_assets_json=_attach_reading_guide(
                [
                    {
                        "asset_type": "MARKETING_HEATMAP",
                        "title": "마케팅 활동 6분류 × 브랜드 실행 강도 (1~5점)",
                        "caption": "브랜드별 마케팅 활동 강도 (1~5점, 브랜드별 상세 근거는 다음 장표 확인)",
                        "metadata": {"brands": comp_cols, "rows": heatmap_rows},
                    }
                ],
                "1~5점 = 미미·약함·보통·우수·최상, 브랜드별 세부 근거는 이어지는 3-7 장표에서 확인",
            ),
            bullets_json=_with_bridge_bullet(
                facts_to_bullets(comp_facts, fallback_claim="6분류 활동 축별 자사 공백 및 경쟁사 강점 영역"),
                "COMPETITOR_MARKETING_6",
            ),
            footnote="출처: Perplexity 마케팅 활동 리서치 및 SNS·커뮤니티·언론 보도",
        )
    )
    order += 1

    # 3-7. 브랜드별 마케팅 활동 6분류 세부 근거 장표 (자사 + 모든 경쟁사 각 1장)
    total_brand_mkt = len(comp_cols)
    for b_idx, b_name in enumerate(comp_cols, start=1):
        is_own_b = b_idx == 1
        role_label = "자사" if is_own_b else "경쟁사"
        axes_info = brand_axis_evidence.get(b_name) or []
        b_sources = _filter_brand_sources(sources, b_name, excluded=project_excluded_brands(project))
        b_facts = _filter_brand_facts(facts, b_name)
        ref_images = _extract_source_images(b_sources, limit=2)
        rows = [
            [
                ax["axis"],
                f"{ax['score']}점 ({ax['grade']})",
                ax["summary"] if ax["summary"] else "-",
            ]
            for ax in axes_info
        ]
        ev_items: list[dict[str, Any]] = []
        for ax in axes_info:
            for ev in (ax.get("evidence") or [])[:1]:
                ev_items.append(
                    {
                        "channel": ev.get("channel") or "웹 리서치",
                        "title": f"[{b_name} · {ax['axis']}] {ev.get('title') or ''}",
                        "quote": ev.get("quote") or ev.get("title") or "",
                        "full_content": ev.get("quote") or "",
                        "source_url": ev.get("source_url"),
                        "thumbnail_path": ev.get("thumbnail_path"),
                    }
                )
        visual_assets: list[dict[str, Any]] = [
            {
                "asset_type": "MARKETING_BRAND_EVIDENCE",
                "title": f"{b_name} 마케팅 6분류 상세 근거",
                "caption": f"{b_name}({role_label}) 영역별 평가 등급 및 대표 사례",
                "metadata": {
                    "brand": b_name,
                    "is_own": is_own_b,
                    "axes": axes_info,
                    "reference_images": ref_images,
                },
            }
        ]
        if ev_items:
            visual_assets.append(
                {
                    "asset_type": "EVIDENCE_INDEX",
                    "title": f"{b_name} 마케팅 근거 인덱스",
                    "metadata": {"items": ev_items},
                }
            )
        slides.append(
            SlideDraft(
                project_id=project.id,
                section_code=SectionCode.COMPETITOR.value,
                slide_order=order,
                slide_type="COMPETITOR_MARKETING_BRAND_DETAIL",
                title=f"3-7 ({b_idx}/{total_brand_mkt}). 마케팅 활동 6분류 세부 근거 — {b_name} ({role_label})",
                headcopy=f"{b_name} 디지털 캠페인·이벤트·SNS·인플루언서·입소문·PR 영역별 등급 및 실제 사례 근거",
                table_json={
                    "headers": ["마케팅 영역", "등급", "대표 캠페인·실행 사례 및 근거"],
                    "rows": rows,
                },
                visual_assets_json=visual_assets,
                bullets_json=facts_to_bullets(
                    b_facts or comp_facts,
                    fallback_claim=f"{b_name} 주요 마케팅 영역별 실행 강점과 공백 진단",
                ),
                footnote=f"출처: {b_name} 마케팅 6분류 리서치·공식 SNS·커뮤니티·언론 보도",
            )
        )
        order += 1

    # 3-8. 6분류 대표 실행 상세 (CASE STUDY BOARD)
    # 실제 수집 이미지가 있는 경쟁사 게시물만 프레임으로 쓰고, 고정 일반론·가짜 컷은 넣지 않는다.
    comp_frames: list[dict[str, Any]] = []
    for cp in comp_sns:
        c_lp = asset_by_id[cp.media_asset_id].local_path if cp.media_asset_id in asset_by_id else None
        if not c_lp:
            continue
        comp_frames.append(
            {
                "tag": f"{cp.brand_label} · {cp.platform}",
                "title": smart_truncate(clean_sns_text(cp.caption), 42) or f"{cp.brand_label} 대표 콘텐츠",
                "caption": format_post_metrics_caption(cp),
                "local_path": c_lp,
                "is_fallback": False,
            }
        )
        if len(comp_frames) >= 3:
            break

    comp_voc_pool = [
        s
        for s in sources
        if any(c.brand_name.lower() in f"{s.title or ''} {s.evidence_quote or ''}".lower() for c in project.competitors[:4])
        and voc_quote_text(s)
    ]
    comp_voc_bubbles = [
        {
            "source": channel_label(s.channel) if s.channel else "소비자 반응",
            "quote": smart_truncate(clean_slide_text(voc_quote_text(s)), 68),
            "tone": "positive" if s.sentiment == "POSITIVE" else "neutral",
        }
        for s in comp_voc_pool[:3]
    ]

    comp_case_asset = _build_case_study_board_asset(
        title="경쟁사 대표 캠페인·마케팅 전술 케이스 보드",
        frames=comp_frames,
        hero_metric_value=(
            (f"조회 {_fmt_kr_num(comp_sns[0].views)}" if comp_sns[0].views > 0 else f"좋아요 {_fmt_kr_num(comp_sns[0].likes)}")
            if comp_sns
            else ""
        ),
        hero_metric_label=f"{comp_sns[0].brand_label} TOP 1 ({comp_sns[0].platform})" if comp_sns else "",
        execution_points=[],
        voc_bubbles=comp_voc_bubbles,
    )

    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.COMPETITOR.value,
            slide_order=order,
            slide_type="COMPETITOR_MARKETING_DETAIL",
            title="3-8. 경쟁사 분석 — 대표 크리에이티브 실행 및 소비자 반응",
            headcopy="경쟁사 고효율 캠페인·인플루언서 시딩·이벤트 전술의 구체적 실행 방식 및 참고 포인트",
            table_json=None,
            visual_assets_json=[comp_case_asset],
            bullets_json=facts_to_bullets(comp_facts[1:] or comp_facts, fallback_claim="경쟁사 주요 마케팅 실행 사례별 성과 포인트 분석"),
            footnote="출처: Perplexity 마케팅 전술 리서치 및 SNS·언론 보도",
        )
    )
    order += 1
    return slides, order


VOC_KEYWORD_TOP_N = 4  # 실발화 장표가 한 장에 4행이므로 키워드도 방향별 4개


def _representative_quotes(entries: list[dict[str, Any]], tags: dict[str, str]) -> list[RawSourceItem]:
    """키워드 순위 항목마다 대표 발화 1건. tags 에 원문 id → '키워드 N건' 을 채운다."""
    picked: list[RawSourceItem] = []
    for entry in entries:
        rep = pick_representative([s for s in entry["sources"] if s not in picked], voc_quote_text)
        if rep is None:
            continue
        picked.append(rep)
        tags[rep.id] = f"{entry['keyword']} {entry['count']}건"
    return picked


def build_voc_keyword_slide(
    *,
    project: Project,
    ranking: dict[str, Any],
    voc_total: int,
    order: int,
) -> SlideDraft:
    """4-3. 긍정·부정(혼합 포함) 반응 키워드 언급 수 순위 (#152)."""
    pos, neg = ranking["positive"], ranking["negative"]
    pos_total, neg_total = ranking["positive_total"], ranking["negative_total"]
    rows: list[list[str]] = []
    for label, entries in (("긍정", pos), ("아쉬움", neg)):
        for e in entries:
            rows.append([label, e["keyword"], f"{e['count']}건", f"{e['share_pct']:.1f}%"])

    def _side_head(label: str, entries: list[dict[str, Any]], total: int) -> str:
        if entries:
            return f"{label}{'은' if label == '아쉬움' else ' 반응은'} '{entries[0]['keyword']}' {entries[0]['count']}건"
        return f"{label}{'은' if label == '아쉬움' else ' 반응은'} 반복 언급 없음 ({label} 발화 {total}건)"

    if pos and neg:
        headcopy = f"{_side_head('긍정', pos, pos_total)}, {_side_head('아쉬움', neg, neg_total)}으로 가장 많이 언급"
    elif pos:
        headcopy = f"{_side_head('긍정', pos, pos_total)}으로 가장 많이 언급, {_side_head('아쉬움', neg, neg_total)}"
    else:
        headcopy = f"{_side_head('아쉬움', neg, neg_total)}으로 가장 많이 언급, {_side_head('긍정', pos, pos_total)}"

    def _side_bullet(label: str, entries: list[dict[str, Any]], total: int) -> dict[str, Any]:
        small = " (표본 적음)" if total < SMALL_SAMPLE_TOTAL else ""
        if not entries:
            return {
                "claim": f"{label}: {KEYWORD_MIN_COUNT}건 이상 반복 언급된 키워드 없음 ({label} 발화 {total}건){small}",
                "evidence_quote": None,
                "source_name": None,
                "source_url": None,
                "fact_id": None,
            }
        top = entries[0]
        rep = pick_representative(top["sources"], voc_quote_text)
        return {
            "claim": f"{label} 반응 1위 '{top['keyword']}' {top['count']}건 ({label} 발화 {total}건 중 {top['share_pct']:.1f}%){small}",
            "evidence_quote": smart_truncate(clean_slide_text(voc_reaction_text(rep)), 95) or None if rep else None,
            "source_name": channel_label(rep.channel) if rep else None,
            "source_url": rep.source_url if rep else None,
            "fact_id": None,
        }

    bullets = [_side_bullet("긍정", pos, pos_total), _side_bullet("아쉬움", neg, neg_total)]
    small_sides = [
        f"{label} 발화 {total}건"
        for label, total in (("긍정", pos_total), ("아쉬움", neg_total))
        if total < SMALL_SAMPLE_TOTAL
    ]
    if small_sides:
        third = f"{', '.join(small_sides)}으로 표본이 적어 순위는 참고용 ({SMALL_SAMPLE_TOTAL}건 미만)"
    else:
        cover = [
            f"{label} 발화의 {sum(e['count'] for e in entries) / max(1, total) * 100:.0f}%"
            for label, entries, total in (("긍정", pos, pos_total), ("아쉬움", neg, neg_total))
            if entries
        ]
        third = f"상위 키워드가 {', '.join(cover)}를 차지"
    bullets.append(
        {"claim": third, "evidence_quote": None, "source_name": None, "source_url": None, "fact_id": None}
    )
    ranked_sources = [src for e in (*pos, *neg) for src in e["sources"]]
    method = "소비자 게시글마다 AI 가 감성과 반응 키워드를 판정하고, 같은 뜻의 키워드를 묶어 긍정, 아쉬움(부정, 혼합)별 건수 집계"
    return SlideDraft(
        project_id=project.id,
        section_code=SectionCode.CONSUMER.value,
        slide_order=order,
        slide_type="CONSUMER_VOC_KEYWORDS",
        title="4-3. 소비자 분석 — 긍정·아쉬움 반응 키워드 순위 (언급 수)",
        headcopy=headcopy,
        table_json={"headers": ["구분", "반응 키워드", "언급 수", "비중"], "rows": rows},
        bullets_json=bullets,
        footnote=(
            f"집계: 소비자 게시글 {voc_total}건 중 긍정 {pos_total}건, 아쉬움(부정, 혼합) {neg_total}건. "
            f"{KEYWORD_MIN_COUNT}건 이상 언급된 키워드만 표시, 비중은 같은 방향 발화 중 해당 키워드 비율. 출처: 커뮤니티, 블로그, 카페 소비자 게시글"
        ),
        evidence_map_json=[
            evidence_group(
                element=ELEMENT_TABLE,
                label="반응 키워드 순위 표",
                data_type=DATA_QUANT,
                method=method,
                method_short=(
                    f"긍정 {pos_total}건, 아쉬움(부정, 혼합) {neg_total}건 중 {KEYWORD_MIN_COUNT}건 이상 언급된 반응 키워드"
                ),
                sources=ranked_sources,
            ),
            evidence_group(
                element=ELEMENT_BULLETS,
                label="핵심 발견",
                data_type=DATA_QUANT,
                method="키워드 순위 표의 건수와 비중, 1위 키워드 대표 발화",
                method_short="키워드 순위 표 기준",
                sources=ranked_sources,
            ),
        ],
    )


def build_consumer_section_slides(
    *,
    project: Project,
    sources: list[RawSourceItem],
    facts_by_sec: dict[str, list[FactItem]],
    start_order: int,
    own_sns: list[SnsTopPost] | None = None,
    comp_sns: list[SnsTopPost] | None = None,
) -> tuple[list[SlideDraft], int]:
    """Build Part 4 (Consumer & Trends & Cross-Industry Benchmarks): divider + 6 detailed slides."""
    slides: list[SlideDraft] = []
    order = start_order
    consumer_facts = facts_by_sec.get(SectionCode.CONSUMER.value, [])
    all_consumer_sources = [s for s in sources if s.section_code == SectionCode.CONSUMER.value]
    # 감성·건수 집계는 소비자 게시글(VOC)만. 리서치 보고서가 '중립 발화'로 섞이지 않게 뺀다 (#132)
    consumer_sources = [s for s in all_consumer_sources if is_voc_source(s)]
    ai_refs = consumer_ai_reference_sources(sources, consumer_facts)

    def _bullets_group() -> dict[str, Any]:
        return evidence_group(
            element=ELEMENT_BULLETS,
            label="핵심 발견",
            data_type=DATA_QUAL,
            method="문장마다 출처로 표시된 원문 인용",
            ai_reference_sources=ai_refs,
        )

    def _ai_table_group(label: str) -> dict[str, Any]:
        return evidence_group(
            element=ELEMENT_TABLE,
            label=label,
            data_type=DATA_QUAL,
            method=AI_SUMMARY_METHOD,
            ai_written=True,
            reference_sources=ai_refs,
        )

    pos_cnt = sum(1 for s in consumer_sources if s.sentiment == "POSITIVE")
    neg_strict = sum(1 for s in consumer_sources if s.sentiment == "NEGATIVE")
    mixed_cnt = sum(1 for s in consumer_sources if s.sentiment == "MIXED")
    neg_cnt = neg_strict + mixed_cnt
    neu_cnt = max(0, len(consumer_sources) - pos_cnt - neg_cnt)
    channel_counts = Counter(s.channel for s in consumer_sources)

    slides.append(
        make_section_divider(
            project_id=project.id,
            section_code=SectionCode.CONSUMER.value,
            order=order,
            part_title="PART 4 · 4. 소비자 분석 (타깃·자사 반응 원인·브랜드 인식)",
            subtitle="사용 장면별 제약·자사 긍정/부정 반응 원인·실발화 및 브랜드별 인식 비교",
            slide_topics=[
                "4-1~4-4: 사용 장면별 제약·득실, VOC 감성 분포, 긍·부정 반응 키워드 순위 및 대표 발화",
                "4-5: 자사 긍정·부정 반응 원인(Why) 심층 분석",
                "4-6: 자사·경쟁 브랜드별 소비자 인식 키워드 비교",
            ],
            kpi_chips=[
                {"label": "분석 VOC 원문", "value": f"{len(consumer_sources)}건", "delta": f"긍정 {pos_cnt} / 우려 {neg_cnt}", "basis": "블로그·카페·커뮤니티"},
                {"label": "긍정 발화 비중", "value": f"{(pos_cnt / max(1, len(consumer_sources))) * 100:.1f}%", "delta": f"{len(channel_counts)}개 채널", "basis": "문맥 감성 분류"},
                {"label": "소비자 검증 팩트", "value": f"{len(consumer_facts)}건", "delta": "원인 분석 포함", "basis": "Perplexity+VOC"},
            ],
            footnote=f"PART 4 범위: {project.brand_name} 타겟 소비자 실사용 VOC 및 자사 반응 원인 분석",
        )
    )
    order += 1

    # 4-1. 핵심 타깃 & 사용 장면(Usage Scenario) 및 기능 득실(Trade-off)
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.CONSUMER.value,
            slide_order=order,
            slide_type="CONSUMER_TARGET",
            title="4-1. 소비자 분석 — 사용 장면별 제약 및 기능의 얻는 것과 잃는 것",
            headcopy=f"{market_label(project)} 실사용 장면별 물리·규정 제약 조건과 기능 선택의 얻는 것과 잃는 것 정리",
            # 장면별 득·실 카드는 LLM 이 실제 근거로 채운 경우에만 그린다 (고정 일반론 금지).
            table_json=None,
            bullets_json=facts_to_bullets(consumer_facts, fallback_claim="사용 상황별 제약 조건 및 기능의 얻는 것과 잃는 것 차이"),
            footnote="출처: Perplexity 소비자 타깃 리서치 및 커뮤니티 소비자 게시글",
            evidence_map_json=[_ai_table_group("사용 장면 표"), _bullets_group()],
        )
    )
    order += 1

    # 4-2. VOC 감성 & 출처 분포
    channel_items = [
        {"label": channel_label(ch), "value": cnt, "share_pct": round((cnt / max(1, len(consumer_sources))) * 100, 1)}
        for ch, cnt in channel_counts.most_common(6)
    ]

    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.CONSUMER.value,
            slide_order=order,
            slide_type="CONSUMER_VOC",
            title="4-2. 소비자 분석 — 커뮤니티·블로그·카페 VOC 감성 및 출처 분포",
            headcopy=(
                f"{project.product_name} 소비자 반응 중 긍정 {pos_cnt / max(1, len(consumer_sources)) * 100:.1f}%, 아쉬움·고민 {neg_cnt / max(1, len(consumer_sources)) * 100:.1f}%"
                if consumer_sources
                else f"{project.product_name} 소비자 반응 긍정·아쉬움 분포와 채널 비중"
            ),
            kpi_cards_json=[],
            table_json=None,
            visual_assets_json=[
                {
                    "asset_type": "CONSUMER_KBF_CHART",
                    "title": "소비자 반응 긍정·부정 분포 및 채널별 비중",
                    "metadata": {"positive": pos_cnt, "negative": neg_cnt, "neutral": neu_cnt, "channels": channel_items},
                    "caption": "블로그·카페·커뮤니티 소비자 발화의 긍정·아쉬움·중립 비중",
                }
            ],
            bullets_json=facts_to_bullets(consumer_facts, fallback_claim="채널별 VOC 집중 주제 및 감성 분포 해석"),
            footnote="출처: 네이버 블로그·카페·더쿠·디시인사이드·에펨코리아·클리앙 소비자 게시글",
            evidence_map_json=[
                evidence_group(
                    element=ELEMENT_CHART,
                    label="감성 및 채널 분포 차트",
                    data_type=DATA_QUANT,
                    method="커뮤니티, 블로그 소비자 게시글을 긍정, 중립, 부정과 채널별로 분류해 건수 집계",
                    method_short="감성 및 채널별 분류",
                    sources=consumer_sources,
                ),
                _bullets_group(),
            ],
        )
    )
    order += 1

    # 4-3. 긍·부정 반응 키워드 순위 (#152) — 전체 발화에서 많이 언급된 반응부터 보여준다
    # 순위 장표는 2건 이상 반복 언급된 키워드만 (#154). 실발화 장표는 1건 키워드까지 건수를 붙여 보여준다.
    voc_ranking = rank_voc_keywords(consumer_sources, top_n=VOC_KEYWORD_TOP_N)
    has_voc_ranking = bool(voc_ranking["positive"] or voc_ranking["negative"])
    keyword_ranking = rank_voc_keywords(consumer_sources, top_n=VOC_KEYWORD_TOP_N, min_count=KEYWORD_MIN_COUNT)
    if keyword_ranking["positive"] or keyword_ranking["negative"]:
        slides.append(
            build_voc_keyword_slide(
                project=project,
                ranking=keyword_ranking,
                voc_total=len(consumer_sources),
                order=order,
            )
        )
        order += 1

    # 4-4. 실발화 원문 — 키워드 순위가 있으면 상위 키워드마다 대표 발화 1건 (임의 선택 방지)
    quote_tags: dict[str, str] = {}
    if has_voc_ranking:
        pos_quotes = _representative_quotes(voc_ranking["positive"], quote_tags)
        neg_quotes = _representative_quotes(voc_ranking["negative"], quote_tags)
    else:
        pos_quotes = [s for s in consumer_sources if s.sentiment == "POSITIVE"][:3]
        neg_quotes = [s for s in consumer_sources if s.sentiment == "NEGATIVE"][:3]
        if len(neg_quotes) < 2:
            mixed_quotes = [s for s in consumer_sources if s.sentiment == "MIXED" and s not in neg_quotes]
            neg_quotes.extend(mixed_quotes[: max(0, 3 - len(neg_quotes))])
    voice_rows: list[list[str]] = []
    voc_evidence_items: list[dict[str, Any]] = []

    def _quote_head(src: RawSourceItem) -> str:
        tag = quote_tags.get(src.id)
        head = f"{tag}, {channel_label(src.channel)}" if tag else channel_label(src.channel)
        return head[:24]  # PPTX 인용 카드는 [ ] 안 24자까지를 출처 줄로 읽는다

    for i in range(max(len(pos_quotes), len(neg_quotes), 1)):
        pq = smart_truncate(voc_reaction_text(pos_quotes[i]), 110) if i < len(pos_quotes) else ""
        nq = smart_truncate(voc_reaction_text(neg_quotes[i]), 110) if i < len(neg_quotes) else ""
        p_cell = f"[{_quote_head(pos_quotes[i])}] {pq}" if pq else ""
        n_cell = f"[{_quote_head(neg_quotes[i])}] {nq}" if nq else ""
        if p_cell or n_cell:
            voice_rows.append([p_cell, n_cell])
        if i < len(pos_quotes):
            ps = pos_quotes[i]
            voc_evidence_items.append(
                {
                    "sentiment": "POSITIVE",
                    "keyword": quote_tags.get(ps.id),
                    "channel": channel_label(ps.channel),
                    "title": clean_slide_text(ps.title)[:100],
                    "quote": pq,
                    "full_content": clean_slide_text(voc_full_text(ps))[:360],
                    "source_url": ps.source_url,
                    "published_at": ps.published_at.strftime("%Y-%m-%d") if ps.published_at else None,
                    "thumbnail_path": next(
                        (a.local_path for a in (getattr(ps, "media_assets", None) or []) if a.is_valid and a.local_path),
                        None,
                    ),
                }
            )
        if i < len(neg_quotes):
            ns = neg_quotes[i]
            voc_evidence_items.append(
                {
                    "sentiment": "NEGATIVE",
                    "keyword": quote_tags.get(ns.id),
                    "channel": channel_label(ns.channel),
                    "title": clean_slide_text(ns.title)[:100],
                    "quote": nq,
                    "full_content": clean_slide_text(voc_full_text(ns))[:360],
                    "source_url": ns.source_url,
                    "published_at": ns.published_at.strftime("%Y-%m-%d") if ns.published_at else None,
                    "thumbnail_path": next(
                        (a.local_path for a in (getattr(ns, "media_assets", None) or []) if a.is_valid and a.local_path),
                        None,
                    ),
                }
            )

    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.CONSUMER.value,
            slide_order=order,
            slide_type="CONSUMER_VOC_VOICES",
            title="4-4. 소비자 분석 — 실발화 원문: 선택 이유 vs 불만·이탈 요인",
            headcopy="커뮤니티·블로그·리뷰 실사용 원문에서 검증된 핵심 추천 근거와 이탈·불만 트리거 대조",
            table_json=(
                {"headers": ["믿고 사는 이유 (긍정 KBF 발화)", "이탈·고민 요인 (부정/허들 발화)"], "rows": voice_rows[:4]}
                if voice_rows
                else None
            ),
            visual_assets_json=(
                [
                    {
                        "asset_type": "EVIDENCE_INDEX",
                        "title": "VOC 원문 근거 인덱스",
                        "metadata": {"items": voc_evidence_items},
                    }
                ]
                if voc_evidence_items
                else []
            ),
            bullets_json=facts_to_bullets(consumer_facts, fallback_claim="실사용 후기 내 반복 등장 키워드 및 원문 신뢰 요인"),
            footnote=(
                f"선정 기준: {REPRESENTATIVE_RULE} ([ ] 안 건수는 4-3 키워드 언급 수). 출처: 커뮤니티, 블로그, 카페 소비자 게시글 원문"
                if has_voc_ranking
                else "출처: 커뮤니티·블로그·카페 소비자 게시글 원문"
            ),
            evidence_map_json=[
                evidence_group(
                    element=ELEMENT_TABLE,
                    label="실발화 원문 표",
                    data_type=DATA_QUAL,
                    method=(
                        f"긍정, 부정 소비자 게시글 원문 인용. {REPRESENTATIVE_RULE}"
                        if has_voc_ranking
                        else "긍정, 부정 소비자 게시글 원문 인용"
                    ),
                    method_short=REPRESENTATIVE_RULE_SHORT if has_voc_ranking else None,
                    sources=[*pos_quotes, *neg_quotes],
                    ai_reference_sources=ai_refs,
                ),
                _bullets_group(),
            ],
        )
    )
    order += 1

    # 4-5. 자사 긍정·부정 반응 원인 심층 분석 (Why)
    own_cons_srcs = _filter_brand_sources(
        consumer_sources, project.brand_name, excluded=project_excluded_brands(project)
    ) or consumer_sources
    own_pos_srcs = [s for s in own_cons_srcs if s.sentiment == "POSITIVE"][:3]
    own_neg_srcs = [s for s in own_cons_srcs if s.sentiment in {"NEGATIVE", "MIXED"}][:3]
    own_sent_rows: list[list[str]] = []
    own_sent_evidence: list[dict[str, Any]] = []
    for s in own_pos_srcs:
        q = smart_truncate(clean_slide_text(voc_quote_text(s)), 74)
        own_sent_rows.append(["긍정", "만족 요인", q or "-", channel_label(s.channel)])
        own_sent_evidence.append(
            {
                "sentiment": "POSITIVE",
                "channel": channel_label(s.channel),
                "title": clean_slide_text(s.title)[:100],
                "quote": q,
                "full_content": clean_slide_text(voc_full_text(s))[:360],
                "source_url": s.source_url,
                "thumbnail_path": next(
                    (a.local_path for a in (getattr(s, "media_assets", None) or []) if a.is_valid and a.local_path),
                    None,
                ),
            }
        )
    for s in own_neg_srcs:
        q = smart_truncate(clean_slide_text(voc_quote_text(s)), 74)
        own_sent_rows.append(["부정", "불만·이탈 요인", q or "-", channel_label(s.channel)])
        own_sent_evidence.append(
            {
                "sentiment": "NEGATIVE",
                "channel": channel_label(s.channel),
                "title": clean_slide_text(s.title)[:100],
                "quote": q,
                "full_content": clean_slide_text(voc_full_text(s))[:360],
                "source_url": s.source_url,
                "thumbnail_path": next(
                    (a.local_path for a in (getattr(s, "media_assets", None) or []) if a.is_valid and a.local_path),
                    None,
                ),
            }
        )

    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.CONSUMER.value,
            slide_order=order,
            slide_type="OWN_SENTIMENT_DEEP_DIVE",
            title=f"4-5. 소비자 분석 — {project.brand_name} 긍정·부정 반응의 구체적 원인 분석",
            headcopy=f"{project.brand_name} {project.product_name}에 대한 소비자 만족 이유와 불만·이탈 원인 심층 진단",
            table_json=(
                {
                    "headers": ["구분", "핵심 요인", "왜 그렇게 느끼는가 (구체적 이유)", "근거·시사점"],
                    "rows": own_sent_rows[:6],
                }
                if own_sent_rows
                else None
            ),
            visual_assets_json=(
                [
                    {
                        "asset_type": "EVIDENCE_INDEX",
                        "title": f"{project.brand_name} 반응 원인 근거 인덱스",
                        "metadata": {"items": own_sent_evidence},
                    }
                ]
                if own_sent_evidence
                else []
            ),
            bullets_json=facts_to_bullets(
                _filter_brand_facts(consumer_facts, project.brand_name) or consumer_facts,
                fallback_claim=f"{project.brand_name} 긍정 자산 강화 및 부정·이탈 원인 해소 포인트",
            ),
            footnote=f"출처: {project.brand_name} 소비자 반응 심층 리서치 및 블로그·카페·커뮤니티 후기",
            evidence_map_json=[
                evidence_group(
                    element=ELEMENT_TABLE,
                    label="반응 원인 표",
                    data_type=DATA_QUAL,
                    method="자사 언급 소비자 게시글 원문 인용",
                    sources=[*own_pos_srcs, *own_neg_srcs],
                    ai_reference_sources=ai_refs,
                ),
                _bullets_group(),
            ],
        )
    )
    order += 1

    # 4-6. 브랜드별 소비자 인식 비교
    compare_brands = [project.brand_name, *[c.brand_name for c in project.competitors[:4]]]
    comp_brand_rows = []
    brand_sentiment_rows: list[dict[str, Any]] = []
    brand_chart_sources: list[RawSourceItem] = []
    brand_quote_sources: list[RawSourceItem] = []
    for b_idx, b in enumerate(compare_brands):
        b_srcs = _filter_brand_sources(consumer_sources, b, excluded=project_excluded_brands(project))
        brand_chart_sources.extend(s for s in b_srcs if s not in brand_chart_sources)
        b_pos = sum(1 for s in b_srcs if s.sentiment == "POSITIVE")
        b_neg = sum(1 for s in b_srcs if s.sentiment in {"NEGATIVE", "MIXED"})
        b_neu = max(0, len(b_srcs) - b_pos - b_neg)
        brand_sentiment_rows.append(
            {
                "brand": b,
                "positive": b_pos,
                "neutral": b_neu,
                "negative": b_neg,
                "is_own": b_idx == 0,
                "sample_size": len(b_srcs),
                "low_sample": 0 < len(b_srcs) < 5,
            }
        )
        pos_sample = next((s for s in b_srcs if s.sentiment == "POSITIVE"), None)
        neg_sample = next((s for s in b_srcs if s.sentiment in {"NEGATIVE", "MIXED"}), None)
        brand_quote_sources.extend(s for s in (pos_sample, neg_sample) if s is not None)
        comp_brand_rows.append(
            [
                b,
                smart_truncate(voc_quote_text(pos_sample), 48) if pos_sample else "-",
                smart_truncate(voc_quote_text(neg_sample), 48) if neg_sample else "-",
                "-",
            ]
        )

    has_brand_sentiment = any(
        (r["positive"] + r["neutral"] + r["negative"]) > 0 for r in brand_sentiment_rows
    )
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.CONSUMER.value,
            slide_order=order,
            slide_type="CONSUMER_BRAND_COMPARE",
            title="4-6. 소비자 분석 — 자사·경쟁사 브랜드별 소비자 인식 키워드 비교",
            headcopy=f"{project.brand_name} 대비 경쟁 브랜드 선택 시 소비자가 언급하는 인식 격차와 전환 장벽 진단",
            table_json={
                "headers": ["브랜드", "핵심 호감·연상 키워드", "우려·이탈 키워드", "자사 시사점"],
                "rows": comp_brand_rows,
            },
            visual_assets_json=(
                [
                    {
                        "asset_type": "SENTIMENT_STACKED_BAR",
                        "title": "브랜드별 VOC 감성 비율 (100% 누적 비교)",
                        "caption": "브랜드별 소비자 발화의 긍정·중립·부정 비중",
                        "metadata": {"brands": brand_sentiment_rows},
                    }
                ]
                if has_brand_sentiment
                else []
            ),
            bullets_json=facts_to_bullets(consumer_facts, fallback_claim="브랜드 간 소비자 지각 이미지 및 선택 분기 요인"),
            footnote="출처: 커뮤니티·블로그 브랜드별 발화 비교 및 소비자 인식 리서치",
            evidence_map_json=[
                evidence_group(
                    element=ELEMENT_CHART,
                    label="브랜드별 감성 비율 차트",
                    data_type=DATA_QUANT,
                    method="브랜드를 언급한 커뮤니티, 블로그 소비자 게시글을 긍정, 중립, 부정으로 분류해 건수 집계",
                    method_short="브랜드별 감성 분류",
                    sources=brand_chart_sources,
                ),
                evidence_group(
                    element=ELEMENT_TABLE,
                    label="인식 키워드 표",
                    data_type=DATA_QUAL,
                    method="브랜드별 긍정, 부정 소비자 게시글 원문 발췌",
                    sources=brand_quote_sources,
                    ai_reference_sources=ai_refs,
                ),
                _bullets_group(),
            ],
        )
    )
    order += 1
    return slides, order


def build_trend_benchmark_section_slides(
    *,
    project: Project,
    sources: list[RawSourceItem],
    facts_by_sec: dict[str, list[FactItem]],
    start_order: int,
    own_sns: list[SnsTopPost] | None = None,
    comp_sns: list[SnsTopPost] | None = None,
    keyword_sns: list[SnsTopPost] | None = None,
    asset_by_id: dict[str, MediaAsset] | None = None,
    all_sns: list[SnsTopPost] | None = None,
    creative: dict[str, Any] | None = None,
) -> tuple[list[SlideDraft], int]:
    """Build Part 5 (Trend & Benchmark Analysis): divider + social trend + cross-brand benchmark overview & cases."""
    slides: list[SlideDraft] = []
    order = start_order
    trend_facts = (
        facts_by_sec.get(SectionCode.TREND_BENCHMARK.value, [])
        or facts_by_sec.get(SectionCode.CONSUMER.value, [])
    )
    # 시즌·밈 리서치는 전용 장표에만 쓴다 (5-2·5-3 사례에 섞지 않음)
    trend_sources = [
        s for s in sources
        if s.section_code == SectionCode.TREND_BENCHMARK.value and s.channel not in (SEASON_MEME_CHANNEL, AWARD_CASE_CHANNEL)
    ]
    target_label = (getattr(project, "target_audience", None) or "").strip() or f"{market_label(project)} 핵심 주요 고객"
    # 키워드 발굴 SNS 게시물 썸네일은 전용 장표에만 쓴다 (사례 이미지로 섞지 않음)
    trend_images = _extract_source_images(
        [s for s in trend_sources if not str(s.channel or "").endswith("_keyword")], limit=3
    )

    slides.append(
        make_section_divider(
            project_id=project.id,
            section_code=SectionCode.TREND_BENCHMARK.value,
            order=order,
            part_title="PART 5 · 5. 트렌드 동향 분석 (타겟·유사 카테고리 성공 사례)",
            subtitle=f"{target_label} 대상 유사 카테고리 타 브랜드의 캠페인·이벤트·SNS·인플루언서 성공 사례 분석",
            slide_topics=[
                "5-1: 해시태그 3갈래 비교 및 타겟 연령대 콘텐츠 포맷 트렌드",
                "5-2: 유사 카테고리 타 브랜드 영역별 마케팅 성공 사례 맵",
                "5-3: 타겟 공략·인플루언서 협업 심층 성공 사례 및 자사 적용 방향",
            ],
            kpi_chips=[
                {"label": "분석 타겟", "value": target_label[:22], "delta": project.industry_category, "basis": "트렌드 기준"},
                {"label": "트렌드 자료", "value": f"{len(trend_sources)}건", "delta": "유사 카테고리 포함", "basis": "리서치·사례"},
            ],
            footnote=f"PART 5 범위: {target_label} 및 {project.industry_category} 유사 카테고리 성공 사례 분석",
        )
    )
    order += 1

    # 5-1. 소셜·소비 트렌드 & 해시태그 3갈래 비교
    hashtag_3way = SnsRankingService.analyze_three_way_hashtags(
        own_posts=own_sns or [],
        comp_posts=comp_sns or [],
        sources=sources,
        brand_name=project.brand_name,
        competitor_names=[c.brand_name for c in project.competitors],
        product_name=project.product_name,
    )
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.TREND_BENCHMARK.value,
            slide_order=order,
            slide_type="CONSUMER_TRENDS_SOCIAL",
            title="5-1. 트렌드 동향 분석 — 해시태그 3갈래 비교 및 콘텐츠 포맷 트렌드",
            headcopy=hashtag_3way["format_gap_diagnosis"],
            table_json=None,
            visual_assets_json=[
                {
                    "asset_type": "HASHTAG_3WAY_COMPARISON",
                    "title": "해시태그 3갈래 비교 (자사 vs 경쟁사 vs 행동 트렌드)",
                    "caption": hashtag_3way["format_gap_diagnosis"],
                    "metadata": {
                        "hashtag_3way": hashtag_3way,
                        "reading_guide": "자사·경쟁 브랜드명 태그와 소비자 행동·포맷(#언박싱·#사용법 등) 태그를 3분류해 자사 반영률 산출",
                    },
                }
            ],
            bullets_json=_with_bridge_bullet(
                facts_to_bullets(trend_facts, fallback_claim="소셜 미디어 내 타겟 관심 키워드 및 콘텐츠 포맷 변화"),
                "CONSUMER_TRENDS_SOCIAL",
            ),
            footnote="출처: 소셜·소비 트렌드 리서치 및 SNS 해시태그 3분류 집계",
        )
    )
    order += 1

    # 5-1. 키워드·해시태그 인기·급성장 콘텐츠 — 공식 계정 밖 일반 콘텐츠 (수집된 경우만)
    keyword_slide = build_keyword_trend_slide(
        project=project, order=order, posts=keyword_sns or [], asset_by_id=asset_by_id or {}
    )
    if keyword_slide is not None:
        slides.append(keyword_slide)
        order += 1

    # 5-1. 크리에이티브 5기준 비교·시즌·밈 우수 사례 (크리에이티브 분석을 수집한 경우만)
    for extra in (
        build_creative_analysis_slide(
            project=project, order=order, posts=all_sns or [], creative=creative, asset_by_id=asset_by_id or {}
        ),
        build_season_meme_slide(project=project, order=order + 1, creative=creative),
    ):
        if extra is not None:
            extra.slide_order = order
            slides.append(extra)
            order += 1

    # 5-2. 유사 타겟·유사 카테고리 타 브랜드 마케팅 성공 사례 맵
    bench_evidence = [
        {
            "channel": channel_label(s.channel),
            "title": clean_slide_text(s.title)[:100],
            "quote": smart_truncate(clean_slide_text(voc_quote_text(s)), 110),
            "full_content": clean_slide_text(voc_full_text(s))[:360],
            "source_url": s.source_url,
            "thumbnail_path": next(
                (a.local_path for a in (getattr(s, "media_assets", None) or []) if a.is_valid and a.local_path),
                None,
            ),
        }
        for s in trend_sources[:6]
    ]
    overview_assets: list[dict[str, Any]] = []
    if trend_images:
        overview_assets.append(
            {
                "asset_type": "TREND_REFERENCE_GALLERY",
                "title": "트렌드·성공 사례 참조 이미지",
                "metadata": {"images": trend_images},
            }
        )
    if bench_evidence:
        overview_assets.append(
            {
                "asset_type": "EVIDENCE_INDEX",
                "title": "트렌드 성공 사례 근거 인덱스",
                "metadata": {"items": bench_evidence},
            }
        )
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.TREND_BENCHMARK.value,
            slide_order=order,
            slide_type="CONSUMER_BENCHMARKS",
            title="5-2. 트렌드 동향 분석 — 유사 타겟·카테고리 타 브랜드 성공 사례 비교",
            headcopy=f"{target_label} 공략에 성공한 유사 카테고리 타 브랜드의 캠페인·이벤트·SNS·인플루언서 사례",
            table_json=None,
            visual_assets_json=overview_assets,
            bullets_json=facts_to_bullets(
                trend_facts,
                fallback_claim=f"{target_label} 대상 유사 카테고리 선도 브랜드의 핵심 성공 메커니즘 요약",
            ),
            footnote="출처: 유사 카테고리·타겟 연령대 마케팅 성공 사례 리서치",
        )
    )
    order += 1

    # 5-3 (1/4 ~ 4/4). 브랜드별 트렌드 동향 심층 성공 사례 (각 영역별 대표 타 브랜드 1장씩 세세하게 + 참고 이미지)
    trend_case_areas = [
        ("디지털 캠페인", "주요 고객 공략 디지털 캠페인 심층 사례"),
        ("온라인 이벤트", "참여·전환형 온라인 이벤트·프로모션 심층 사례"),
        ("소셜 콘텐츠", "입소문·숏폼 소셜 콘텐츠 심층 사례"),
        ("인플루언서 협업", "주요 고객 연령대 인플루언서·팝업 협업 심층 사례"),
    ]
    total_cases = len(trend_case_areas)
    for c_idx, (area_name, area_desc) in enumerate(trend_case_areas, start=1):
        img_slice = trend_images[(c_idx - 1) : (c_idx + 1)] if trend_images else []
        case_assets: list[dict[str, Any]] = [
            {
                "asset_type": "TREND_CASE_DETAIL",
                "title": f"{area_name} 심층 사례",
                "caption": f"{target_label} 대상 {area_name} 대표 성공 사례 분석",
                "metadata": {
                    "brand_name": f"{area_name} 대표 사례",
                    "area": area_name,
                    "campaign_name": area_desc,
                    "target_channel": target_label,
                    "source_url": None,
                    "source_title": None,
                    "reference_images": img_slice,
                },
            }
        ]
        if bench_evidence:
            case_assets.append(
                {
                    "asset_type": "EVIDENCE_INDEX",
                    "title": f"{area_name} 사례 근거 인덱스",
                    "metadata": {"items": bench_evidence[:4]},
                }
            )
        slides.append(
            SlideDraft(
                project_id=project.id,
                section_code=SectionCode.TREND_BENCHMARK.value,
                slide_order=order,
                slide_type="TREND_BENCHMARK_CASE_DETAIL",
                title=f"5-3 ({c_idx}/{total_cases}). 트렌드 동향 심층 사례 — {area_name}",
                headcopy=f"{target_label} 반응을 끌어낸 {area_name} 타 브랜드 실행 구조와 {project.brand_name} 적용 방향",
                table_json={
                    "headers": ["심층 분석 항목", "세부 실행 내용 및 근거"],
                    "rows": [
                        ["캠페인 실행 개요", f"{target_label} 대상 유사 카테고리 {area_name} 대표 실행 사례"],
                        ["핵심 실행 전략", "주요 고객 맥락에 맞춘 메시지, 채널, 크리에이터 조합 실행 구조"],
                        ["확인된 성과 및 반응", "출처로 확인된 조회, 참여, 매출, 화제성 지표 요약"],
                        [f"{project.brand_name} 적용 전략", f"{project.brand_name} {project.product_name} 캠페인 이식 포인트"],
                    ],
                },
                visual_assets_json=case_assets,
                bullets_json=facts_to_bullets(
                    trend_facts[c_idx - 1 : c_idx + 1] or trend_facts,
                    fallback_claim=f"{area_name} 타 브랜드 성공 요인의 {project.brand_name} 적용 전략",
                ),
                footnote="출처: 유사 카테고리 타 브랜드 캠페인·인플루언서 협업 리서치",
            )
        )
        order += 1

    # 5-4. 광고제 수상작 Case Study (수집된 경우만)
    award_slides = build_award_case_slides(
        project=project, order=order, award_cases=(creative or {}).get("award_cases")
    )
    slides.extend(award_slides)
    order += len(award_slides)
    return slides, order


def build_section5_slides(
    *,
    project: Project,
    sources: list[RawSourceItem],
    facts: list[FactItem],
    datalab_series: list[DataLabSeries],
    non_summary_slides: list[SlideDraft],
    split_mode: SummarySplitMode,
    start_order: int,
) -> list[SlideDraft]:
    """Build Part 5 divider + Summary (2 or 4) + AS-IS->TO-BE + Data Gap + Appendix with full URLs."""
    by_sec: dict[str, list[SlideDraft]] = {}
    facts_by_sec: dict[str, list[FactItem]] = {}
    for s in non_summary_slides:
        by_sec.setdefault(s.section_code, []).append(s)
    for f in facts:
        facts_by_sec.setdefault(f.section_code, []).append(f)

    def sec_bullets(sec_code: str, fallback: str) -> list[dict[str, Any]]:
        sec_facts = facts_by_sec.get(sec_code, [])
        if sec_facts:
            return facts_to_bullets(sec_facts, limit=3, fallback_claim=fallback)
        sec_slides = by_sec.get(sec_code, [])
        out: list[dict[str, Any]] = []
        for sl in sec_slides:
            for b in sl.bullets_json or []:
                out.append(b)
                if len(out) >= 3:
                    return out
        return facts_to_bullets([], limit=2, fallback_claim=fallback)

    result: list[SlideDraft] = []
    order = start_order

    # PART 6 Divider
    result.append(
        make_section_divider(
            project_id=project.id,
            section_code=SectionCode.SUMMARY_CONCLUSION.value,
            order=order,
            part_title="PART 6 · 6. 종합 요약 및 전략 제언 (요약·부록)",
            subtitle="1~5장 핵심 사실 종합 요약·AS-IS→TO-BE 전략 과제 및 출처 목록",
            slide_topics=[
                "6-1~6-2(또는 6-4): 자사·시장·경쟁·소비자·트렌드 핵심 현황 요약",
                "AS-IS → TO-BE 전략 방향 및 액션 플랜 도출",
                "데이터 공백 명시 및 검증된 고유 출처 URL 부록",
            ],
            kpi_chips=[
                {"label": "요약 구성", "value": "요약 4장" if split_mode == SummarySplitMode.SPLIT_4 else "요약 2장", "delta": "영역별 압축", "basis": "가독성 우선"},
                {"label": "검증 팩트 풀", "value": f"{len(facts)}건", "delta": "추적 가능", "basis": "1~5장 기반"},
                {"label": "전체 원천 자료", "value": f"{len(sources)}건", "delta": "부록 URL 연결", "basis": "수집 원문 풀"},
            ],
            footnote=f"PART 6 범위: {project.brand_name} 종합 전략 도출 및 출처 무결성 인덱스",
        )
    )
    order += 1

    if split_mode == SummarySplitMode.SPLIT_4:
        summary_specs = [
            ("6-1. 현황 요약 (1/4) — 자사 브랜드·제품 핵심 진단", SectionCode.OWN.value, f"{project.brand_name} {project.product_name} 자사 자산 요약"),
            ("6-2. 현황 요약 (2/4) — 시장·유통·규제 환경 요약", SectionCode.MARKET.value, f"{market_label(project)} 시장 변화 요약"),
            ("6-3. 현황 요약 (3/4) — 경쟁 구도 및 활동 6분류 요약", SectionCode.COMPETITOR.value, "경쟁사 SoS·마케팅 비교 요약"),
            ("6-4. 현황 요약 (4/4) — 소비자 인식 및 트렌드 핵심 요약", SectionCode.CONSUMER.value, "실사용자 KBF·불만 및 트렌드 요약"),
        ]
        for title, sec_code, fallback in summary_specs:
            sec_slides = by_sec.get(sec_code, [])
            non_div = [sl for sl in sec_slides if sl.slide_type != "SECTION_DIVIDER"]
            summary_rows = [
                [smart_truncate(sl.title, 34), smart_truncate(sl.headcopy, 76)]
                for sl in non_div[:4]
            ] or [[sec_code, fallback]]
            result.append(
                sanitize_slide_draft(
                    SlideDraft(
                        project_id=project.id,
                        section_code=SectionCode.SUMMARY_CONCLUSION.value,
                        slide_order=order,
                        slide_type="SUMMARY_PART",
                        title=title,
                        headcopy=non_div[0].headcopy if non_div else fallback,
                        table_json={"headers": ["세부 분석 영역", "핵심 요약 포인트"], "rows": summary_rows},
                        bullets_json=sec_bullets(sec_code, fallback),
                        footnote="출처: 1~5장 검증 슬라이드 및 원문 팩트 기반 요약",
                    )
                )
            )
            order += 1
    else:
        own_hc = next((sl for sl in by_sec.get(SectionCode.OWN.value, []) if sl.slide_type != "SECTION_DIVIDER"), None)
        mkt_hc = next((sl for sl in by_sec.get(SectionCode.MARKET.value, []) if sl.slide_type != "SECTION_DIVIDER"), None)
        comp_hc = next((sl for sl in by_sec.get(SectionCode.COMPETITOR.value, []) if sl.slide_type != "SECTION_DIVIDER"), None)
        cons_hc = next((sl for sl in by_sec.get(SectionCode.CONSUMER.value, []) if sl.slide_type != "SECTION_DIVIDER"), None)
        result.extend(
            [
                sanitize_slide_draft(
                    SlideDraft(
                        project_id=project.id,
                        section_code=SectionCode.SUMMARY_CONCLUSION.value,
                        slide_order=order,
                        slide_type="SUMMARY_PART",
                        title="6-1. 현황 요약 (1/2) — 자사 자산 및 시장 기회 요약",
                        headcopy=f"{project.brand_name} '{project.product_name}'의 브랜드 자산과 시장 수요·규제 변화 핵심 정리",
                        table_json={
                            "headers": ["영역", "핵심 진단 내용"],
                            "rows": [
                                ["1. 자사 진단", smart_truncate(own_hc.headcopy, 78) if own_hc else "자사 현황 점검"],
                                ["2. 시장 환경", smart_truncate(mkt_hc.headcopy, 78) if mkt_hc else "시장 현황 점검"],
                            ],
                        },
                        bullets_json=sec_bullets(SectionCode.MARKET.value, "시장 핵심 진단")[:2]
                        + sec_bullets(SectionCode.OWN.value, "자사 핵심 진단")[:1],
                        footnote="출처: PART 1(자사)·PART 2(시장) 검증 팩트 요약",
                    )
                ),
                sanitize_slide_draft(
                    SlideDraft(
                        project_id=project.id,
                        section_code=SectionCode.SUMMARY_CONCLUSION.value,
                        slide_order=order + 1,
                        slide_type="SUMMARY_PART",
                        title="6-2. 현황 요약 (2/2) — 경쟁 구도·소비자·트렌드 핵심 요약",
                        headcopy="경쟁사 검색 점유율(SoS)·마케팅 공백과 실소비자 구매·이탈 요인 종합",
                        table_json={
                            "headers": ["영역", "핵심 진단 내용"],
                            "rows": [
                                ["3. 경쟁 구도", smart_truncate(comp_hc.headcopy, 78) if comp_hc else "경쟁 현황 점검"],
                                ["4. 소비자 VOC", smart_truncate(cons_hc.headcopy, 78) if cons_hc else "소비자 인식 점검"],
                            ],
                        },
                        bullets_json=sec_bullets(SectionCode.COMPETITOR.value, "경쟁 핵심 진단")[:2]
                        + sec_bullets(SectionCode.CONSUMER.value, "소비자 핵심 진단")[:1],
                        footnote="출처: PART 3(경쟁사)·PART 4(소비자) 검증 팩트 요약",
                    )
                ),
            ]
        )
        order += 2

    linked_ids = [f.id for f in facts[:6]]
    conclusion_num = "6-5" if split_mode == SummarySplitMode.SPLIT_4 else "6-3"
    result.append(
        sanitize_slide_draft(
            SlideDraft(
                project_id=project.id,
                section_code=SectionCode.SUMMARY_CONCLUSION.value,
                slide_order=order,
                slide_type="CONCLUSION_ASIS_TOBE",
                title=f"{conclusion_num}. 전략적 시사점 및 과제 방향 (AS-IS → TO-BE)",
                headcopy=f"{project.brand_name} '{project.product_name}'의 현재 진단(AS-IS)과 제안서 핵심 과제(TO-BE)",
                bullets_json=[
                    {
                        "claim": f"1~5장 검증 팩트 {len(facts)}건을 토대로 도출한 AS-IS → TO-BE 실행 방향",
                        "evidence_quote": facts[0].evidence_quote[:110] if facts else None,
                        "source_name": "팩트북 종합 결론",
                        "source_url": facts[0].source_url if facts else None,
                        "fact_id": facts[0].id if facts else None,
                    }
                ],
                as_is_to_be_json={
                    "as_is_points": [
                        f"{project.brand_name} {project.product_name}의 핵심 검색 모멘텀과 공식 채널 도달 구조 점검 필요",
                        "경쟁사 대비 차별화된 선택 이유(KBF)와 가격/구매 접점 정렬 필요",
                    ],
                    "key_issues": [
                        "Owned 콘텐츠 성과 편차 완화 및 크리에이터·장면형 숏폼 포맷 전환 과제",
                        "실사용자 VOC 불만/이탈 장벽(가격·AS·신뢰) 해소 메시지 보강 필요",
                    ],
                    "to_be_directions": [
                        "타겟·메시지: 검증된 실사용 KBF 중심의 장면형 크리에이티브 전개",
                        "채널 전략: 고성과 숏폼/협업 포맷 확산 및 비교 탐색 키워드 장악",
                        "신뢰 전환: 사후관리·정가 대비 가치 설득으로 구매 허들 완화",
                    ],
                    "linked_fact_ids": linked_ids,
                },
                footnote="출처: 1~5장 검증 팩트 기반 AS-IS → TO-BE 전략 브릿지",
            )
        )
    )
    order += 1

    # APPENDIX SOURCES (placed BEFORE DATA_GAP so DATA_GAP is always the very last slide)
    all_unique_urls: set[str] = set()
    by_sec_sources: dict[str, list[RawSourceItem]] = {}
    for src in sources:
        cits = [str(c) for c in ((src.metadata_json or {}).get("citations", []) if isinstance(src.metadata_json, dict) else []) if c]
        if src.source_url:
            all_unique_urls.add(src.source_url)
        all_unique_urls.update(cits)
        if src.source_url or cits:
            by_sec_sources.setdefault(src.section_code, []).append(src)

    app_rows: list[list[str]] = []
    picked_urls: set[str] = set()
    ordered_pool: list[RawSourceItem] = []
    sec_buckets = list(by_sec_sources.values())
    for idx in range(max((len(b) for b in sec_buckets), default=0)):
        for bucket in sec_buckets:
            if idx < len(bucket):
                ordered_pool.append(bucket[idx])
    # 고유 URL 을 모두 싣는다. 한 장에 다 들어가지 않으면 저장 직전에 이어지는 장으로 나눈다 (slide_pagination).
    used_titles: set[str] = set()
    for src in ordered_pool:
        candidates = [src.source_url]
        meta = src.metadata_json if isinstance(src.metadata_json, dict) else {}
        candidates += [str(c) for c in (meta.get("citations") or []) if c]
        citation_titles = meta.get("citation_titles") if isinstance(meta.get("citation_titles"), dict) else {}
        is_research = src.provider == "PERPLEXITY" or bool(meta.get("citations"))
        for url in candidates:
            url = (url or "").strip()
            if not url.startswith("http") or url in picked_urls:
                continue
            picked_urls.add(url)
            if is_research:
                # 리서치 한 건의 인용 URL 들이 같은 자료명으로 반복되지 않게, 행마다 그 페이지의 제목(없으면 사이트 이름)을 쓴다
                ref_title = clean_slide_text(str(citation_titles.get(url) or "")) or site_name(url)
                ref_channel = channel_label(classify_web_url(url))
            else:
                ref_title = clean_slide_text(src.title) or site_name(url)
                ref_channel = channel_label(refine_channel(src.channel, url))
            if ref_title in used_titles:
                # 같은 사이트 이름이 반복되면 주소의 첫 경로(블로그 아이디·기사 분류 등)를 붙여 구분한다
                first_seg = next((seg for seg in urlparse(url).path.split("/") if seg), "")
                if first_seg and len(first_seg) <= 24:
                    ref_title = f"{ref_title} · {first_seg}"
            used_titles.add(ref_title)
            app_rows.append(
                [
                    localize_system_tokens(src.section_code),
                    ref_channel,
                    smart_truncate(ref_title, 36),
                    url,
                ]
            )
    if not app_rows:
        app_rows.append(["전체", "-", "-", "-"])

    result.append(
        sanitize_slide_draft(
            SlideDraft(
                project_id=project.id,
                section_code=SectionCode.SUMMARY_CONCLUSION.value,
                slide_order=order,
                slide_type="APPENDIX_SOURCES",
                title="부록 1. 주요 출처 및 검증 URL 목록",
                headcopy=f"본문 근거 출처 {len(all_unique_urls)}건을 섹션·채널별 바로가기 링크로 정리",
                table_json={
                    "headers": ["섹션", "채널", "자료명", "출처 URL"],
                    "rows": app_rows,
                },
                bullets_json=[
                    {
                        "claim": "각 행의 출처 URL 을 누르면 원문으로 이동",
                        "evidence_quote": None,
                        "source_name": "출처 검증 인덱스",
                        "source_url": next(iter(picked_urls), None),
                        "fact_id": None,
                    }
                ],
                footnote="출처: 본문 근거 원문 및 리서치 인용 페이지",
            )
        )
    )
    order += 1

    # DATA GAP — ALWAYS the very last slide in the deck (Appendix 2)
    gap_rows: list[list[str]] = []
    if len(project.sns_accounts) < 4:
        gap_rows.append(["일부 경쟁사 공식 SNS TOP 5", "계정 URL 미등록 또는 비공개", "경쟁사 인스타그램/유튜브 URL 추가 등록 후 재수집"])
    if not any(s.metric_type == "SHOPPING_INSIGHT" for s in (datalab_series or [])):
        gap_rows.append(["네이버 쇼핑 클릭 인사이트", "일부 비표준/잡화 세부 카테고리 제한", "적합 네이버 쇼핑 카테고리 ID 매핑 후 재수집"])
    gap_rows.append(["오프라인·유통사 실판매 점유율", "공개 API 및 웹 자료 내 미공개", "클라이언트 내부 POS/매출 자료 및 유료 리포트 대조 필요"])
    gap_rows.append(["비공개 네이버 카페 본문 원문", "회원 로그인 제한으로 일부 제목·스니펫만 수집", "오픈 커뮤니티 및 공식 리뷰 채널 교차 검증 권장"])

    result.append(
        sanitize_slide_draft(
            SlideDraft(
                project_id=project.id,
                section_code=SectionCode.SUMMARY_CONCLUSION.value,
                slide_order=order,
                slide_type="DATA_GAP",
                title="부록 2. 데이터 공백 및 추가 확인 과제",
                headcopy="수집 범위·공개 자료 한계로 미확보된 항목은 임의 추정 없이 공백 사유와 후속 보완 과제 분리",
                table_json={
                    "headers": ["미확인(공백) 항목", "미수집 사유", "보완 방법 및 다음 과제"],
                    "rows": gap_rows[:5],
                },
                bullets_json=[
                    {
                        "claim": "공개 자료로 확인되지 않은 점유율·실매출 등은 임의 추정 없이 추가 조사 과제로 분리",
                        "evidence_quote": None,
                        "source_name": "팩트북 신뢰성 기준",
                        "source_url": None,
                        "fact_id": None,
                    }
                ],
                footnote="출처: 다중 API 수집 로그 및 사전 QC 데이터 공백 점검 결과",
            )
        )
    )
    return result
