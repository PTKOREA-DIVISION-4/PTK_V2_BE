from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import copy
import json
import logging
import re
from typing import Any
from urllib.parse import urlparse
import uuid

from app.integrations.anthropic_client import AnthropicClient
from app.integrations.media_downloader import MediaDownloader
from app.integrations.perplexity_client import PerplexityClient
from app.integrations.web_image_extractor import WebDocumentImageExtractor, _is_safe_public_url
from app.models.collection import DataLabSeries, MediaAsset, RawSourceItem, SnsTopPost
from app.models.factbook import FactItem, SlideDraft
from app.models.project import Project
from app.schemas.common import SectionCode, SummarySplitMode
from app.services.brand_name_guard import (
    apply_brand_name_guard,
    build_brand_whitelist_prompt_block,
    canonical_brand_list,
    extract_rendered_sns_brands,
)
from app.services.consumer_voc_service import rank_voc_keywords
from app.services.datalab_metrics_service import DataLabMetricsService
from app.services.deck_sections import (
    KPI_BASIS_MAX,
    MARKETING_6_AXES,
    drop_mostly_empty_columns,
    score_to_marketing_grade,
)
from app.services.localization import channel_label, refine_channel
from app.services.press_metrics_service import PressMetricsService
from app.services.press_relevance_service import is_rule_off_topic, press_item_date
from app.services.evidence_map import (
    AI_SUMMARY_METHOD,
    ELEMENT_BULLETS,
    ELEMENT_TABLE,
    mark_ai_written,
    refresh_evidence_map,
)
from app.services.project_labels import market_label
from app.services.product_showcase_service import PRODUCT_SHOWCASE_ASSET, ProductShowcaseService
from app.services.sns_ranking_service import SnsRankingService
from app.services.deck_blueprint import (
    attach_verified_source_urls,
    build_deterministic_deck,
    clean_slide_text,
    polish_korean_ppt_style,
    recompute_index_slide,
    sanitize_slide_draft,
    smart_truncate,
)
from app.services.deck_linebreak_polisher import (
    apply_nominal_polish_updates,
    collect_slides_needing_nominal_polish,
)

logger = logging.getLogger(__name__)

def _keyword_ranking_brief(sources: list[RawSourceItem]) -> dict[str, Any]:
    """AI 합성에 넘길 소비자 반응 키워드 순위 (#152). 원문 객체는 빼고 키워드·건수만."""
    ranking = rank_voc_keywords(sources, top_n=5)
    if not (ranking["positive"] or ranking["negative"]):
        return {}
    return {
        "positive": [{"keyword": e["keyword"], "count": e["count"]} for e in ranking["positive"]],
        "negative_or_mixed": [{"keyword": e["keyword"], "count": e["count"]} for e in ranking["negative"]],
        "positive_total": ranking["positive_total"],
        "negative_or_mixed_total": ranking["negative_total"],
    }


# 표를 시스템이 집계·선정 기준으로 채우는 장표 — AI 합성 블록의 table 을 적용하지 않는다 (#152)
VOC_FIXED_TABLE_TYPES: frozenset[str] = frozenset({"CONSUMER_VOC_VOICES", "CONSUMER_VOC_KEYWORDS"})


def _target_label(project: Project) -> str:
    """프롬프트의 '분석 대상' 문구. 제품 카테고리가 입력돼 있으면 함께 넘겨 시장 이름에 쓰게 한다 (규칙 13)."""
    category = " ".join((getattr(project, "product_category", None) or "").split())
    scope = f"제품 카테고리: {category}, 산업군: {project.industry_category}" if category else project.industry_category
    return f"{project.brand_name} / {project.product_name} ({scope})"

PPT_STYLE_PROMPT_RULES = (
    "[작성 규칙 — PTKOREA 실무 보고서 기준]\n"
    "1) 어미 통일 (순수 체언/명사 종결): 모든 headcopy, bullet claim, 표 셀, 요약 문장은 반드시 순수 명사(예: ~ 확대, ~ 전환, ~ 우위, ~ 공백, ~ 필요, ~ 기록, ~ 수준, ~ 확보, ~ 부족)로 끝냄. "
    "서술형('~다.', '~입니다.', '~됩니다.')과 동명사 어미('~함', '~음', '~됨', '~임', '~큼', '~바꿈', '~보임', '~높음', '~낮음', '~없음', '~있음')은 절대 금지 "
    "(나쁜 예: '비중이 더 큼', '포지션을 바꿈', '성장이 두드러짐', '적용이 필요함' -> 좋은 예: '비중 우위', '포지션 전환', '성장 가속', '적용 필요').\n"
    "2) AI 말투/메타 용어 금지: '단일 분석 타겟', '비교 경쟁 세트', '수집·검증 원천', '관찰된 특징', '트랙 분기', '제공된 자료에 따르면', 당연한 배경 설명('분석 대상은 OOO다') 사용 금지.\n"
    "3) 글자 수 하드 리밋 (말줄임표 '…' 원천 차단): headcopy 44자 이내, bullet claim 45자 이내(핵심 제목 22자 + 부연 23자 형태 권장), 표 셀 32자 이내 완결 어구로 작성.\n"
    "4) 핵심 결론(So What) 압축: 표·차트가 있는 장표는 이미 표에 나온 숫자를 하단 bullet에서 단순 반복하지 말고, '그래서 무엇을 의미하는가(So What)' 핵심 시사점 2개만 압축 작성.\n"
    "5) 노이즈 필터링 & 결측 표기: 브랜드·카테고리 핵심과 무관한 대행사 수상·단순 언급 뉴스/게시물은 인용 제외. 확인 불가 수치는 창작 금지, 표 셀은 '-'만 표기.\n"
    "6) 소수점 통일 & 포맷: 모든 '%' 수치는 소수점 1자리(예: 11.9%)로 통일. 마크다운(**), 각주([1]), 큰따옴표 대신 작은따옴표(')만 사용, 음수 '-' 유지.\n"
    "7) 지표 착시·비율 진단: 조회수가 높더라도 좋아요+댓글 참여율(ER)이 0.1% 미만이면 유료 광고·부스팅 노출 비중 높음으로 판별하며 팔로워 대비 조회 배수·협업 편중도를 함께 짚어줌.\n"
    "8) 장표 간 내비게이션 브릿지: 후속 파트가 이어지는 핵심 슬라이드(자사/시장/경쟁 6분류/트렌드)의 마지막 3번째 인사이트 슬롯에는 '상세 경쟁 비교는 PART 3에서 확인' 등 다음 파트 연결 문구 포함.\n"
    "9) 읽는 법(reading_guide) 생성: 비교 기준이 필요한 장표(가격·히트맵·보도 추이·수요 비교)는 'reading_guide'(<=60자) 필드로 차트·표를 읽는 기준(축·단위·비교 대상)을 반환.\n"
    "10) 쉬운 말: 마케팅 실무자가 아닌 사람도 바로 읽도록, 대체할 말이 있는 전문 용어·영어 약어는 쉬운 우리말로 씀 "
    "(예: VOC→소비자 반응, USP→차별점, KBF→구매 결정 요인, ER→반응률(좋아요·댓글÷조회), SoS→검색 점유율, CAGR→연평균 성장률, "
    "PR→홍보, AS-IS/TO-BE→현재/개선 방향, 시사점→의미, 인사이트→발견한 점, 포지셔닝→시장 내 위치, 바이럴→입소문, 시딩→제품 협찬, "
    "타깃→주요 고객, 벤치마크→참고 사례, 모멘텀→상승세, 편중→쏠림). SNS·브랜드명·제품명처럼 바꿀 말이 없는 것만 그대로 둠. 도구·시스템 이름(Apify, Perplexity 등)은 쓰지 않음.\n"
    "11) 장표는 팩트북 내용만: 모든 문장(headcopy·bullet·KPI·reading_guide·표 셀)은 브랜드·제품·시장·경쟁사·소비자에 대한 사실과 의미만 씀. "
    "자료를 모으고 정리한 과정에 대한 말은 절대 쓰지 않음 — 수집·검색 건수, 표본 수·표본 부족, 데이터 미확보·없음, 중복·클러스터링·고유 이슈, "
    "무관 기사·타사 기사 혼재, 선별·추가 수집·추가 점검 필요, 분석 한계 같은 표현 금지 "
    "(나쁜 예: '총 보도 41건 = 고유 이슈 41건', '타사 기사 혼재 — 선별 필요', '인스타 표본 없음'). "
    "근거가 없는 항목은 표 셀 '-' 로 두거나 그 문장을 아예 빼고, 브랜드와 무관한 자료(행사 이름에만 브랜드가 붙은 기사, 다른 회사 기사)는 언급하지 않음. "
    "내부 채널 키(naver_blog, community_web 등)는 쓰지 않고 한글 이름(네이버 블로그, 웹 문서 등)으로 씀.\n"
    "12) 가운뎃점(·) 절대 금지: 제목, 헤드카피, 본문, 표, 각주 어디에도 가운뎃점('·', 'ㆍ')을 절대 쓰지 않음. "
    "단어 나열은 쉼표(', ')나 공백, '및'으로 자연스럽게 작성 (예: '캠페인, 이벤트, SNS' / '긍정 및 부정 반응').\n"
    "13) 시장 이름은 카테고리로: '국내 ○○ 시장', '○○ 시장 점유율', '○○ 카테고리 내'처럼 시장·카테고리를 가리킬 때는 "
    "분석 대상의 '제품 카테고리' 이름을 쓰고(없으면 제품이 속한 일반 카테고리 이름), 자사 제품명을 시장 이름으로 쓰지 않음 "
    "(나쁜 예: '국내 [자사 제품명] 시장', '[자사 제품명] 카테고리 내' -> 좋은 예: '국내 비빔 라면 시장', '비빔 라면 카테고리 내'). "
    "자사 제품 자체를 말할 때만 제품명을 씀.\n"
    "14) 수치는 지표마다 하나로, 기준과 출처를 붙여서: 같은 지표(예: 브랜드 매출, 시장 규모)에 자료마다 다른 수치가 있으면 "
    "공식 통계, 기업 공시 > 주요 언론의 최신 보도 > 기타 순으로 공신력 있는 수치 하나만 KPI, 헤드카피, 표에 씀. "
    "범위(단일 브랜드/여러 제품 합산/카테고리 전체)나 기간(연간/분기/성수기 몇 개월)이 다른 수치는 같은 지표로 섞거나 비교하지 않음. "
    "고르지 않은 다른 수치는 footnote 에 '참고: [범위, 기간] 기준 [수치] ([출처])' 형태로만 남김. "
    "KPI 카드는 label 에 범위가 드러나게 쓰고(예: '[브랜드명] 단일 브랜드 매출'), basis 에 '범위, 기간, 출처'를 48자 이내로 씀 "
    "(예: '단일 브랜드, 2025 연간, ○○일보'). source_name 에는 언론사, 기관 이름을, source_url 에는 그 수치가 실제로 나온 자료의 URL 을 "
    "위에 제공된 url, citations, citation_entries 중에서 그대로 복사해 넣음. 어느 자료의 수치인지 확실하지 않으면 source_url 은 null 로 두고 절대 지어내지 않음."
)

SYNTHESIS_BATCH_SPECS: list[tuple[str, str]] = [
    ("batch_overview_own", "자사 프로필·신제품·가격 장표 AI 합성"),
    ("batch_own_channels", "자사 채널·인스타·유튜브·언론 장표 AI 합성"),
    ("batch_market", "시장 규모·수요·유통·플레이어 장표 AI 합성"),
    ("batch_comp_core", "경쟁 매트릭스·1:1 심층 비교 장표 AI 합성"),
    ("batch_comp_mkt", "경쟁 SNS·언론·6분류 히트맵 장표 AI 합성"),
    ("batch_comp_mkt_brands", "브랜드별 마케팅 6분류 세부 근거 장표 AI 합성"),
    ("batch_consumer_voc", "소비자 타깃·자사 반응 원인·브랜드 인식 장표 AI 합성"),
    ("batch_consumer_bench", "트렌드 동향·유사 카테고리 성공 사례 장표 AI 합성"),
    ("batch_summary_qc", "Executive Summary·종합 요약·AS-IS→TO-BE 합성"),
]


def clone_slide_draft(slide: SlideDraft) -> SlideDraft:
    """Create a detached SlideDraft copy preserving id so incremental DB snapshots keep selection stable."""
    return SlideDraft(
        id=slide.id,
        project_id=slide.project_id,
        section_code=slide.section_code,
        slide_order=slide.slide_order,
        slide_type=slide.slide_type,
        title=slide.title,
        headcopy=slide.headcopy,
        kpi_cards_json=copy.deepcopy(slide.kpi_cards_json or []),
        bullets_json=copy.deepcopy(slide.bullets_json or []),
        table_json=copy.deepcopy(slide.table_json),
        visual_assets_json=copy.deepcopy(slide.visual_assets_json or []),
        as_is_to_be_json=copy.deepcopy(slide.as_is_to_be_json),
        footnote=slide.footnote,
        evidence_map_json=copy.deepcopy(slide.evidence_map_json),
        review_status=slide.review_status,
    )


def _sanitize_bullets(raw_list: Any, fallback: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(raw_list, list) or not raw_list:
        return fallback
    cleaned: list[dict[str, Any]] = []
    seen_claims: set[str] = set()
    for item in raw_list[:4]:
        if isinstance(item, str):
            claim = smart_truncate(polish_korean_ppt_style(item), 110)
            if not claim or claim in seen_claims:
                continue
            seen_claims.add(claim)
            cleaned.append(
                {
                    "claim": claim,
                    "evidence_quote": None,
                    "source_name": "팩트북 종합",
                    "source_url": None,
                    "fact_id": None,
                }
            )
            continue
        if not isinstance(item, dict):
            continue
        claim = smart_truncate(polish_korean_ppt_style(item.get("claim")), 110)
        if not claim or claim in seen_claims:
            continue
        seen_claims.add(claim)
        raw_url = str(item.get("source_url") or "").strip()
        cleaned.append(
            {
                "claim": claim,
                "evidence_quote": smart_truncate(item.get("evidence_quote"), 110) or None,
                "source_name": smart_truncate(item.get("source_name"), 40) or None,
                "source_url": raw_url if raw_url.startswith("http") else None,
                "fact_id": item.get("fact_id"),
            }
        )
    return cleaned or fallback


def _sanitize_table(
    raw_tbl: Any,
    fallback: dict[str, Any] | None,
    *,
    is_appendix: bool = False,
) -> dict[str, Any] | None:
    if not isinstance(raw_tbl, dict):
        return fallback
    headers = [smart_truncate(str(h), 26) for h in (raw_tbl.get("headers") or []) if clean_slide_text(str(h))]
    rows_raw = raw_tbl.get("rows") or []
    if not headers or not isinstance(rows_raw, list) or not rows_raw:
        return fallback
    n_cols = len(headers)
    clean_rows: list[list[str]] = []
    for r in rows_raw[:7]:
        if not isinstance(r, list):
            continue
        padded = []
        for i in range(n_cols):
            val = smart_truncate(polish_korean_ppt_style(str(r[i]), convert_endings=False), 72) if i < len(r) else "-"
            if val in {"확인 못 함", "미확인", "확인 불가", "N/A", "없음"}:
                val = "-"
            padded.append(val or "-")
        clean_rows.append(padded)
    if not clean_rows:
        return fallback
    # Drop redundant trailing '출처' / '출처/근거' column when all non-empty values repeat the same token or '-'
    if not is_appendix and len(headers) >= 3 and headers[-1].strip() in {"출처", "출처/근거", "참고 출처"}:
        col_vals = [row[-1].strip() for row in clean_rows if row[-1].strip() and row[-1].strip() != "-"]
        if len(set(col_vals)) <= 1:
            headers = headers[:-1]
            clean_rows = [row[:-1] for row in clean_rows]
    # Drop columns where >=80% of cells are missing/'-'
    cleaned_tbl = drop_mostly_empty_columns({"headers": headers, "rows": clean_rows}, is_appendix=is_appendix)
    return cleaned_tbl


def _parse_kr_price_token(num_str: str, unit: str) -> float | None:
    try:
        num = float(num_str.replace(",", ""))
    except ValueError:
        return None
    if num <= 0:
        return None
    if "만" in unit:
        return round(num, 3)
    if "원" in unit or num >= 10_000:
        return round(num / 10_000.0, 3)
    return round(num, 3)


def _extract_price_discount_from_table(table: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Fallback parser extracting price_discount_items when prices exist in OWN_PRODUCTS_PRICE table."""
    if not isinstance(table, dict):
        return []
    rows = table.get("rows") or []
    out: list[dict[str, Any]] = []
    price_re = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*(만원|만|원)?")
    disc_re = re.compile(r"-\s*([0-9]{1,2}(?:\.[0-9]+)?)\s*%")
    for row in rows[:6]:
        if not isinstance(row, list) or not row:
            continue
        label = clean_slide_text(str(row[0]))[:24]
        if not label:
            continue
        joined = " ".join(str(c) for c in row[1:])
        matches = price_re.findall(joined)
        # Filter out percentage numbers and tiny spec integers without price context unless >=2 matches with price units
        prices: list[float] = []
        for num_s, unit in matches:
            if not unit:
                continue
            parsed = _parse_kr_price_token(num_s, unit)
            if parsed and parsed > 0:
                prices.append(parsed)
        if not prices:
            continue
        list_p = prices[0]
        sale_p = prices[1] if len(prices) >= 2 and prices[1] <= list_p * 1.05 else prices[0]
        dm = disc_re.search(joined)
        if dm:
            disc_val = round(float(dm.group(1)), 1)
        elif list_p > sale_p > 0:
            disc_val = round((1.0 - sale_p / list_p) * 100.0, 1)
        else:
            disc_val = 0.0
        out.append(
            {
                "label": label,
                "list_price": list_p,
                "sale_price": sale_p,
                "discount_pct": disc_val,
            }
        )
    return out


_META_KPI_LABELS = ("단일 분석 타겟", "비교 경쟁 세트", "수집·검증 원천", "분석 트랙", "시장 확보 자료")


def _sanitize_kpis(raw_kpis: Any, fallback: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(raw_kpis, list):
        return fallback
    if len(raw_kpis) == 0:
        return []
    out: list[dict[str, Any]] = []
    for item in raw_kpis[:4]:
        if not isinstance(item, dict):
            continue
        label = polish_korean_ppt_style(item.get("label"), convert_endings=False)[:26]
        val = clean_slide_text(item.get("value"))[:24]
        if not label or not val or any(meta in label for meta in _META_KPI_LABELS):
            continue
        if val in {"확인 못 함", "미확인", "-"}:
            continue
        raw_url = str(item.get("source_url") or "").strip()
        out.append(
            {
                "label": label,
                "value": val,
                "delta": clean_slide_text(item.get("delta"))[:32] or None,
                "basis": clean_slide_text(item.get("basis"))[:KPI_BASIS_MAX] or None,
                "source_name": clean_slide_text(item.get("source_name"))[:24] or None,
                # 수집 근거와 대조는 attach_verified_source_urls 가 한다 (목록에 없으면 None)
                "source_url": raw_url if raw_url.startswith(("http://", "https://")) else None,
            }
        )
    return out


def _sanitize_bar_items(raw_items: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, Any]] = []
    for it in raw_items[:7]:
        if not isinstance(it, dict):
            continue
        label = clean_slide_text(it.get("label"))[:26]
        try:
            num = float(it.get("value"))
        except (TypeError, ValueError):
            continue
        if label and num > 0:
            out.append({"label": label, "value": round(num, 2), "highlight": bool(it.get("highlight", False))})
    return out


def _sanitize_price_discount_items(raw_items: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, Any]] = []
    for it in raw_items[:6]:
        if not isinstance(it, dict):
            continue
        label = clean_slide_text(it.get("label"))[:24]
        try:
            list_p = float(it.get("list_price", 0))
            sale_p = float(it.get("sale_price", list_p))
        except (TypeError, ValueError):
            continue
        if not label or list_p <= 0 or sale_p <= 0:
            continue
        disc = it.get("discount_pct")
        try:
            disc_val = round(float(disc), 1)
        except (TypeError, ValueError):
            disc_val = round(max(0.0, (1.0 - sale_p / list_p) * 100.0), 1)
        out.append(
            {
                "label": label,
                "list_price": round(list_p, 3),
                "sale_price": round(sale_p, 3),
                "discount_pct": disc_val,
            }
        )
    return out


def _sanitize_heatmap_rows(raw_rows: Any, brands: list[str]) -> list[dict[str, Any]]:
    if not isinstance(raw_rows, list) or not brands:
        return []
    out: list[dict[str, Any]] = []
    for row in raw_rows[:6]:
        if not isinstance(row, dict):
            continue
        axis = clean_slide_text(row.get("axis"))[:22]
        raw_scores = row.get("scores")
        if not axis or not isinstance(raw_scores, list):
            continue
        scores: list[dict[str, Any]] = []
        for idx, b in enumerate(brands):
            sc_obj = raw_scores[idx] if idx < len(raw_scores) else {}
            raw_val = sc_obj.get("score") if isinstance(sc_obj, dict) else sc_obj
            try:
                val = int(round(float(raw_val)))
            except (TypeError, ValueError):
                val = 1
            val = max(1, min(5, val))
            cell: dict[str, Any] = {"brand": b, "score": val}
            note = clean_slide_text(sc_obj.get("note")) if isinstance(sc_obj, dict) else ""
            if note:
                cell["note"] = smart_truncate(polish_korean_ppt_style(note), 40)
            scores.append(cell)
        out.append({"axis": axis, "scores": scores})
    return out


_YEAR_LABEL_RE = re.compile(r"^(19|20)\d{2}(년|E|F|\(E\)|\(F\))?$")
_PRICE_CELL_RE = re.compile(r"\d[\d,.]*\s*(원|만원|만 원|천원|KRW|₩)")


def _keep_leading_columns(table: dict[str, Any] | None, n: int) -> dict[str, Any] | None:
    if not isinstance(table, dict):
        return table
    headers = list(table.get("headers") or [])
    if len(headers) <= n:
        return table
    return {
        **table,
        "headers": headers[:n],
        "rows": [list(r)[:n] for r in (table.get("rows") or []) if isinstance(r, list)],
    }


def _sanitize_year_series(raw_items: Any) -> list[dict[str, Any]]:
    """Accept chart items only when they form a same-unit yearly series (2+ distinct years)."""
    items = _sanitize_bar_items(raw_items)
    if len(items) < 2:
        return []
    labels = [str(it["label"]).replace(" ", "") for it in items]
    if not all(_YEAR_LABEL_RE.match(lb) for lb in labels) or len(set(labels)) != len(labels):
        return []
    return sorted(items, key=lambda it: str(it["label"]))


def _apply_market_overview_layout(slide: SlideDraft, block: dict[str, Any]) -> None:
    """2-1: big-number KPI cards; a bar chart only for a same-unit yearly series; table only as fallback."""
    series = _sanitize_year_series(block.get("chart_items"))
    if series:
        slide.visual_assets_json = [
            {
                "asset_type": "MARKET_SIZE_SERIES",
                "title": clean_slide_text(block.get("chart_title"))[:60] or "연도별 시장 규모",
                "caption": clean_slide_text(block.get("footnote"))[:80] or None,
                "metadata": {"unit": clean_slide_text(block.get("chart_unit"))[:16], "items": series},
            }
        ]
    else:
        slide.visual_assets_json = [
            a for a in (slide.visual_assets_json or [])
            if isinstance(a, dict) and a.get("asset_type") != "HORIZONTAL_BAR_CHART"
        ]
    if slide.kpi_cards_json:
        slide.table_json = None


def _apply_competitor_price_layout(slide: SlideDraft) -> None:
    """3-2: keep the price table only when it carries real prices; otherwise the slide is the 2x2 map alone."""
    rows = list((slide.table_json or {}).get("rows") or [])
    has_price = any(
        isinstance(r, list) and any(_PRICE_CELL_RE.search(str(c)) for c in r[1:])
        for r in rows
    )
    if has_price:
        if "가격" not in (slide.title or ""):
            slide.title = f"{slide.title} 및 가격 격차"
    else:
        slide.table_json = None


def _merge_heatmap_evidence(
    llm_rows: list[dict[str, Any]], base_rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Keep collected-source evidence per cell when the LLM rescoring replaces the heatmap scores."""
    base_cells: dict[tuple[str, str], dict[str, Any]] = {}
    for row in base_rows:
        if not isinstance(row, dict):
            continue
        for sc in row.get("scores") or []:
            if isinstance(sc, dict):
                base_cells[(str(row.get("axis")), str(sc.get("brand")))] = sc
    merged: list[dict[str, Any]] = []
    for row in llm_rows:
        scores = []
        for sc in row["scores"]:
            base = base_cells.get((row["axis"], sc["brand"])) or {}
            cell = {**sc}
            if base.get("evidence"):
                cell["evidence"] = base["evidence"]
            if base.get("evidence_count") is not None:
                cell["evidence_count"] = base["evidence_count"]
            scores.append(cell)
        merged.append({"axis": row["axis"], "scores": scores})
    return merged


def attach_product_showcase_asset(slide: SlideDraft, items: list[dict[str, Any]]) -> None:
    """이미지나 후기가 하나라도 있는 제품만 PRODUCT_SHOWCASE 에셋으로 붙이고 출처를 각주에 남긴다."""
    useful = [{**it, "row": i} for i, it in enumerate(items) if it.get("local_path") or it.get("reviews")]
    assets = [a for a in (slide.visual_assets_json or []) if a.get("asset_type") != PRODUCT_SHOWCASE_ASSET]
    if useful:
        assets.append(
            {
                "asset_type": PRODUCT_SHOWCASE_ASSET,
                "title": "제품 이미지·소비자 후기",
                "metadata": {"items": useful},
            }
        )
        note = "제품 이미지·후기: 웹 검색 출처(Perplexity) 및 소비자 게시글"
        if note not in (slide.footnote or ""):
            slide.footnote = f"{slide.footnote} · {note}" if slide.footnote else f"출처: {note}"
    slide.visual_assets_json = assets


class DeckSynthesizer:
    """Runs 8 focused concurrent Claude synthesis batches to transform evidence into 36~42 grounded Factbook slides."""

    def __init__(self, claude: AnthropicClient, *, showcase: ProductShowcaseService | None = None) -> None:
        self.claude = claude
        # None 이면 제품 이미지·후기 웹 검색을 하지 않는다 (테스트·오프라인)
        self.showcase = showcase

    async def synthesize_deck(
        self,
        *,
        project: Project,
        sources: list[RawSourceItem],
        facts: list[FactItem],
        datalab_series: list[DataLabSeries],
        sns_posts: list[SnsTopPost],
        media_assets: list[MediaAsset],
        split_mode: SummarySplitMode,
        creative: dict[str, Any] | None = None,
        on_blueprint_ready: Callable[[list[SlideDraft]], Awaitable[None]] | None = None,
        on_batch_start: Callable[[str, str], Awaitable[None]] | None = None,
        on_batch_complete: Callable[[str, str, list[SlideDraft], Exception | None], Awaitable[None]] | None = None,
    ) -> list[SlideDraft]:
        deck = build_deterministic_deck(
            project=project,
            sources=sources,
            facts=facts,
            datalab_series=datalab_series,
            sns_posts=sns_posts,
            media_assets=media_assets,
            split_mode=split_mode,
            creative=creative,
        )
        for slide in deck:
            if not slide.id:
                slide.id = str(uuid.uuid4())

        recompute_index_slide(deck)
        attach_verified_source_urls(deck, sources, sns_posts, facts)
        refresh_evidence_map(deck, sources, facts)
        if on_blueprint_ready is not None:
            await on_blueprint_ready([sanitize_slide_draft(clone_slide_draft(s)) for s in deck])

        ctx = self._build_evidence_context(
            project=project,
            sources=sources,
            facts=facts,
            datalab_series=datalab_series,
            # 급성장 게시물은 결정론 전용 장표에만 쓰고, LLM 맥락(TOP 게시물 요약)에는 넣지 않는다
            sns_posts=[p for p in sns_posts if getattr(p, "rank_kind", None) in (None, "TOP")],
        )

        rendered_comp_sns_slides: list[dict[str, Any]] = []
        rendered_own_sns_slides: dict[str, list[dict[str, Any]]] = {}
        # 자사 틱톡·X·페이스북 TOP 5 는 같은 유형(OWN_SNS_TOP5) 장표가 플랫폼별로 여러 장일 수 있어 순서대로 담는다
        rendered_own_global_sns_slides: list[dict[str, Any]] = []
        known_brands = canonical_brand_list(project)
        sns_meta_by_url = {
            str(s.source_url or "").strip(): (s.metadata_json if isinstance(s.metadata_json, dict) else {})
            for s in sources
            if str(s.source_url or "").strip()
        }
        for s in deck:
            if s.slide_type not in {"COMPETITOR_SNS_TOP5", "OWN_INSTAGRAM_TOP5", "OWN_YOUTUBE_TOP5", "OWN_SNS_TOP5", "OWN_CREATOR_COLLABS"}:
                continue
            r_brands = extract_rendered_sns_brands(s, known_brands)
            cards = [
                {
                    "rank": (a.get("metadata") or {}).get("rank_order") or idx,
                    "brand": str((a.get("metadata") or {}).get("brand_label") or ""),
                    "platform": str((a.get("metadata") or {}).get("platform") or ""),
                    "title": a.get("title"),
                    "caption": str((a.get("metadata") or {}).get("original_caption") or a.get("annotation_text") or ""),
                    "metrics": a.get("caption"),
                    "hashtags": (sns_meta_by_url.get(str(a.get("source_url") or "").strip(), {}).get("hashtags") or [])[:6],
                    "transcript": str(
                        sns_meta_by_url.get(str(a.get("source_url") or "").strip(), {}).get("transcript_excerpt") or ""
                    )[:400],
                }
                for idx, a in enumerate(
                    (a for a in (s.visual_assets_json or []) if isinstance(a, dict) and a.get("asset_type") == "SNS_TOP5_CARD"),
                    start=1,
                )
            ]
            if s.slide_type == "COMPETITOR_SNS_TOP5":
                rendered_comp_sns_slides.append(
                    {"slide_id": s.id, "brands": r_brands, "cards": cards}
                )
            elif s.slide_type == "OWN_SNS_TOP5":
                platform = next((c["platform"] for c in cards if c.get("platform")), "")
                rendered_own_global_sns_slides.append({"slide_id": s.id, "platform": platform, "cards": cards})
            else:
                rendered_own_sns_slides[s.slide_type] = cards
        ctx["rendered_comp_sns_slides"] = rendered_comp_sns_slides
        ctx["rendered_own_sns_slides"] = rendered_own_sns_slides
        ctx["rendered_own_global_sns_slides"] = rendered_own_global_sns_slides

        merge_lock = asyncio.Lock()
        stage1_runners = [
            ("batch_overview_own", "자사 프로필·신제품·가격", self._run_batch_overview_own_core(project, ctx)),
            ("batch_own_channels", "자사 채널·인스타·유튜브·언론", self._run_batch_own_channels_press(project, ctx)),
            ("batch_market", "시장 규모·수요·유통·플레이어", self._run_batch_market(project, ctx)),
            ("batch_comp_core", "경쟁 매트릭스·1:1 심층", self._run_batch_comp_matrix_detail(project, ctx)),
            ("batch_comp_mkt", "경쟁 SNS·언론·마케팅 6분류", self._run_batch_comp_sns_press_mkt(project, ctx)),
            ("batch_comp_mkt_brands", "브랜드별 마케팅 6분류 세부 근거", self._run_batch_comp_mkt_brand_details(project, ctx)),
            ("batch_consumer_voc", "소비자 타깃·자사 반응 원인·브랜드 인식", self._run_batch_consumer_voc(project, ctx)),
            ("batch_consumer_bench", "트렌드 동향·유사 카테고리 성공 사례", self._run_batch_consumer_trends_bench(project, ctx)),
        ]

        async def _execute_batch(key: str, label: str, coro: Awaitable[dict[str, Any]]) -> None:
            if on_batch_start is not None:
                await on_batch_start(key, label)
            err: Exception | None = None
            res: dict[str, Any] | None = None
            try:
                res = await coro
            except Exception as exc:
                err = exc
                logger.warning("Claude synthesis batch %s failed (fallback preserved): %s", key, exc)

            async with merge_lock:
                if isinstance(res, dict) and res:
                    self._apply_synthesis(deck, res, split_mode, project)
                    apply_brand_name_guard(deck, project)
                    recompute_index_slide(deck)
                    attach_verified_source_urls(deck, sources, sns_posts, facts)
                    refresh_evidence_map(deck, sources, facts)
                snapshot = [sanitize_slide_draft(clone_slide_draft(s)) for s in deck]

            if on_batch_complete is not None:
                await on_batch_complete(key, label, snapshot, err)

        # Stage 1: Synthesize Part 1~5 evidence & slides concurrently
        await asyncio.gather(*(_execute_batch(k, lbl, coro) for k, lbl, coro in stage1_runners))

        # 히트맵 점수와 브랜드별 6분류 세부 근거 장표의 점수가 어긋나지 않도록 동기화
        self._sync_heatmap_and_brand_details(deck)

        # Stage 1.5: 합성으로 정해진 신제품 행마다 제품 이미지·후기를 붙인다 (실패해도 덱은 그대로)
        try:
            await self._attach_product_showcase(deck, project, sources)
        except Exception as exc:
            logger.warning("product showcase enrichment skipped: %s", exc)

        # Stage 1.5b: PART 5 브랜드별 트렌드 심층 사례 장표마다 해당 사례 원문/캠페인 이미지를 붙인다
        try:
            await self._attach_trend_case_images(deck, project, sources)
        except Exception as exc:
            logger.warning("trend case image enrichment skipped: %s", exc)

        # Stage 2: Build compact cross-slide context digest so Executive Summary & TO-BE link Part 1~5 causes
        stage1_digest = [
            {
                "section": s.section_code,
                "title": s.title,
                "headcopy": s.headcopy,
                "insights": [str(b.get("claim") or "") for b in (s.bullets_json or [])[:2] if b.get("claim")],
            }
            for s in deck
            if s.section_code in {
                SectionCode.OWN.value,
                SectionCode.MARKET.value,
                SectionCode.COMPETITOR.value,
                SectionCode.CONSUMER.value,
                SectionCode.TREND_BENCHMARK.value,
            }
            and s.slide_type != "SECTION_DIVIDER"
        ]
        await _execute_batch(
            "batch_summary_qc",
            "Executive Summary·종합 요약·AS-IS→TO-BE",
            self._run_batch_summary_conclusion(project, ctx, split_mode, stage1_digest=stage1_digest),
        )
        apply_brand_name_guard(deck, project)
        return [sanitize_slide_draft(s) for s in deck]

    async def polish_nominal_endings_with_llm(self, slides: list[SlideDraft]) -> list[SlideDraft]:
        """최종 생성본에서 '-다/-함/-음/-됨/-임/-큼/-바꿈'이 남은 문장만 경량 Claude 호출로 순수 체언 종결형으로 다듬는다."""
        targets = collect_slides_needing_nominal_polish(slides)
        if not targets or not self.claude.api_key:
            return slides
        try:
            prompt = (
                "아래 항목들의 문장 끝 어미만 순수 명사(체언) 종결로 고쳐줘.\n"
                "규칙:\n"
                "1) 숫자, 브랜드명, 제품명, 핵심 사실과 의미는 100% 그대로 유지.\n"
                "2) 어미 '~다', '~함', '~음', '~됨', '~임', '~큼', '~바꿈', '~보임', '~높음', '~낮음', '~있음', '~없음'은 절대 쓰지 말고 "
                "순수 명사('~ 확대', '~ 전환', '~ 우위', '~ 기록', '~ 수준', '~ 필요', '~ 공백', '~ 확보')로 끝낼 것.\n"
                "   예: '구매 장벽을 낮춤' -> '구매 장벽 완화', '자사 비중이 더 큼' -> '자사 비중 우위', '소통 구조를 바꿈' -> '소통 구조 전환'.\n"
                f"3) 대상 목록:\n{json.dumps(targets[:40], ensure_ascii=False)}\n\n"
                "반환 JSON: {\"updates\": [{\"slide_id\": \"...\", \"path\": \"...\", \"revised\": \"...\"}]}"
            )
            res = await self.claude.complete_json(
                system_prompt=(
                    "You are a Korean copy editor specializing in executive PPT pure-noun endings (체언 종결형). "
                    "Never use ~다, ~함, ~음, ~됨, ~임, ~큼, ~바꿈 at clause endings. Preserve all facts and numbers verbatim. Return valid JSON only."
                ),
                user_prompt=prompt,
                max_tokens=3200,
            )
            if isinstance(res, dict) and isinstance(res.get("updates"), list):
                apply_nominal_polish_updates(slides, res["updates"])
        except Exception as exc:
            logger.warning("Nominal ending LLM polish skipped: %s", exc)
        return slides

    @staticmethod
    def _apply_sns_card_summaries(slide: SlideDraft, raw_cards: Any) -> None:
        """SNS TOP 5 카드 자산에 AI가 작성한 영상/게시물 내용 요약(content_summary)과 흥행 요인(why_trending)을 병합한다."""
        if not isinstance(raw_cards, list) or not raw_cards:
            return
        by_rank: dict[int, dict[str, Any]] = {}
        ordered: list[dict[str, Any]] = []
        for entry in raw_cards:
            if not isinstance(entry, dict):
                continue
            ordered.append(entry)
            try:
                rank_val = int(entry.get("rank"))
                if rank_val > 0:
                    by_rank[rank_val] = entry
            except (TypeError, ValueError):
                pass

        new_assets: list[dict[str, Any]] = []
        card_pos = 0
        for asset in slide.visual_assets_json or []:
            if not isinstance(asset, dict) or asset.get("asset_type") != "SNS_TOP5_CARD":
                new_assets.append(asset)
                continue
            card_pos += 1
            meta = dict(asset.get("metadata") or {})
            try:
                rank_order = int(meta.get("rank_order") or card_pos)
            except (TypeError, ValueError):
                rank_order = card_pos
            match = by_rank.get(rank_order) or (ordered[card_pos - 1] if card_pos - 1 < len(ordered) else None)
            if not isinstance(match, dict):
                new_assets.append(asset)
                continue

            summary = smart_truncate(polish_korean_ppt_style(match.get("content_summary")), 92)
            why = smart_truncate(polish_korean_ppt_style(match.get("why_trending")), 72)
            if not summary and not why:
                new_assets.append(asset)
                continue

            if not meta.get("original_caption") and asset.get("annotation_text"):
                meta["original_caption"] = str(asset.get("annotation_text") or "")[:300]
            final_summary = summary or str(meta.get("content_summary") or "")
            final_why = why or str(meta.get("why_trending") or "")
            if final_summary:
                meta["content_summary"] = final_summary
            if final_why:
                meta["why_trending"] = final_why

            combined = (
                f"{final_summary}\n흥행 요인: {final_why}"
                if final_summary and final_why
                else (final_summary or final_why or str(asset.get("annotation_text") or ""))
            )
            new_assets.append({**asset, "annotation_text": combined, "metadata": meta})
        slide.visual_assets_json = new_assets

    @staticmethod
    def _sync_heatmap_and_brand_details(deck: list[SlideDraft]) -> None:
        """Align 6-axis scores between the COMPETITOR_MARKETING_6 heatmap and brand detail slides."""
        hm_slide = next((s for s in deck if s.slide_type == "COMPETITOR_MARKETING_6"), None)
        if hm_slide is None:
            return
        hm_asset = next(
            (a for a in (hm_slide.visual_assets_json or []) if isinstance(a, dict) and a.get("asset_type") == "MARKETING_HEATMAP"),
            None,
        )
        if not hm_asset:
            return
        hm_rows = (hm_asset.get("metadata") or {}).get("rows") or []
        score_map: dict[tuple[str, str], int] = {}
        for row in hm_rows:
            if not isinstance(row, dict):
                continue
            axis = str(row.get("axis") or "")
            for sc in row.get("scores") or []:
                if isinstance(sc, dict) and sc.get("brand"):
                    try:
                        score_map[(str(sc["brand"]), axis)] = max(1, min(5, int(sc.get("score", 1))))
                    except (TypeError, ValueError):
                        pass
        if not score_map:
            return

        for slide in deck:
            if slide.slide_type != "COMPETITOR_MARKETING_BRAND_DETAIL":
                continue
            ev_asset = next(
                (a for a in (slide.visual_assets_json or []) if isinstance(a, dict) and a.get("asset_type") == "MARKETING_BRAND_EVIDENCE"),
                None,
            )
            brand = str(((ev_asset or {}).get("metadata") or {}).get("brand") or "")
            if not brand or not isinstance(slide.table_json, dict):
                continue
            rows = list(slide.table_json.get("rows") or [])
            updated_rows: list[list[str]] = []
            for r in rows:
                if not isinstance(r, list) or len(r) < 3:
                    updated_rows.append(r)
                    continue
                ax_name = str(r[0])
                sc_val = score_map.get((brand, ax_name))
                if sc_val is not None:
                    updated_rows.append([ax_name, f"{sc_val}점 ({score_to_marketing_grade(sc_val)})", r[2]])
                else:
                    updated_rows.append(r)
            slide.table_json = {**slide.table_json, "rows": updated_rows}
            if ev_asset and isinstance(ev_asset.get("metadata"), dict):
                for ax in ev_asset["metadata"].get("axes") or []:
                    if isinstance(ax, dict):
                        sc_val = score_map.get((brand, str(ax.get("axis") or "")))
                        if sc_val is not None:
                            ax["score"] = sc_val
                            ax["grade"] = score_to_marketing_grade(sc_val)

    async def _attach_product_showcase(
        self, deck: list[SlideDraft], project: Project, sources: list[RawSourceItem]
    ) -> None:
        if self.showcase is None or not self.showcase.is_configured():
            return
        slide = next((s for s in deck if s.slide_type == "OWN_NEW_PRODUCTS"), None)
        rows = list(((slide.table_json or {}).get("rows") or [])) if slide else []
        names = [clean_slide_text(str(r[0])).strip() for r in rows if isinstance(r, list) and r]
        names = [n for n in names if n and n not in {"-", "확인 못 함"}][:4]
        if slide is None or not names:
            return
        items = await self.showcase.build_items(
            project_id=project.id,
            brand_name=project.brand_name,
            brand_names=[project.brand_name, *[c.brand_name for c in project.competitors]],
            product_names=names,
            voc_sources=[s for s in sources if s.section_code == SectionCode.CONSUMER.value],
        )
        attach_product_showcase_asset(slide, items)

    async def _attach_trend_case_images(
        self,
        deck: list[SlideDraft],
        project: Project,
        sources: list[RawSourceItem],
    ) -> None:
        """Resolve 1~2 real campaign/article photos for each TREND_BENCHMARK_CASE_DETAIL slide."""
        case_slides = [s for s in deck if s.slide_type == "TREND_BENCHMARK_CASE_DETAIL"]
        if not case_slides:
            return

        trend_sources = [s for s in sources if s.section_code == SectionCode.TREND_BENCHMARK.value]
        citation_pool: list[tuple[str, str]] = []
        archived_assets: list[tuple[str, str, str, str]] = []  # (local_path, caption, page_url, channel)
        seen_cit: set[str] = set()
        for src in trend_sources:
            meta = src.metadata_json if isinstance(src.metadata_json, dict) else {}
            cit_titles = meta.get("citation_titles") if isinstance(meta.get("citation_titles"), dict) else {}
            for u in [src.source_url, *(meta.get("citations") or [])]:
                url = str(u or "").strip()
                if url.startswith(("http://", "https://")) and url not in seen_cit:
                    seen_cit.add(url)
                    citation_pool.append((url, str(cit_titles.get(url) or src.title or "")))
            for ast in getattr(src, "media_assets", None) or []:
                if getattr(ast, "is_valid", False) and getattr(ast, "local_path", None):
                    archived_assets.append(
                        (
                            str(ast.local_path),
                            str(getattr(ast, "caption", None) or src.title or ""),
                            str(getattr(ast, "annotation_text", None) or src.source_url or ""),
                            channel_label(refine_channel(src.channel, getattr(ast, "annotation_text", None) or src.source_url)),
                        )
                    )

        downloader = MediaDownloader()
        extractor = WebDocumentImageExtractor(downloader=downloader, timeout=6.5)
        used_paths: set[str] = set()
        anon_markers = ("미공개", "비공개", "대표 사례", "사례", "익명")

        def _brand_tokens(brand: str, campaign: str) -> list[str]:
            raw = f"{brand} {campaign}"
            toks = [t.strip("()[]'\"·,") for t in re.split(r"[\s·/|]+", raw)]
            return [t.lower() for t in toks if len(t) >= 2 and t not in {"브랜드", "캠페인", "사례", "국내", "패션", "협업", "이벤트", "소셜", "콘텐츠", "디지털", "온라인", "인플루언서"}]

        async def _resolve_for_slide(slide: SlideDraft) -> None:
            detail_asset = next(
                (a for a in (slide.visual_assets_json or []) if isinstance(a, dict) and a.get("asset_type") == "TREND_CASE_DETAIL"),
                None,
            )
            if not detail_asset:
                return
            meta = dict(detail_asset.get("metadata") or {})
            brand_name = str(meta.get("brand_name") or "").strip()
            campaign_name = str(meta.get("campaign_name") or "").strip()
            source_url = str(meta.get("source_url") or "").strip()
            tokens = _brand_tokens(brand_name, campaign_name)

            # 1) Prioritize candidate URLs: explicit source_url -> brand-matching citations
            cand_urls: list[tuple[str, str]] = []
            seen_u: set[str] = set()
            cit_title_map = {u: t for u, t in citation_pool}
            if source_url.startswith(("http://", "https://")):
                cand_urls.append((source_url, cit_title_map.get(source_url) or campaign_name or brand_name))
                seen_u.add(source_url)
            for u, t in citation_pool:
                if u in seen_u:
                    continue
                low_t = f"{t} {u}".lower()
                if any(tok in low_t for tok in tokens):
                    cand_urls.append((u, t or brand_name))
                    seen_u.add(u)

            resolved: list[dict[str, Any]] = []
            # 2) Match already-archived local MediaAssets first
            for lp, cap, purl, ch in archived_assets:
                if lp in used_paths:
                    continue
                if (source_url and purl == source_url) or (tokens and any(tok in f"{cap} {purl}".lower() for tok in tokens)):
                    resolved.append(
                        {
                            "local_path": lp,
                            "caption": clean_slide_text(cap)[:70] or brand_name,
                            "channel": ch,
                            "source_url": purl or source_url or None,
                        }
                    )
                    used_paths.add(lp)
                    if len(resolved) >= 2:
                        break

            # 3) Crawl candidate article URLs on-demand for brand-specific photos
            if len(resolved) < 2 and cand_urls:
                for purl, ptitle in cand_urls[:3]:
                    if len(resolved) >= 2:
                        break
                    imgs = await extractor.extract_and_download(
                        project_id=project.id,
                        page_url=purl,
                        max_images=2 - len(resolved),
                    )
                    for dl in imgs:
                        lp = str(dl.get("local_path") or "")
                        if not lp or lp in used_paths:
                            continue
                        resolved.append(
                            {
                                "local_path": lp,
                                "caption": clean_slide_text(ptitle)[:70] or brand_name,
                                "channel": channel_label(refine_channel("web_document", purl)),
                                "source_url": purl,
                            }
                        )
                        used_paths.add(lp)
                        if len(resolved) >= 2:
                            break

            # 4) If still 0 images and brand is a real named brand, fetch via Perplexity image search
            is_named_brand = bool(brand_name) and not any(m in brand_name for m in anon_markers)
            if not resolved and is_named_brand:
                try:
                    ppx = PerplexityClient()
                    if ppx.api_key:
                        img_res = await ppx.research_topic(
                            topic_title=f"{brand_name} 캠페인 사례 이미지",
                            query_prompt=f"{brand_name} {campaign_name} 한국 마케팅 캠페인 팝업 화보 대표 이미지",
                            recency_filter="year",
                            return_images=True,
                        )
                        raw_imgs = img_res.get("images") or []
                        for item in raw_imgs[:6]:
                            img_url = item if isinstance(item, str) else str((item or {}).get("image_url") or (item or {}).get("url") or "")
                            if not img_url or not _is_safe_public_url(img_url):
                                continue
                            dl = await downloader.download_image(
                                project_id=project.id,
                                image_url=img_url,
                                prefix="trend_case",
                            )
                            if dl and int(dl.get("width") or 0) >= 200 and int(dl.get("height") or 0) >= 120:
                                lp = str(dl["local_path"])
                                if lp not in used_paths:
                                    resolved.append(
                                        {
                                            "local_path": lp,
                                            "caption": clean_slide_text(f"{brand_name} · {campaign_name}")[:70],
                                            "channel": "웹 리서치",
                                            "source_url": source_url or None,
                                        }
                                    )
                                    used_paths.add(lp)
                                    if len(resolved) >= 2:
                                        break
                except Exception as exc:
                    logger.debug("Perplexity image fallback skipped for %s: %s", brand_name, exc)

            # 5) Write resolved images & refresh EVIDENCE_INDEX
            meta["reference_images"] = resolved[:2]
            if cand_urls and not meta.get("source_url"):
                meta["source_url"] = cand_urls[0][0]
                meta["source_title"] = cand_urls[0][1]
            new_assets: list[dict[str, Any]] = []
            has_ev = False
            for a in slide.visual_assets_json or []:
                if isinstance(a, dict) and a.get("asset_type") == "TREND_CASE_DETAIL":
                    new_assets.append({**a, "metadata": meta})
                elif isinstance(a, dict) and a.get("asset_type") == "EVIDENCE_INDEX":
                    has_ev = True
                    ev_items = list((a.get("metadata") or {}).get("items") or [])
                    if meta.get("source_url"):
                        ev_items.insert(
                            0,
                            {
                                "channel": channel_label(refine_channel("web_document", meta["source_url"])),
                                "title": clean_slide_text(str(meta.get("source_title") or f"{brand_name} · {campaign_name}"))[:100],
                                "quote": clean_slide_text(slide.headcopy)[:110],
                                "full_content": clean_slide_text(slide.headcopy),
                                "source_url": meta["source_url"],
                                "thumbnail_path": resolved[0]["local_path"] if resolved else None,
                            },
                        )
                    new_assets.append({**a, "metadata": {"items": ev_items[:5]}})
                else:
                    new_assets.append(a)
            if not has_ev and meta.get("source_url"):
                new_assets.append(
                    {
                        "asset_type": "EVIDENCE_INDEX",
                        "title": f"{brand_name} 사례 근거 인덱스",
                        "metadata": {
                            "items": [
                                {
                                    "channel": channel_label(refine_channel("web_document", meta["source_url"])),
                                    "title": clean_slide_text(str(meta.get("source_title") or f"{brand_name} · {campaign_name}"))[:100],
                                    "quote": clean_slide_text(slide.headcopy)[:110],
                                    "full_content": clean_slide_text(slide.headcopy),
                                    "source_url": meta["source_url"],
                                    "thumbnail_path": resolved[0]["local_path"] if resolved else None,
                                }
                            ]
                        },
                    }
                )
            slide.visual_assets_json = new_assets

        await asyncio.gather(*(_resolve_for_slide(sl) for sl in case_slides), return_exceptions=True)

    @staticmethod
    def _build_evidence_context(
        *,
        project: Project,
        sources: list[RawSourceItem],
        facts: list[FactItem],
        datalab_series: list[DataLabSeries],
        sns_posts: list[SnsTopPost],
    ) -> dict[str, Any]:
        brand_names = [project.brand_name, *[c.brand_name for c in project.competitors]]
        perplexity_reports = []
        for s in sources:
            if s.provider != "PERPLEXITY":
                continue
            s_meta = s.metadata_json if isinstance(s.metadata_json, dict) else {}
            is_trend_sec = s.section_code == SectionCode.TREND_BENCHMARK.value
            cits = (s_meta.get("citations") or [])[: (10 if is_trend_sec else 5)]
            cit_titles = s_meta.get("citation_titles") if isinstance(s_meta.get("citation_titles"), dict) else {}
            entry: dict[str, Any] = {
                "section": s.section_code,
                "title": clean_slide_text(s.title).replace('"', "'")[:100],
                "content": clean_slide_text(s.content).replace('"', "'")[: (3800 if is_trend_sec else 2000)],
                "url": s.source_url,
                "citations": cits,
            }
            # 수치마다 근거 기사를 고를 수 있게 인용 URL 에 제목을 붙여 준다 (KPI source_url 선택용)
            if is_trend_sec or cit_titles:
                entry["citation_entries"] = [
                    {"url": str(u), "title": clean_slide_text(str(cit_titles.get(u) or ""))[:90]}
                    for u in cits
                    if u
                ]
            perplexity_reports.append(entry)
        news_items = [
            {
                "title": clean_slide_text(s.title).replace('"', "'")[:100],
                "content": clean_slide_text(s.content).replace('"', "'")[:220],
                "brand": (s.metadata_json or {}).get("brand_name", ""),
                "domain": (s.metadata_json or {}).get("publisher") or s.author or (urlparse(s.source_url or "").hostname or "").removeprefix("www."),
                "date": press_item_date(s) or "-",
                "topic": (s.metadata_json or {}).get("topic_tag", ""),
                "url": s.source_url,
            }
            for s in sources
            if s.channel == "news_press" and not is_rule_off_topic(s, brand_names)
        ][:16]
        # 통계청 KOSIS 공식 통계 (시장 환경 보조 근거). 수치·기간·단위는 수집 때 받은 값 그대로.
        kosis_stats = [
            {
                "source": "통계청 KOSIS",
                "table": (s.metadata_json or {}).get("table_name", ""),
                "subject": (s.metadata_json or {}).get("subject", ""),
                "classification": (s.metadata_json or {}).get("classification", []),
                "unit": (s.metadata_json or {}).get("unit", ""),
                "series": (s.metadata_json or {}).get("series", [])[-6:],
                "growth_pct_vs_prev_period": (s.metadata_json or {}).get("growth_pct"),
                "url": s.source_url,
            }
            for s in sources
            if s.provider == "KOSIS"
        ][:4]
        sns_profiles = [
            {
                "content": clean_slide_text(s.content),
                "followers": (s.metadata_json or {}).get("followers", 0),
                "platform": (s.metadata_json or {}).get("platform", ""),
                "owner": (s.metadata_json or {}).get("owner_type", ""),
                "brand": (s.metadata_json or {}).get("brand_label", ""),
            }
            for s in sources
            if (s.metadata_json or {}).get("is_account_profile")
        ]
        voc_items = [
            {
                "fact_id": f.id,
                "channel": channel_label(f.source_name),
                "sentiment": f.category_tag,
                "title": clean_slide_text(f.claim_text).replace('"', "'")[:100],
                "quote": clean_slide_text(f.evidence_quote).replace('"', "'")[:150],
                "url": f.source_url,
            }
            for f in facts
            if f.section_code == SectionCode.CONSUMER.value
        ][:24]
        dl_items = [
            {
                "metric": d.metric_type,
                "label": d.group_label,
                "owner": d.owner_type,
                "share_pct": d.share_of_search_pct,
                "growth_pct": d.growth_rate_pct,
                "peak": f"{d.peak_date} ({d.peak_value})",
            }
            for d in datalab_series
        ]
        sns_meta_map: dict[str, dict[str, Any]] = {
            str(s.source_url or "").strip(): (s.metadata_json if isinstance(s.metadata_json, dict) else {})
            for s in sources
            if str(s.source_url or "").strip()
        }
        sns_items = []
        for p in sns_posts[:40]:
            src_meta = sns_meta_map.get(str(p.post_url or "").strip(), {})
            er_pct = round((p.likes + p.comments) / max(1, p.views) * 100.0, 2) if p.views > 0 else None
            sns_items.append(
                {
                    "owner": p.owner_type,
                    "brand": p.brand_label,
                    "platform": p.platform,
                    "rank": p.rank_order,
                    "views": p.views,
                    "likes": p.likes,
                    "comments": p.comments,
                    "er_pct": er_pct,
                    "is_collab": p.is_creator_collab,
                    "caption": clean_slide_text(p.caption)[:150],
                    "hashtags": (src_meta.get("hashtags") or [])[:6],
                    "transcript": str(src_meta.get("transcript_excerpt") or "")[:360],
                    "url": p.post_url,
                }
            )
        own_posts = [p for p in sns_posts if p.owner_type == "OWN"]
        comp_posts = [p for p in sns_posts if p.owner_type == "COMPETITOR"]
        ig_followers = max(
            (int((s.metadata_json or {}).get("followers") or 0) for s in sources if (s.metadata_json or {}).get("is_account_profile") and (s.metadata_json or {}).get("owner_type") == "OWN" and str((s.metadata_json or {}).get("platform") or "").upper() == "INSTAGRAM"),
            default=0,
        ) or None
        yt_followers = max(
            (int((s.metadata_json or {}).get("followers") or 0) for s in sources if (s.metadata_json or {}).get("is_account_profile") and (s.metadata_json or {}).get("owner_type") == "OWN" and str((s.metadata_json or {}).get("platform") or "").upper() == "YOUTUBE"),
            default=0,
        ) or None

        sns_anomalies = {
            "instagram": SnsRankingService.analyze_sns_anomalies(
                [p for p in own_posts if p.platform.upper() == "INSTAGRAM"],
                follower_count=ig_followers,
            ),
            "youtube": SnsRankingService.analyze_sns_anomalies(
                [p for p in own_posts if p.platform.upper() == "YOUTUBE"],
                follower_count=yt_followers,
            ),
        }
        press_summary = PressMetricsService.summarize_press(
            sources=sources,
            brand_names=brand_names[:4],
        )
        macro_own_decoupling = DataLabMetricsService.detect_macro_own_decoupling(datalab_series)
        hashtag_3way = SnsRankingService.analyze_three_way_hashtags(
            own_posts=own_posts,
            comp_posts=comp_posts,
            sources=sources,
            brand_name=project.brand_name,
            competitor_names=[c.brand_name for c in project.competitors],
            product_name=project.product_name,
        )

        return {
            "target": _target_label(project),
            "period": f"{project.period_start}~{project.period_end}",
            "competitors": [f"{c.brand_name} {c.product_name}".strip() for c in project.competitors],
            "perplexity_reports": perplexity_reports,
            "news_items": news_items,
            "kosis_stats": kosis_stats,
            "datalab": dl_items,
            "sns_profiles": sns_profiles,
            "sns_posts": sns_items,
            "consumer_voc": voc_items,
            "consumer_keyword_ranking": _keyword_ranking_brief(sources),
            "sns_anomalies": sns_anomalies,
            # 보도 주제·시기·브랜드별 분포 (장표에 쓸 내용). 수집 품질 지표는 넘기지 않는다.
            "press_overview": {
                "topics": press_summary["topic_items"],
                "monthly": press_summary["monthly_items"],
                "by_brand": press_summary["brand_items"],
            },
            "macro_own_decoupling": {
                "is_decoupled": macro_own_decoupling["is_decoupled"],
                "macro_label": macro_own_decoupling["macro_label"],
                "macro_growth_pct": macro_own_decoupling["macro_growth_pct"],
                "own_growth_pct": macro_own_decoupling["own_growth_pct"],
                "gap_pct": macro_own_decoupling["gap_pct"],
                "headline_hint": macro_own_decoupling["headline_hint"],
            },
            "hashtag_3way": hashtag_3way,
        }

    async def _run_batch_overview_own_core(
        self, project: Project, ctx: dict[str, Any]
    ) -> dict[str, Any]:
        own_reports = [r for r in ctx["perplexity_reports"] if r["section"] in {"1_OWN", "3_COMPETITOR"}]
        prompt = (
            f"분석 대상: {ctx['target']} | 기간: {ctx['period']} | 주요 경쟁사: {', '.join(ctx['competitors']) or '없음'}\n\n"
            f"[Perplexity 자사·경쟁 리서치]\n{json.dumps(own_reports, ensure_ascii=False)}\n\n"
            f"[관련 언론 보도 — 수치 교차 확인용]\n{json.dumps(ctx.get('news_items', [])[:8], ensure_ascii=False)}\n\n"
            f"[데이터랩]\n{json.dumps(ctx['datalab'], ensure_ascii=False)}\n\n"
            f"[거시 수요 vs 자사 디커플링 신호]\n{json.dumps(ctx.get('macro_own_decoupling', {}), ensure_ascii=False)}\n\n"
            f"{PPT_STYLE_PROMPT_RULES}\n\n"
            "아래 3개 자사 핵심 슬라이드 블록 JSON을 작성해줘.\n"
            "각 블록은 서로 다른 관점의 bullets 3개({claim, evidence_quote, source_name, source_url}) 포함.\n"
            "반환 JSON 키:\n"
            "- own_profile: {headcopy, kpi_cards(실제 정량 수치가 있을 때만 최대 3개; 수집 건수·팩트 개수 같은 내부 집계는 금지. 각 카드 {label:지표명(범위 포함), value:수치+단위, delta:증감, basis:'범위, 기간, 출처', source_name, source_url} — 규칙 14), bullets(3개 — 실적·브랜드 포지셔닝·주력 제품 관점), footnote}\n"
            "- own_new_products: {headcopy, table:{headers:['라인업·신제품 (규격/용도)','핵심 스펙·차별점(USP)','타깃 고객·포지션','출시 시기·가격대'], "
            "rows(핵심 스펙이 확인된 제품만 2~4행; 스펙 칸은 출처로 확인된 서로 다른 스펙 2~3개를 ' / '로 구분해 각 18자 이내 명사형으로 작성(예: '자체 소재 락스킨 / 2.9kg 경량 / 평생 보증'); "
            "출시 시기·가격대는 확인된 경우만, 아니면 '-'; 스펙이 '-' 또는 미확인인 제품은 행에서 아예 제외)}, bullets(3개), footnote}\n"
            "- own_products_price: {headcopy, table:{headers:['라인업 (규격·용도)','포지션·핵심 특징','정가 → 실판매가','할인율·성격'], rows(3~5행, 할인율 높은 순 또는 주력 순 정렬; '공식몰 행사 제품' 같은 무의미한 문구 금지. 묶음·세트 상품명에는 반드시 해당 묶음 총가격을, 1개/1봉 가격만 확인되면 상품명에 1입 기준을 명시)}, "
            "price_discount_items:[{label, list_price(만원 숫자), sale_price(만원 숫자), discount_pct(% 숫자)}](표에 가격이 있으면 반드시 3~5개 모두 추출해 채울 것), reading_guide(가격 비교 기준 1줄 <=60자), bullets(3개), footnote}"
        )
        return await self.claude.complete_json(
            system_prompt=(
                "You are a senior strategy director at PTKOREA building an executive Korean Factbook. "
                "Write crisp Korean PPT pure-noun endings (~ 확대, ~ 전환, ~ 우위, ~ 필요, ~ 기록). Never end clauses with ~다, ~함, ~음, ~됨, ~임, ~큼, ~바꿈 or invent statistics. Return valid RFC8259 JSON only."
            ),
            user_prompt=prompt,
            max_tokens=5000,
        )

    async def _run_batch_own_channels_press(
        self, project: Project, ctx: dict[str, Any]
    ) -> dict[str, Any]:
        own_reports = [r for r in ctx["perplexity_reports"] if r["section"] == "1_OWN"]
        own_posts = [p for p in ctx["sns_posts"] if p["owner"] == "OWN"]
        rendered_own = ctx.get("rendered_own_sns_slides") or {}
        rendered_global = ctx.get("rendered_own_global_sns_slides") or []
        global_prompt = (
            (
                f"\n\n[실제 렌더링되는 자사 틱톡·X·페이스북 TOP 5 슬라이드 목록 (순서 고정)]\n{json.dumps(rendered_global, ensure_ascii=False)}\n"
                "own_global_sns_slides는 위 목록과 동일한 길이·순서의 배열로 작성. 해외 게시물 캡션이 외국어여도 content_summary·why_trending·bullets는 한국어로 작성.\n"
                "- own_global_sns_slides: [{platform, headcopy, cards:[{rank, content_summary, why_trending}], bullets(3개 — 해당 플랫폼 흥행 원인·포맷 패턴·적용 전략), footnote}]"
            )
            if rendered_global
            else ""
        )
        prompt = (
            f"분석 대상: {ctx['target']} | 기간: {ctx['period']}\n\n"
            f"[자사 리서치]\n{json.dumps(own_reports, ensure_ascii=False)}\n\n"
            f"[SNS 계정/자사 게시물]\n{json.dumps({'profiles': ctx['sns_profiles'], 'posts': own_posts}, ensure_ascii=False)}\n\n"
            f"[실제 렌더링되는 자사 SNS TOP 5 / 크리에이터 협업 카드 목록 (영상 자막, 해시태그, 지표 포함)]\n{json.dumps(rendered_own, ensure_ascii=False)}\n\n"
            f"[SNS 참여율, 착시 진단(ER/팔로워 배수/협업 비중)]\n{json.dumps(ctx.get('sns_anomalies', {}), ensure_ascii=False)}\n\n"
            f"[언론 보도 주제, 시기 분포 & 기사]\n{json.dumps({'overview': ctx.get('press_overview', {}), 'articles': ctx['news_items'][:10]}, ensure_ascii=False)}\n\n"
            f"{PPT_STYLE_PROMPT_RULES}\n\n"
            "아래 5개 자사 채널, 홍보 블록 JSON을 작성해줘. 각 블록 bullets 3개({claim, evidence_quote, source_name, source_url}) 필수.\n"
            "특히 SNS TOP 5(own_instagram_top5, own_youtube_top5, own_creator_collabs)는 단순 수치 나열이 아니라 반응률(ER%)·유료광고 착시 여부를 함께 해석해 "
            "headcopy에 '왜 반응이 터졌는가 / 유료·협업 의존 실체' 핵심 결론 1줄(<=48자), bullets 3개에 [1) 흥행/착시 원인, 2) 고반응 포맷·소재 패턴, 3) 자사 채널 적용 전략] 작성.\n"
            "★ 영상/게시물 개별 요약 필수: rendered_own에 들어 있는 각 카드(rank 1~5)마다 자막(transcript)·캡션·해시태그·조회수/좋아요/댓글 지표를 바탕으로 "
            "cards 배열 [{rank, content_summary(영상·게시물 실제 내용 핵심 요약 25~55자 순수 명사 종결), why_trending(왜 이 영상이 조회수·반응이 터졌는지 구체적 흥행 요인 20~45자 순수 명사 종결)}] 를 반드시 함께 반환할 것.\n"
            "own_press_analysis는 자사 브랜드가 언론에서 어떤 주제(신제품, 협업, 매장, 실적 등)로, 어느 시기에, 어떤 논조와 메시지로 다뤄졌는지 정리. 기사 건수 비교나 수집 이야기는 쓰지 않음.\n"
            "반환 JSON 키:\n"
            "- own_channels: {headcopy, bullets(3개 — 공식 채널 팔로워·효율 진단), footnote}\n"
            "- own_instagram_top5: {headcopy, cards:[{rank, content_summary, why_trending}], bullets(3개 — 흥행·반응률 진단·패턴·적용 전략), footnote}\n"
            "- own_youtube_top5: {headcopy, cards:[{rank, content_summary, why_trending}], bullets(3개 — 고조회·반응률 진단·포맷 패턴·적용 전략), footnote}\n"
            "- own_creator_collabs: {headcopy, cards:[{rank, content_summary, why_trending}], bullets(3개 — 고성과 협업 포맷·반응 원인·자사 적용 전략), footnote}\n"
            "- own_press_analysis: {headcopy(보도 핵심 주제·메시지 1줄), reading_guide(월별 보도 추이 차트 읽는 법 1줄), bullets(3개 — 주요 보도 주제·핵심 메시지·논조와 브랜드 의미), footnote}"
            f"{global_prompt}"
        )
        return await self.claude.complete_json(
            system_prompt=(
                "You are a senior digital & PR director at PTKOREA. "
                "For SNS TOP 5 slides, write per-post content_summary and why_trending plus actionable creative patterns using concise Korean pure-noun endings (~ 확대, ~ 기록, ~ 구조, ~ 요인). "
                "Never end clauses with ~다, ~함, ~음, ~됨, ~임, ~큼, ~바꿈. Never put unescaped double quotes or newlines inside JSON string values; use single quotes only. Return valid RFC8259 JSON only."
            ),
            user_prompt=prompt,
            max_tokens=7200,
        )

    async def _run_batch_market(
        self, project: Project, ctx: dict[str, Any]
    ) -> dict[str, Any]:
        mkt_reports = [r for r in ctx["perplexity_reports"] if r["section"] == "2_MARKET"]
        prompt = (
            f"분석 대상: {ctx['target']} | 기간: {ctx['period']} | 주요 경쟁사: {', '.join(ctx['competitors']) or '없음'}\n\n"
            f"[Perplexity 시장·유통·플레이어 리서치]\n{json.dumps(mkt_reports, ensure_ascii=False)}\n\n"
            f"[관련 언론 보도 — 수치 교차 확인용]\n{json.dumps(ctx.get('news_items', [])[:8], ensure_ascii=False)}\n\n"
            f"[통계청 KOSIS 공식 통계 — 보조 근거]\n{json.dumps(ctx.get('kosis_stats', []), ensure_ascii=False)}\n\n"
            f"[데이터랩 요약]\n{json.dumps(ctx['datalab'], ensure_ascii=False)}\n\n"
            f"[거시 수요 vs 자사 디커플링 분석]\n{json.dumps(ctx.get('macro_own_decoupling', {}), ensure_ascii=False)}\n\n"
            f"{PPT_STYLE_PROMPT_RULES}\n\n"
            "아래 4개 시장 분석 슬라이드 블록 JSON을 작성해줘.\n"
            "거시 수요와 자사 추이가 역행(is_decoupled=true)하면 market_demand_trend의 headcopy에 그 괴리 원인을 명시.\n"
            "KOSIS 통계는 리서치·기사 근거를 보조하는 공식 수치로만 쓴다. 쓸 때는 series 값을 그대로 옮기고(새 숫자 계산·추정 금지), "
            "basis·footnote 에 '통계청 KOSIS, 표 이름, 기간'을 적는다. KOSIS 분류는 제품보다 넓다(예: 캐리어 → 온라인쇼핑 '가방' 거래액)는 점을 "
            "라벨에 드러내 제품 시장 규모로 단정하지 않는다. 근거가 없는 수치는 '-'.\n"
            "반환 JSON 키:\n"
            "- market_overview: {headcopy, kpi_cards(실제 시장 규모·성장률 수치가 있을 때만 최대 3개, 없으면 []. 각 카드 {label:지표명(범위 포함), value:수치+단위, delta:성장률, basis:'범위, 기간, 출처', source_name, source_url} — 규칙 14), "
            "table:{headers:['구분/기관','시장 수치','성장률·기준'], rows}, "
            "chart_items:[{label:'YYYY', value(숫자만), highlight(bool)}](같은 기관·같은 지표·같은 단위의 연도별 시계열이 2개 이상일 때만. 글로벌/국내·금액/성장률처럼 성격이 다른 수치를 섞을 거면 반드시 []), chart_unit, chart_title, bullets(3개), footnote}\n"
            "- market_demand_trend: {headcopy, reading_guide(상대지수·디커플링 판별 기준 1줄), bullets(3개 — 계절성·피크 원인·디커플링 해석), footnote}\n"
            "- market_signals: {headcopy, table:{headers:['신호/규제 항목','변화 내용 및 근거 수치','전략적 시사점'], rows}, bullets(3개), footnote}\n"
            "- market_players: {headcopy, table:{headers:['유형','브랜드','포지션 근거','주 채널'], rows(주 채널은 출처로 확인된 경우만, 아니면 '-')}, bullets(3개 — 마지막 슬롯은 PART 3 브릿지), footnote}"
        )
        return await self.claude.complete_json(
            system_prompt=(
                "You are a senior market research director at PTKOREA. "
                "Synthesize macro market sizing, seasonal demand, retail signals, and player landscape using crisp Korean pure-noun endings (~ 확대, ~ 우위, ~ 필요). Never end clauses with ~다, ~함, ~음, ~됨, ~임, ~큼, ~바꿈. Return valid JSON only."
            ),
            user_prompt=prompt,
            max_tokens=5000,
        )

    async def _run_batch_comp_matrix_detail(
        self, project: Project, ctx: dict[str, Any]
    ) -> dict[str, Any]:
        comp_reports = [r for r in ctx["perplexity_reports"] if r["section"] in {"3_COMPETITOR", "1_OWN"}]
        n_comp = min(4, len(project.competitors))
        comp_list_desc = ", ".join(f"{c.brand_name} {c.product_name}" for c in project.competitors[:4]) or "없음"
        prompt = (
            f"분석 대상: {ctx['target']} | 주요 경쟁사({n_comp}개): {comp_list_desc}\n\n"
            f"[경쟁·자사 리서치]\n{json.dumps(comp_reports, ensure_ascii=False)}\n\n"
            f"[데이터랩]\n{json.dumps(ctx['datalab'], ensure_ascii=False)}\n\n"
            f"{PPT_STYLE_PROMPT_RULES}\n\n"
            "아래 3개 키(경쟁 매트릭스·가격 추이·경쟁사 1:1 상세 배열) JSON을 작성해줘.\n"
            "반환 JSON 키:\n"
            "- competitor_matrix: {headcopy, bullets(3개 — 검색 점유율·쇼핑 관심 격차 해석), footnote}\n"
            "- competitor_price_trend: {headcopy, table:{headers:['브랜드/모델','규격·기준 가격','포지션 특징'], rows(출처로 확인된 실제 가격(원/만원)이 있는 제품만; 하나도 없으면 table 키 생략)}, bullets(3개 — 2x2 사분면 해석 중심), footnote}\n"
            f"- competitor_details: 길이 {n_comp} 배열(경쟁사 순서 일치). 각 원소={{headcopy, table:{{headers:['비교 항목','경쟁사 현황','자사 대비 시사점'], rows(3~4행)}}, bullets(3개), footnote}}"
        )
        return await self.claude.complete_json(
            system_prompt=(
                "You are a senior competitive intelligence director at PTKOREA. "
                "Produce sharp 1:1 competitor deep dives with Korean pure-noun endings (~ 확대, ~ 우위, ~ 필요). Never end clauses with ~다, ~함, ~음, ~됨, ~임, ~큼, ~바꿈. Return valid JSON only."
            ),
            user_prompt=prompt,
            max_tokens=5800,
        )

    async def _run_batch_comp_sns_press_mkt(
        self, project: Project, ctx: dict[str, Any]
    ) -> dict[str, Any]:
        comp_reports = [r for r in ctx["perplexity_reports"] if r["section"] in {"3_COMPETITOR", "1_OWN"}]
        brands = [project.brand_name, *[c.brand_name for c in project.competitors[:4]]]
        rendered_sns = ctx.get("rendered_comp_sns_slides") or []
        whitelist_block = build_brand_whitelist_prompt_block(project)
        prompt = (
            f"분석 대상: {ctx['target']} | 브랜드 비교축: {', '.join(brands)}\n\n"
            f"{whitelist_block}\n\n"
            f"[경쟁·자사 리서치]\n{json.dumps(comp_reports, ensure_ascii=False)}\n\n"
            f"[실제 렌더링되는 경쟁사 SNS 슬라이드 목록 — 각 슬라이드 headcopy는 반드시 해당 슬라이드의 brands와 cards만 언급]\n"
            f"{json.dumps(rendered_sns, ensure_ascii=False)}\n\n"
            f"[언론 보도]\n{json.dumps(ctx['news_items'], ensure_ascii=False)}\n\n"
            f"{PPT_STYLE_PROMPT_RULES}\n\n"
            "아래 경쟁사 SNS·언론보도·마케팅 6분류 블록 JSON을 작성해줘. 각 블록 bullets 3개(55자 이내 완결 1문장) 필수.\n"
            "competitor_sns_slides는 위 [실제 렌더링되는 경쟁사 SNS 슬라이드 목록]과 동일한 길이·순서의 배열로 작성하며, "
            "각 슬라이드의 headcopy·bullets에는 반드시 그 슬라이드의 cards에 포함된 브랜드만 명시(다른 경쟁사 이름 절대 혼입 금지).\n"
            "★ 영상/게시물 개별 요약 필수: 각 슬라이드 cards 목록의 게시물마다 자막(transcript)·캡션·해시태그·조회/반응 지표를 근거로 "
            "cards:[{rank, content_summary(25~55자 순수 명사 종결), why_trending(흥행/고반응 요인 20~45자 순수 명사 종결)}] 를 반드시 채울 것.\n"
            "반환 JSON 키:\n"
            "- competitor_sns_slides: [{brand, headcopy, cards:[{rank, content_summary, why_trending}], bullets(3개 — 해당 브랜드 SNS 흥행 원인·포맷 패턴·자사 차별화), footnote}]\n"
            "- competitor_press: {headcopy, bullets(3개 — 자사 vs 경쟁사 언론 보도량 및 홍보 메시지 차이), footnote}\n"
            "- competitor_marketing_6: {headcopy, "
            f"heatmap_scores:[{{axis, scores:[{{brand, score(1~5 정수), note(점수 근거가 된 실제 활동 <=34자, 근거 없으면 '')}}]}}] "
            f"(정확히 6축: 디지털 캠페인, 온라인 이벤트, 소셜 콘텐츠, 인플루언서 협업, 입소문 및 커뮤니티, 미디어 및 홍보 x 브랜드 {brands}), bullets(3개), footnote}}\n"
            "- competitor_marketing_detail: {headcopy, table:{headers:['마케팅 축','경쟁사 대표 실행 사례','자사 전략 의미'], rows(수집 원문으로 확인된 사례만 2~3행)}, bullets(3개), footnote}"
        )
        return await self.claude.complete_json(
            system_prompt=(
                "You are a marketing strategist at PTKOREA auditing competitor SNS, PR coverage, and 6-axis marketing intensity. "
                "Write concise Korean pure-noun endings (~ 확대, ~ 구조, ~ 요인) and never end clauses with ~다, ~함, ~음, ~됨, ~임, ~큼, ~바꿈. "
                "Never misspell brand names or reference brands absent from the rendered SNS cards. "
                "Score heatmap cells 1-5 strictly based on collected evidence. Return valid JSON only."
            ),
            user_prompt=prompt,
            max_tokens=7200,
        )

    async def _run_batch_comp_mkt_brand_details(
        self, project: Project, ctx: dict[str, Any]
    ) -> dict[str, Any]:
        comp_reports = [r for r in ctx["perplexity_reports"] if r["section"] in {"3_COMPETITOR", "1_OWN"}]
        brands = [project.brand_name, *[c.brand_name for c in project.competitors[:4]]]
        whitelist_block = build_brand_whitelist_prompt_block(project)
        axis_names = [a[0] for a in MARKETING_6_AXES]
        prompt = (
            f"분석 대상: {ctx['target']} | 세부 근거 작성 대상 브랜드({len(brands)}개, 순서 고정): {', '.join(brands)}\n\n"
            f"{whitelist_block}\n\n"
            f"[자사·경쟁사 마케팅 6분류 리서치]\n{json.dumps(comp_reports, ensure_ascii=False)}\n\n"
            f"[SNS 게시물 요약]\n{json.dumps(ctx['sns_posts'], ensure_ascii=False)}\n\n"
            f"[언론 보도 요약]\n{json.dumps(ctx['news_items'][:12], ensure_ascii=False)}\n\n"
            f"{PPT_STYLE_PROMPT_RULES}\n\n"
            f"각 브랜드({brands})마다 마케팅 6분류({axis_names}) 평가가 '왜 최상/우수/보통/약함/미미인지' "
            "실제 캠페인·이벤트·SNS·인플루언서·입소문·언론 홍보 사례와 근거 데이터를 정리하는 세부 장표 JSON을 작성해줘.\n"
            "확인된 사례·데이터가 있는 항목은 구체적 사례명과 실행 내용을 55자 이내로 압축해 적고, 근거가 없는 항목은 score=1, evidence_detail='-' 로 표기(창작 금지).\n"
            "반환 JSON 키:\n"
            f"- brand_marketing_details: 길이 {len(brands)} 배열(브랜드 순서 {brands} 일치). 각 원소={{"
            "brand, headcopy(해당 브랜드의 6분류 핵심 강점·공백 1줄 <=44자), "
            f"axes: 길이 6 배열({axis_names} 순서 일치, 각 원소={{axis, score(1~5 정수), evidence_detail(구체적 캠페인·사례·근거 <=58자 또는 '-')}}), "
            "bullets(3개 — 해당 브랜드 마케팅 전략의 핵심 강점·빈틈·자사 시사점), footnote}"
        )
        return await self.claude.complete_json(
            system_prompt=(
                "You are a senior digital marketing auditor at PTKOREA writing brand-by-brand qualitative evidence slides behind the 6-axis marketing heatmap. "
                "Use Korean pure-noun endings (~ 확대, ~ 실행, ~ 요인) and never end clauses with ~다, ~함, ~음, ~됨, ~임, ~큼, ~바꿈. "
                "Explain concretely why each brand scored high or low using real cases from the provided evidence only. Never invent campaigns or misspell brand names. Return valid RFC8259 JSON only."
            ),
            user_prompt=prompt,
            max_tokens=6400,
        )

    async def _run_batch_consumer_voc(
        self, project: Project, ctx: dict[str, Any]
    ) -> dict[str, Any]:
        cons_reports = [r for r in ctx["perplexity_reports"] if r["section"] in {"4_CONSUMER", "1_OWN"}]
        whitelist_block = build_brand_whitelist_prompt_block(project)
        prompt = (
            f"분석 대상: {ctx['target']} | 주요 경쟁사: {', '.join(ctx['competitors']) or '없음'}\n\n"
            f"{whitelist_block}\n\n"
            f"[Perplexity 소비자 리서치]\n{json.dumps(cons_reports, ensure_ascii=False)}\n\n"
            f"[실소비자 커뮤니티/블로그 VOC]\n{json.dumps(ctx['consumer_voc'], ensure_ascii=False)}\n\n"
            f"[소비자 반응 키워드 순위 — 전체 게시글 판정 집계, 건수 그대로 사용]\n{json.dumps(ctx.get('consumer_keyword_ranking') or {}, ensure_ascii=False)}\n\n"
            f"{PPT_STYLE_PROMPT_RULES}\n\n"
            "아래 5개 소비자 분석 블록 JSON을 작성해줘. 각 블록 bullets 3개({claim, evidence_quote, source_name, source_url}) 필수.\n"
            "consumer_voc·consumer_voc_voices 의 headcopy·bullets 에서 긍정·부정(아쉬움) 상위 반응을 말할 때는 위 키워드 순위의 키워드와 건수를 따를 것. 순위가 비어 있지 않으면 순위에 없는 키워드를 '상위'·'가장 많은' 반응이라고 쓰지 말 것.\n"
            "consumer_target은 단순 인구통계가 아니라 구체적 '사용 장면(Usage Scenario)'별 물리·규정 제약 조건과 기능 선택의 득·실(Trade-off)을 반드시 도출할 것.\n"
            f"own_sentiment_deep_dive는 자사 '{project.brand_name}' 단독으로 소비자가 긍정적으로 느끼는 이유(긍정 3행)와 부정·이탈을 느끼는 이유(부정 3행)를 "
            "단순 키워드가 아니라 '왜 그렇게 느끼는지(Why)' 구체적 원인과 근거 중심으로 정리할 것.\n"
            "반환 JSON 키:\n"
            "- consumer_target: {headcopy, table:{headers:['사용 장면(Usage Scenario)','물리·환경 제약','기능 득(Gain)','기능 실(Trade-off)'], rows(VOC·리서치로 확인된 장면만 2~3행, 각 셀 <=40자)}, bullets(3개), footnote}\n"
            "- consumer_voc: {headcopy, bullets(3개 — 감성 분포 및 채널별 발화 특성), footnote}\n"
            "- consumer_voc_voices: {headcopy, bullets(3개 — 긍·부정 상위 반응 키워드와 대표 발화가 보여주는 선택 이유·이탈 요인)} (원문 인용 표는 시스템이 키워드 순위 기준으로 채우므로 table·footnote 를 쓰지 말 것)\n"
            "- own_sentiment_deep_dive: {headcopy, table:{headers:['구분','핵심 요인','왜 그렇게 느끼는가 (구체적 이유)','근거·시사점'], rows(긍정 3행 + 부정 3행, 1열은 '긍정' 또는 '부정')}, bullets(3개 — 자사 긍정 강점 유지·부정 원인 해소 방향), footnote}\n"
            "- consumer_brand_compare: {headcopy, table:{headers:['브랜드','핵심 호감·연상 키워드','우려·이탈 키워드','자사 시사점'], rows(3~5행)}, bullets(3개), footnote}"
        )
        return await self.claude.complete_json(
            system_prompt=(
                "You are a senior consumer insights director at PTKOREA. "
                "Extract real KBF triggers, friction points, deep-dive own-brand positive/negative reasons (Why), and brand perception differences with Korean pure-noun endings (~ 증가, ~ 요인, ~ 필요). "
                "Never end clauses with ~다, ~함, ~음, ~됨, ~임, ~큼, ~바꿈. Never put unescaped double quotes or newlines inside JSON string values; use single quotes only. Return valid RFC8259 JSON only."
            ),
            user_prompt=prompt,
            max_tokens=6400,
        )

    async def _run_batch_consumer_trends_bench(
        self, project: Project, ctx: dict[str, Any]
    ) -> dict[str, Any]:
        dedicated_trend_reports = [
            r for r in ctx["perplexity_reports"]
            if r["section"] == "5_TREND_BENCHMARK"
        ]
        trend_reports = dedicated_trend_reports or [
            r for r in ctx["perplexity_reports"]
            if r["section"] in {"4_CONSUMER", "2_MARKET"}
        ]
        target_aud = (getattr(project, "target_audience", None) or "").strip() or f"{market_label(project)} 핵심 타겟"
        bench_list = ", ".join(getattr(project, "benchmark_brands", None) or []) or "유사 카테고리 선도 브랜드"
        excluded_brands = ", ".join(
            [project.brand_name, *[c.brand_name for c in project.competitors]]
        )
        whitelist_block = build_brand_whitelist_prompt_block(project)
        prompt = (
            f"분석 대상: {ctx['target']} | 기간: {ctx['period']} | 핵심 타겟: {target_aud} | 참고 브랜드 힌트: {bench_list}\n\n"
            f"{whitelist_block}\n\n"
            f"[PART 5 전용 — 타 카테고리·유사 타겟 브랜드 성공 사례 리서치]\n{json.dumps(trend_reports, ensure_ascii=False)}\n\n"
            f"[해시태그 3갈래 비교 & 포맷 갭 분석 (5-1 전용)]\n{json.dumps(ctx.get('hashtag_3way', {}), ensure_ascii=False)}\n\n"
            f"[자사·경쟁사 SNS 포맷 참고 (5-1 포맷 갭 비교 전용 — 5-2·5-3 사례 브랜드로 사용 금지)]\n{json.dumps(ctx['sns_posts'][:6], ensure_ascii=False)}\n\n"
            f"{PPT_STYLE_PROMPT_RULES}\n\n"
            "아래 트렌드 동향 분석(PART 5) 블록 JSON을 작성해줘. 실제 브랜드명과 검증된 실행 방식·성과만 명시하고 미확인 수치는 '-' 처리.\n"
            f"★ 핵심 금지 규칙: consumer_benchmarks(5-2)와 trend_case_details(5-3 개별 심층 장표 4장)에는 자사 및 직접 경쟁사({excluded_brands})를 넣지 말고, 반드시 [PART 5 전용 리서치] 및 citation_entries에 등장하는 타 카테고리·유사 타겟 외부 브랜드 성공 사례만 정리할 것.\n"
            "★ 실명 브랜드 우선: 리서치 본문이나 citation_entries에 구체적인 실명 브랜드(예: 특정 패션·뷰티·플랫폼 브랜드)가 있으면 '비공개/익명 브랜드' 대신 반드시 실명 브랜드 4개를 선정할 것.\n"
            "★ 1:1 정합성: consumer_benchmarks(5-2 요약 표 4행: 디지털 캠페인·온라인 이벤트·소셜 콘텐츠·인플루언서 협업)에 들어가는 4개 브랜드와 trend_case_details(5-3 심층 장표 4장)의 4개 브랜드를 정확히 같은 순서·같은 브랜드로 맞춰서, 5-2에서 한눈에 비교하고 5-3(1/4~4/4)에서 브랜드별로 하나씩 세세하게 풀어줄 것.\n"
            "반환 JSON 키:\n"
            "- consumer_trends_social: {headcopy, bullets(3개 — 태그 갈래별 신호와 자사 포맷 갭), footnote}\n"
            "- consumer_benchmarks: {headcopy, table:{headers:['마케팅 영역','참고 브랜드','핵심 성공 사례 및 실행 방식','자사 적용 포인트'], rows(디지털 캠페인·온라인 이벤트·소셜 콘텐츠·인플루언서 협업 4행)}, bullets(3개), footnote}\n"
            "- trend_case_details: 정확히 4개 객체 배열 (디지털 캠페인, 온라인 이벤트, 소셜 콘텐츠, 인플루언서 협업 각 1개씩 브랜드별 심층 분석):\n"
            "  각 객체 = {\n"
            "    brand_name(실명 브랜드명), area(디지털 캠페인|온라인 이벤트|소셜 콘텐츠|인플루언서 협업),\n"
            "    campaign_name(대표 캠페인·프로젝트명), target_channel(타겟 연령대 · 핵심 채널),\n"
            "    source_url(위 citation_entries 중 이 브랜드 사례가 확인된 정확한 URL 1개, 없으면 null),\n"
            "    headcopy(44자 이내 명사형 종결 핵심 시사점),\n"
            "    overview(캠페인·실행 개요: 시기·배경·타겟·콘셉트를 80~150자로 구체적이고 세세하게 작성),\n"
            "    strategy(핵심 실행 전략: 인플루언서 규모·콘텐츠 포맷·이벤트/팝업 운영 구조를 80~150자로 세세하게 작성),\n"
            "    performance(확인된 성과·반응: 매출·조회·참여·화제성 등 출처 확인 지표와 반응을 70~140자로 작성, 미확인은 '-'),\n"
            f"    own_application({project.brand_name} 적용 전략: {project.brand_name} {project.product_name}에 바로 이식할 타겟·포맷·메시지 실행안을 80~150자로 세세하게 작성),\n"
            "    bullets(2~3개 핵심 시사점), footnote(출처 각주)\n"
            "  }"
        )
        return await self.claude.complete_json(
            system_prompt=(
                "You are a creative & trend strategist at PTKOREA translating target-age social trends and similar-category brand success cases (digital campaigns, online events, social content, influencer programs) into deep, brand-by-brand actionable playbooks with crisp Korean PPT style. Return valid JSON only."
            ),
            user_prompt=prompt,
            max_tokens=7200,
        )

    async def _run_batch_summary_conclusion(
        self,
        project: Project,
        ctx: dict[str, Any],
        split_mode: SummarySplitMode,
        *,
        stage1_digest: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        summary_count = 4 if split_mode == SummarySplitMode.SPLIT_4 else 2
        digest_block = json.dumps(stage1_digest or [], ensure_ascii=False)
        prompt = (
            f"분석 대상: {ctx['target']} | 기간: {ctx['period']} | 주요 경쟁사: {', '.join(ctx['competitors']) or '없음'}\n\n"
            f"[1~4장 장표별 핵심 결론 요약(인과 연결용)]\n{digest_block}\n\n"
            f"[Perplexity 요약]\n{json.dumps([{'section': r['section'], 'title': r['title'], 'excerpt': r['content'][:700]} for r in ctx['perplexity_reports']], ensure_ascii=False)}\n\n"
            f"[데이터랩]\n{json.dumps(ctx['datalab'], ensure_ascii=False)}\n\n"
            f"[SNS·뉴스 요약]\n{json.dumps({'profiles': ctx['sns_profiles'], 'top_posts': ctx['sns_posts'][:6], 'press_topics': ctx.get('press_overview', {}).get('topics', [])[:4]}, ensure_ascii=False)}\n\n"
            f"[VOC 샘플]\n{json.dumps(ctx['consumer_voc'][:10], ensure_ascii=False)}\n\n"
            f"{PPT_STYLE_PROMPT_RULES}\n\n"
            "아래 4개 섹션 JSON을 작성해줘. 특히 as_is_to_be와 overview는 1~4장 팩트를 독립 나열하지 말고 "
            "'A 현상(예: 상시 고할인/SNS 성과 편차) → B 결과(소비자 신뢰 의심/전환 저조) → C 전략 필요'처럼 장표 간 인과관계를 직접 연결해 작성.\n"
            "- overview: Executive Summary 장표용. {headcopy(전체 핵심 결론 1줄 <=44자), table:{headers:['핵심 영역','주요 현황 및 인사이트'], rows(정확히 5행: '1. 자사', '2. 시장', '3. 경쟁', '4. 소비자', '5. 트렌드 동향' — 각 행 인사이트 <=52자)}, bullets:[{claim, evidence_quote, source_name}](서로 다른 파트를 엮는 인과적 시사점 2~3개 <=45자)}\n"
            f"- summary_parts: 길이 {summary_count} 배열. 각 원소={{headcopy, table:{{headers:['영역','확인된 핵심 사실','전략적 의미'], rows}}, bullets:[{{claim, evidence_quote, source_name}}] (So What 핵심 시사점 2개)}}\n"
            "- as_is_to_be: {headcopy, as_is_points(1·3장 근거 기반 현재 진단 3개), key_issues(4장 VOC·시장 결과와 연결된 핵심 원인 3개), to_be_directions(인과를 해결할 실행 전략 3개)}\n"
            "- data_gaps: {headcopy, table:{headers:['미확인(공백) 항목','미수집 사유','보완 과제'], rows(4~5행)}, bullets:[{{claim, evidence_quote, source_name}}] (2개)}\n"
            "공백·미수집 이야기는 data_gaps(부록 2) 블록에만 쓰고, overview·summary_parts·as_is_to_be 에는 쓰지 않음 (규칙 11)."
        )
        return await self.claude.complete_json(
            system_prompt=(
                "You synthesize Executive Summary, 3C recaps, AS-IS->TO-BE strategy, and data-gap audits for PTKOREA using concise Korean pure-noun endings (~ 확대, ~ 전환, ~ 필요). "
                "Never end clauses with ~다, ~함, ~음, ~됨, ~임, ~큼, ~바꿈. Return valid JSON only without markdown."
            ),
            user_prompt=prompt,
            max_tokens=5800,
        )

    @staticmethod
    def _apply_synthesis(
        deck: list[SlideDraft],
        res: dict[str, Any],
        split_mode: SummarySplitMode,
        project: Project,
    ) -> None:
        key_map = {
            "OVERVIEW": "overview",
            "OWN_PROFILE": "own_profile",
            "OWN_NEW_PRODUCTS": "own_new_products",
            "OWN_PRODUCTS_PRICE": "own_products_price",
            "OWN_CHANNELS": "own_channels",
            "OWN_INSTAGRAM_TOP5": "own_instagram_top5",
            "OWN_YOUTUBE_TOP5": "own_youtube_top5",
            "OWN_CREATOR_COLLABS": "own_creator_collabs",
            "OWN_PRESS_ANALYSIS": "own_press_analysis",
            "MARKET_OVERVIEW": "market_overview",
            "MARKET_DEMAND_TREND": "market_demand_trend",
            "MARKET_SIGNALS": "market_signals",
            "MARKET_PLAYERS": "market_players",
            "COMPETITOR_MATRIX": "competitor_matrix",
            "COMPETITOR_PRICE_TREND": "competitor_price_trend",
            "COMPETITOR_SNS_TOP5": "competitor_sns_top5",
            "COMPETITOR_PRESS": "competitor_press",
            "COMPETITOR_MARKETING_6": "competitor_marketing_6",
            "COMPETITOR_MARKETING_DETAIL": "competitor_marketing_detail",
            "CONSUMER_TARGET": "consumer_target",
            "CONSUMER_VOC": "consumer_voc",
            "CONSUMER_VOC_VOICES": "consumer_voc_voices",
            "OWN_SENTIMENT_DEEP_DIVE": "own_sentiment_deep_dive",
            "CONSUMER_BRAND_COMPARE": "consumer_brand_compare",
            "CONSUMER_TRENDS_SOCIAL": "consumer_trends_social",
            "CONSUMER_BENCHMARKS": "consumer_benchmarks",
            "TREND_BENCHMARK_CASES": "trend_benchmark_cases",
            "DATA_GAP": "data_gaps",
        }
        brands = [project.brand_name, *[c.brand_name for c in project.competitors[:4]]]
        comp_details = res.get("competitor_details") if isinstance(res.get("competitor_details"), list) else []
        comp_detail_idx = 0
        comp_sns_slides_res = (
            res.get("competitor_sns_slides") if isinstance(res.get("competitor_sns_slides"), list) else []
        )
        comp_sns_idx = 0
        own_global_sns_res = (
            res.get("own_global_sns_slides") if isinstance(res.get("own_global_sns_slides"), list) else []
        )
        own_global_sns_idx = 0
        brand_mkt_details_res = (
            res.get("brand_marketing_details") if isinstance(res.get("brand_marketing_details"), list) else []
        )
        brand_mkt_idx = 0
        trend_case_details_res = (
            res.get("trend_case_details") if isinstance(res.get("trend_case_details"), list) else []
        )
        trend_case_idx = 0
        total_trend_case_slides = sum(1 for s in deck if s.slide_type == "TREND_BENCHMARK_CASE_DETAIL")
        summary_parts = res.get("summary_parts") if isinstance(res.get("summary_parts"), list) else []
        summary_idx = 0

        sns_slides = {"OWN_INSTAGRAM_TOP5", "OWN_YOUTUBE_TOP5", "OWN_CREATOR_COLLABS", "COMPETITOR_SNS_TOP5"}
        press_slides = {"OWN_PRESS_ANALYSIS", "COMPETITOR_PRESS"}

        for slide in deck:
            if slide.slide_type == "COMPETITOR_SNS_TOP5":
                block = (
                    comp_sns_slides_res[comp_sns_idx]
                    if comp_sns_idx < len(comp_sns_slides_res) and isinstance(comp_sns_slides_res[comp_sns_idx], dict)
                    else (res.get("competitor_sns_top5") if isinstance(res.get("competitor_sns_top5"), dict) else None)
                )
                comp_sns_idx += 1
                if isinstance(block, dict):
                    hc = polish_korean_ppt_style(block.get("headcopy"))
                    if hc:
                        slide.headcopy = hc[:180]
                    if "bullets" in block:
                        slide.bullets_json = _sanitize_bullets(block.get("bullets"), list(slide.bullets_json or []))
                    if "cards" in block:
                        DeckSynthesizer._apply_sns_card_summaries(slide, block.get("cards"))
                    fn = clean_slide_text(block.get("footnote"))
                    if fn and not slide.footnote:
                        slide.footnote = fn[:480]
                continue

            if slide.slide_type == "OWN_SNS_TOP5":
                block = (
                    own_global_sns_res[own_global_sns_idx]
                    if own_global_sns_idx < len(own_global_sns_res) and isinstance(own_global_sns_res[own_global_sns_idx], dict)
                    else None
                )
                own_global_sns_idx += 1
                if isinstance(block, dict):
                    hc = polish_korean_ppt_style(block.get("headcopy"))
                    if hc:
                        slide.headcopy = hc[:180]
                    if "bullets" in block:
                        prev_bullets = list(slide.bullets_json or [])
                        slide.bullets_json = _sanitize_bullets(block.get("bullets"), prev_bullets)
                        if slide.bullets_json is not prev_bullets:
                            mark_ai_written(slide, ELEMENT_BULLETS, method=AI_SUMMARY_METHOD)
                    if "cards" in block:
                        DeckSynthesizer._apply_sns_card_summaries(slide, block.get("cards"))
                    fn = clean_slide_text(block.get("footnote"))
                    if fn and not slide.footnote:
                        slide.footnote = fn[:480]
                continue

            if slide.slide_type == "COMPETITOR_MARKETING_BRAND_DETAIL":
                block = (
                    brand_mkt_details_res[brand_mkt_idx]
                    if brand_mkt_idx < len(brand_mkt_details_res) and isinstance(brand_mkt_details_res[brand_mkt_idx], dict)
                    else None
                )
                brand_mkt_idx += 1
                if isinstance(block, dict):
                    hc = polish_korean_ppt_style(block.get("headcopy"))
                    if hc:
                        slide.headcopy = hc[:180]
                    raw_axes = block.get("axes")
                    if isinstance(raw_axes, list) and raw_axes:
                        new_rows: list[list[str]] = []
                        meta_axes: list[dict[str, Any]] = []
                        for ax_idx, (default_ax, _) in enumerate(MARKETING_6_AXES):
                            ax_obj = raw_axes[ax_idx] if ax_idx < len(raw_axes) and isinstance(raw_axes[ax_idx], dict) else {}
                            ax_name = clean_slide_text(ax_obj.get("axis"))[:22] or default_ax
                            try:
                                sc_val = max(1, min(5, int(round(float(ax_obj.get("score", 1))))))
                            except (TypeError, ValueError):
                                sc_val = 1
                            grade = score_to_marketing_grade(sc_val)
                            detail = smart_truncate(
                                polish_korean_ppt_style(ax_obj.get("evidence_detail")),
                                78,
                            ) or "-"
                            new_rows.append([ax_name, f"{sc_val}점 ({grade})", detail])
                            meta_axes.append({"axis": ax_name, "score": sc_val, "grade": grade, "summary": detail})
                        slide.table_json = {
                            "headers": ["마케팅 영역", "등급", "대표 캠페인·실행 사례 및 근거"],
                            "rows": new_rows,
                        }
                        # Keep visual_assets metadata synced
                        updated_assets = []
                        for a in slide.visual_assets_json or []:
                            if isinstance(a, dict) and a.get("asset_type") == "MARKETING_BRAND_EVIDENCE":
                                meta = dict(a.get("metadata") or {})
                                prev_axes = {str(x.get("axis")): x for x in (meta.get("axes") or []) if isinstance(x, dict)}
                                merged_axes = []
                                for ma in meta_axes:
                                    prev = prev_axes.get(ma["axis"]) or {}
                                    merged_axes.append({**prev, **ma})
                                meta["axes"] = merged_axes
                                updated_assets.append({**a, "metadata": meta})
                            else:
                                updated_assets.append(a)
                        slide.visual_assets_json = updated_assets
                    if "bullets" in block:
                        slide.bullets_json = _sanitize_bullets(block.get("bullets"), list(slide.bullets_json or []))
                continue

            if slide.slide_type == "TREND_BENCHMARK_CASE_DETAIL":
                block = (
                    trend_case_details_res[trend_case_idx]
                    if trend_case_idx < len(trend_case_details_res)
                    and isinstance(trend_case_details_res[trend_case_idx], dict)
                    else None
                )
                trend_case_idx += 1
                if isinstance(block, dict):
                    b_name = clean_slide_text(block.get("brand_name"))[:36] or f"참고 브랜드 {trend_case_idx}"
                    area_txt = clean_slide_text(block.get("area"))[:20] or "트렌드 사례"
                    camp_name = clean_slide_text(block.get("campaign_name"))[:60]
                    tgt_ch = clean_slide_text(block.get("target_channel"))[:60]
                    src_url = str(block.get("source_url") or "").strip()
                    if not src_url.startswith(("http://", "https://")):
                        src_url = ""
                    slide.title = f"5-3 ({trend_case_idx}/{max(1, total_trend_case_slides)}). 트렌드 동향 심층 사례 — {b_name} ({area_txt})"
                    hc = polish_korean_ppt_style(block.get("headcopy"))
                    if hc:
                        slide.headcopy = hc[:180]
                    overview_txt = smart_truncate(
                        polish_korean_ppt_style(block.get("overview")), 190
                    ) or "-"
                    strategy_txt = smart_truncate(
                        polish_korean_ppt_style(block.get("strategy")), 190
                    ) or "-"
                    perf_txt = smart_truncate(
                        polish_korean_ppt_style(block.get("performance")), 170
                    ) or "-"
                    apply_txt = smart_truncate(
                        polish_korean_ppt_style(block.get("own_application")), 190
                    ) or "-"
                    slide.table_json = {
                        "headers": ["심층 분석 항목", "세부 실행 내용 및 근거"],
                        "rows": [
                            ["캠페인 실행 개요", overview_txt],
                            ["핵심 실행 전략", strategy_txt],
                            ["확인된 성과 및 반응", perf_txt],
                            [f"{project.brand_name} 적용 전략", apply_txt],
                        ],
                    }
                    updated_assets = []
                    for a in slide.visual_assets_json or []:
                        if isinstance(a, dict) and a.get("asset_type") == "TREND_CASE_DETAIL":
                            meta = dict(a.get("metadata") or {})
                            meta["brand_name"] = b_name
                            meta["area"] = area_txt
                            if camp_name:
                                meta["campaign_name"] = camp_name
                            if tgt_ch:
                                meta["target_channel"] = tgt_ch
                            if src_url:
                                meta["source_url"] = src_url
                            updated_assets.append({**a, "title": f"{b_name} 심층 사례", "metadata": meta})
                        else:
                            updated_assets.append(a)
                    slide.visual_assets_json = updated_assets
                    if "bullets" in block:
                        slide.bullets_json = _sanitize_bullets(block.get("bullets"), list(slide.bullets_json or []))
                    fn = clean_slide_text(block.get("footnote"))
                    if fn:
                        slide.footnote = fn[:480]
                continue

            if slide.slide_type in key_map:
                block = res.get(key_map[slide.slide_type])
                if not isinstance(block, dict):
                    continue
                hc = polish_korean_ppt_style(block.get("headcopy"))
                if hc:
                    slide.headcopy = hc[:180]
                if "kpi_cards" in block and slide.slide_type not in (sns_slides | press_slides):
                    slide.kpi_cards_json = _sanitize_kpis(block.get("kpi_cards"), list(slide.kpi_cards_json or []))
                # 실발화 표는 키워드 순위 기준 대표 발화로 채운다 — AI 가 예시를 골라 덮어쓰지 않게 (#152)
                if "table" in block and slide.slide_type not in press_slides and slide.slide_type not in VOC_FIXED_TABLE_TYPES:
                    prev_table = slide.table_json
                    slide.table_json = _sanitize_table(block.get("table"), slide.table_json)
                    if slide.table_json is not prev_table:
                        mark_ai_written(slide, ELEMENT_TABLE, method=AI_SUMMARY_METHOD)
                    if slide.slide_type == "OWN_NEW_PRODUCTS" and isinstance(slide.table_json, dict):
                        raw_rows = list(slide.table_json.get("rows") or [])
                        hollow_markers = {"", "-", "확인 못 함", "미확인", "n/a", "none", "null"}
                        valid_rows = [
                            r for r in raw_rows
                            if isinstance(r, list)
                            and len(r) > 1
                            and clean_slide_text(str(r[1])).strip().lower() not in hollow_markers
                        ]
                        if valid_rows:
                            slide.table_json = {**slide.table_json, "rows": valid_rows[:4]}
                if "bullets" in block:
                    prev_bullets = list(slide.bullets_json or [])
                    slide.bullets_json = _sanitize_bullets(block.get("bullets"), prev_bullets)
                    if slide.bullets_json is not prev_bullets:
                        mark_ai_written(slide, ELEMENT_BULLETS, method=AI_SUMMARY_METHOD)
                if slide.slide_type in {"OWN_INSTAGRAM_TOP5", "OWN_YOUTUBE_TOP5", "OWN_CREATOR_COLLABS"} and "cards" in block:
                    DeckSynthesizer._apply_sns_card_summaries(slide, block.get("cards"))
                fn = clean_slide_text(block.get("footnote"))
                if fn and not slide.footnote:
                    slide.footnote = fn[:480]

                # Handle chart metadata per asset_type
                assets = list(slide.visual_assets_json or [])
                if assets:
                    first = dict(assets[0])
                    atype = first.get("asset_type")
                    if atype == "PRICE_DISCOUNT_BAR":
                        pd_items = _sanitize_price_discount_items(block.get("price_discount_items"))
                        if not pd_items:
                            pd_items = _extract_price_discount_from_table(slide.table_json)
                        if pd_items:
                            max_p = max(
                                max(float(it.get("list_price") or 0), float(it.get("sale_price") or 0))
                                for it in pd_items
                            )
                            if 0 < max_p < 1.0:
                                pd_items = [
                                    {
                                        **it,
                                        "list_price": round(float(it["list_price"]) * 10_000),
                                        "sale_price": round(float(it["sale_price"]) * 10_000),
                                    }
                                    for it in pd_items
                                ]
                                price_unit = "원"
                            else:
                                price_unit = "만원"
                            first["metadata"] = {"unit": price_unit, "items": pd_items}
                            slide.visual_assets_json = [first, *assets[1:]]
                            # 덤벨 차트가 정가·할인가·할인율을 보여주므로 표에서는 가격 열을 뺀다.
                            slide.table_json = _keep_leading_columns(slide.table_json, 2)
                        else:
                            slide.visual_assets_json = []
                    elif atype == "MARKETING_HEATMAP":
                        hm_rows = _sanitize_heatmap_rows(block.get("heatmap_scores"), brands)
                        if hm_rows:
                            old_meta = dict(first.get("metadata") or {})
                            first["metadata"] = {
                                **old_meta,
                                "brands": brands,
                                "rows": _merge_heatmap_evidence(hm_rows, old_meta.get("rows") or []),
                            }
                            slide.visual_assets_json = [first, *assets[1:]]
                    elif atype == "CASE_STUDY_BOARD":
                        meta = dict(first.get("metadata") or {})
                        synth_tbl = _sanitize_table(block.get("table"), None) or {}
                        synth_rows = [r for r in (synth_tbl.get("rows") or []) if isinstance(r, list) and r]
                        if synth_rows:
                            meta["execution_points"] = [
                                smart_truncate(
                                    polish_korean_ppt_style(
                                        f"{clean_slide_text(str(r[0]))}: {clean_slide_text(str(r[2] if len(r) > 2 else (r[1] if len(r) > 1 else '')))}"
                                    ),
                                    74,
                                )
                                for r in synth_rows[:3]
                            ]
                        first["metadata"] = meta
                        slide.visual_assets_json = [first, *assets[1:]]

                if slide.slide_type == "MARKET_OVERVIEW":
                    _apply_market_overview_layout(slide, block)
                elif slide.slide_type == "COMPETITOR_PRICE_TREND":
                    _apply_competitor_price_layout(slide)

                # Preserve LLM reading_guide metadata if supplied
                guide_text = clean_slide_text(block.get("reading_guide"))[:90]
                if guide_text:
                    cur_assets = list(slide.visual_assets_json or [])
                    if cur_assets:
                        top_asset = dict(cur_assets[0])
                        meta = dict(top_asset.get("metadata") or {})
                        meta["reading_guide"] = guide_text
                        top_asset["metadata"] = meta
                        slide.visual_assets_json = [top_asset, *cur_assets[1:]]
                    else:
                        slide.visual_assets_json = [
                            {
                                "asset_type": "READING_GUIDE",
                                "title": "읽는 법",
                                "caption": guide_text,
                                "metadata": {"reading_guide": guide_text},
                            }
                        ]

            elif slide.slide_type == "COMPETITOR_DETAIL":
                if comp_detail_idx < len(comp_details) and isinstance(comp_details[comp_detail_idx], dict):
                    block = comp_details[comp_detail_idx]
                    hc = polish_korean_ppt_style(block.get("headcopy"))
                    if hc:
                        slide.headcopy = hc[:180]
                    slide.table_json = _sanitize_table(block.get("table"), slide.table_json)
                    slide.bullets_json = _sanitize_bullets(block.get("bullets"), list(slide.bullets_json or []))
                comp_detail_idx += 1

            elif slide.slide_type == "SUMMARY_PART":
                if summary_idx < len(summary_parts) and isinstance(summary_parts[summary_idx], dict):
                    block = summary_parts[summary_idx]
                    hc = polish_korean_ppt_style(block.get("headcopy"))
                    if hc:
                        slide.headcopy = hc[:180]
                    slide.table_json = _sanitize_table(block.get("table"), slide.table_json)
                    slide.bullets_json = _sanitize_bullets(block.get("bullets"), list(slide.bullets_json or []))
                summary_idx += 1

            elif slide.slide_type == "CONCLUSION_ASIS_TOBE":
                a2b = res.get("as_is_to_be")
                if isinstance(a2b, dict):
                    hc = polish_korean_ppt_style(a2b.get("headcopy"))
                    if hc:
                        slide.headcopy = hc[:180]
                    existing_a2b = slide.as_is_to_be_json or {}
                    slide.as_is_to_be_json = {
                        "as_is_points": [
                            polish_korean_ppt_style(x)[:120]
                            for x in (a2b.get("as_is_points") or existing_a2b.get("as_is_points", []))
                            if clean_slide_text(x)
                        ][:3],
                        "key_issues": [
                            polish_korean_ppt_style(x)[:120]
                            for x in (a2b.get("key_issues") or existing_a2b.get("key_issues", []))
                            if clean_slide_text(x)
                        ][:3],
                        "to_be_directions": [
                            polish_korean_ppt_style(x)[:120]
                            for x in (a2b.get("to_be_directions") or existing_a2b.get("to_be_directions", []))
                            if clean_slide_text(x)
                        ][:3],
                        "linked_fact_ids": existing_a2b.get("linked_fact_ids", []),
                    }
