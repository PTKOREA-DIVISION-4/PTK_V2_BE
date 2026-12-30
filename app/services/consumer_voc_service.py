"""소비자 게시글(VOC) 전체 감성 판정 · 반응 키워드 순위 · 대표 발화 선정 (#152).

- 소비자 섹션의 게시글(리서치 보고서 제외)을 50건씩 묶어 Claude 가 감성(긍정/부정/중립/혼합)과
  반응 키워드(소비자가 반응한 속성, 짧은 명사구)를 붙인다.
- 판정 결과는 원문 metadata_json["voc"] 와 sentiment 에 저장하고, 한 번 판정한 원문은 다시 판정하지 않는다.
- 같은 뜻의 키워드는 Claude 1회 호출로 대표 키워드(theme)로 묶는다. 새 판정이 있을 때만 다시 묶는다.
- 장표: 긍정·부정(혼합 포함)별 대표 키워드 언급 수 순위, 상위 키워드마다 대표 발화 1건.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter
from datetime import datetime
from typing import Any

from app.models.collection import RawSourceItem
from app.models.project import Project
from app.schemas.common import SectionCode
from app.services.evidence_map import is_voc_source
from app.services.project_labels import market_label
from app.services.text_cleanup import clean_evidence_quote
from app.services.translation_service import KO_QUOTE_KEY

logger = logging.getLogger(__name__)


def _clean_text(text: str | None) -> str:
    """판정 입력·키워드용 가벼운 정리 (장표 문구 정리는 deck_sections 가 맡는다)."""
    return re.sub(r"\s+", " ", (text or "").replace("**", "")).strip()

VOC_META_KEY = "voc"
VOC_BATCH_SIZE = 50
VOC_SNIPPET_MAX = 400  # 반응 문장을 뽑을 수 있게 발췌를 넉넉히 (#154)
VOC_KEYWORD_MAX = 12
VOC_SENTIMENTS = ("POSITIVE", "NEGATIVE", "NEUTRAL", "MIXED")
POLARITY_POSITIVE = "POSITIVE"
POLARITY_NEGATIVE = "NEGATIVE"
# 대표 발화로 쓰려면 인용문이 이 정도는 돼야 한다 (짧은 감탄사 제외)
QUOTE_MIN_CHARS = 20
QUOTE_MAX_CHARS = 120
# AI 가 원문에서 그대로 뽑은 반응 문장의 길이 범위 (#154)
REACTION_MIN_CHARS = 8
REACTION_MAX_CHARS = 140
# 키워드 순위 장표: 이 건수 이상 언급된 키워드만, 같은 방향 발화가 이 수 미만이면 표본 적음
KEYWORD_MIN_COUNT = 2
SMALL_SAMPLE_TOTAL = 10

CLASSIFY_SYSTEM_PROMPT = (
    "너는 한국 소비자 커뮤니티·블로그 글을 분석하는 마케팅 리서처다. "
    "글마다 제목·본문 발췌만 보고 판정한다. 추측하지 않는다. JSON 만 반환한다."
)
MERGE_SYSTEM_PROMPT = (
    "너는 소비자 반응 키워드를 정리하는 마케팅 리서처다. "
    "같은 속성을 가리키는 키워드만 하나로 묶는다. 다른 속성을 억지로 합치지 않는다. JSON 만 반환한다."
)


def voc_label(src: RawSourceItem) -> dict[str, Any] | None:
    meta = src.metadata_json if isinstance(src.metadata_json, dict) else {}
    label = meta.get(VOC_META_KEY)
    return label if isinstance(label, dict) and label.get("sentiment") in VOC_SENTIMENTS else None


def is_consumer_voc(src: RawSourceItem) -> bool:
    meta = src.metadata_json if isinstance(src.metadata_json, dict) else {}
    return (
        src.section_code == SectionCode.CONSUMER.value
        and is_voc_source(src)
        and not meta.get("is_account_profile")
    )


def needs_voc_label(src: RawSourceItem) -> bool:
    return is_consumer_voc(src) and voc_label(src) is None


def voc_theme(src: RawSourceItem) -> str:
    label = voc_label(src) or {}
    return str(label.get("theme") or label.get("keyword") or "").strip()


def polarity(sentiment: str | None) -> str | None:
    """장표 집계 방향: 혼합 반응은 4-2 장표와 같이 '아쉬움(부정)' 쪽으로 센다."""
    s = (sentiment or "").upper()
    if s == "POSITIVE":
        return POLARITY_POSITIVE
    if s in {"NEGATIVE", "MIXED"}:
        return POLARITY_NEGATIVE
    return None


def _set_label(src: RawSourceItem, label: dict[str, Any]) -> None:
    meta = dict(src.metadata_json or {}) if isinstance(src.metadata_json, dict) else {}
    meta[VOC_META_KEY] = label
    src.metadata_json = meta  # 새 dict 로 바꿔야 JSON 컬럼 변경이 저장된다
    src.sentiment = label["sentiment"]


def source_text(src: RawSourceItem) -> str:
    """판정 입력이자 반응 문장 대조 기준. 본문 발췌가 인용문보다 길면 본문을 쓴다 (블로그 화면 문구 제거)."""
    quote = clean_evidence_quote(src.evidence_quote) or ""
    content = clean_evidence_quote(src.content) or ""
    base = content if len(content) > len(quote) else quote
    return _clean_text(base)[:VOC_SNIPPET_MAX]


def _norm(text: str) -> str:
    return re.sub(r"[\s\"'“”‘’]+", "", text or "")


def verify_reaction_quote(quote: str, text: str) -> str:
    """AI 가 뽑은 반응 문장이 원문에 그대로 있을 때만 돌려준다 (공백·따옴표 차이는 무시). 지어낸 인용 방지."""
    q = _clean_text(quote).strip("\"'“”‘’ ")
    if not (REACTION_MIN_CHARS <= len(q) <= REACTION_MAX_CHARS):
        return ""
    return q if _norm(q) and _norm(q) in _norm(text) else ""


REACTION_RULE = (
    "quote: POSITIVE·NEGATIVE·MIXED 면 글쓴이의 반응(좋은 점·아쉬운 점)이 드러난 문장 하나를 text 에서 글자 그대로 복사 "
    f"({REACTION_MIN_CHARS}~{REACTION_MAX_CHARS}자, 고치거나 요약하지 말 것). MIXED 면 아쉬움 쪽 문장. NEUTRAL 이면 빈 문자열."
)


def build_classify_prompt(project: Project, batch: list[RawSourceItem]) -> str:
    items = [
        {"i": idx, "title": _clean_text(src.title)[:100], "text": source_text(src)}
        for idx, src in enumerate(batch)
    ]
    return (
        f"분석 대상: 브랜드='{project.brand_name}', 제품='{project.product_name}', 카테고리='{market_label(project)}'\n"
        "아래 소비자 게시글마다 판정해줘.\n"
        "1. sentiment: 글쓴이가 제품·브랜드에 보인 반응. POSITIVE(만족·추천) | NEGATIVE(불만·우려·이탈) | "
        "MIXED(장점과 아쉬움이 함께) | NEUTRAL(정보 공유·질문·광고처럼 평가가 없음) 중 하나.\n"
        "2. keyword: 글쓴이가 반응한 핵심 속성 하나를 2~8자 한국어 명사구로 (예: 흡입력, 소음, 가격, 배터리 지속, 디자인). "
        "MIXED 면 아쉬움 쪽 속성, NEUTRAL 이면 빈 문자열. 브랜드명은 키워드로 쓰지 않는다.\n"
        f"3. {REACTION_RULE}\n\n"
        f"게시글:\n{json.dumps(items, ensure_ascii=False)}\n\n"
        '반환 형식: {"items": [{"i": 0, "sentiment": "POSITIVE", "keyword": "흡입력", "quote": "흡입력이 확실히 세요"}]}'
    )


def build_quote_prompt(batch: list[RawSourceItem]) -> str:
    """이미 판정된 비중립 게시글에 반응 문장만 보충 (#154 이전 판정분)."""
    items = [
        {
            "i": idx,
            "sentiment": (voc_label(src) or {}).get("sentiment"),
            "keyword": voc_theme(src),
            "text": source_text(src),
        }
        for idx, src in enumerate(batch)
    ]
    return (
        "아래 소비자 게시글마다 sentiment·keyword 에 해당하는 반응 문장을 하나씩 뽑아줘.\n"
        f"{REACTION_RULE}\n\n"
        f"게시글:\n{json.dumps(items, ensure_ascii=False)}\n\n"
        '반환 형식: {"items": [{"i": 0, "quote": "..."}]}'
    )


def parse_classifications(res: dict[str, Any], batch: list[RawSourceItem]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for item in res.get("items") or []:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("i"))
        except (TypeError, ValueError):
            continue
        if not 0 <= idx < len(batch):
            continue
        sentiment = str(item.get("sentiment") or "").upper()
        if sentiment not in VOC_SENTIMENTS:
            continue
        keyword = _clean_text(str(item.get("keyword") or ""))[:VOC_KEYWORD_MAX]
        quote = verify_reaction_quote(str(item.get("quote") or ""), source_text(batch[idx]))
        if sentiment == "NEUTRAL":
            keyword, quote = "", ""
        out[batch[idx].id] = {"sentiment": sentiment, "keyword": keyword, "quote": quote}
    return out


def parse_quotes(res: dict[str, Any], batch: list[RawSourceItem]) -> dict[str, str]:
    """보충 응답 → 원문 id 별 검증된 반응 문장. 응답에 없거나 검증 실패면 빈 문자열 (다시 묻지 않는다)."""
    out = {src.id: "" for src in batch}
    for item in res.get("items") or []:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("i"))
        except (TypeError, ValueError):
            continue
        if 0 <= idx < len(batch):
            out[batch[idx].id] = verify_reaction_quote(str(item.get("quote") or ""), source_text(batch[idx]))
    return out


def build_merge_prompt(keyword_counts: Counter[str]) -> str:
    items = [{"keyword": k, "count": n} for k, n in keyword_counts.most_common()]
    return (
        "아래는 소비자 게시글에서 뽑은 반응 키워드와 언급 수다. 같은 속성을 가리키는 키워드를 묶어 대표 키워드를 정해줘.\n"
        "- 대표 키워드는 묶음 안의 키워드 중 가장 짧고 일반적인 것 (2~8자 명사구).\n"
        "- 묶을 것이 없는 키워드는 자기 자신이 대표 키워드.\n"
        "- 입력의 모든 키워드를 빠짐없이 반환.\n\n"
        f"키워드:\n{json.dumps(items, ensure_ascii=False)}\n\n"
        '반환 형식: {"map": {"원래 키워드": "대표 키워드"}}'
    )


def parse_merge(res: dict[str, Any], keywords: list[str]) -> dict[str, str]:
    raw = res.get("map") if isinstance(res.get("map"), dict) else {}
    out: dict[str, str] = {}
    for kw in keywords:
        theme = _clean_text(str(raw.get(kw) or ""))[:VOC_KEYWORD_MAX]
        out[kw] = theme or kw
    return out


async def label_consumer_voc(claude: Any, project: Project, sources: list[RawSourceItem]) -> list[RawSourceItem]:
    """판정이 없는 소비자 게시글을 판정하고 대표 키워드를 붙인다. 값이 바뀐 원문 목록을 돌려준다 (저장용)."""
    if not claude.is_configured():
        return []
    pending = [s for s in sources if needs_voc_label(s)]
    changed: dict[str, RawSourceItem] = {}

    batches = [pending[i : i + VOC_BATCH_SIZE] for i in range(0, len(pending), VOC_BATCH_SIZE)]

    async def _classify(batch: list[RawSourceItem]) -> dict[str, dict[str, Any]]:
        try:
            res = await claude.complete_json(
                system_prompt=CLASSIFY_SYSTEM_PROMPT,
                user_prompt=build_classify_prompt(project, batch),
                max_tokens=4096,
            )
        except Exception as exc:  # 한 묶음 실패는 다음 생성 때 다시 판정한다
            logger.warning("VOC sentiment classification failed for %d items: %s", len(batch), exc)
            return {}
        return parse_classifications(res, batch)

    results = await asyncio.gather(*[_classify(b) for b in batches]) if batches else []
    by_id = {s.id: s for s in pending}
    for result in results:
        for sid, label in result.items():
            src = by_id.get(sid)
            if src is None:
                continue
            _set_label(src, {**label, "theme": label["keyword"]})
            changed[sid] = src
    newly_classified = bool(changed)

    # #154 이전에 판정된 비중립 게시글은 반응 문장만 한 번 보충한다 (quote 키가 없을 때)
    backfill = [
        s for s in sources
        if is_consumer_voc(s)
        and voc_label(s) is not None
        and "quote" not in (voc_label(s) or {})
        and polarity(s.sentiment) is not None
    ]
    quote_batches = [backfill[i : i + VOC_BATCH_SIZE] for i in range(0, len(backfill), VOC_BATCH_SIZE)]

    async def _quotes(batch: list[RawSourceItem]) -> dict[str, str] | None:
        try:
            res = await claude.complete_json(
                system_prompt=CLASSIFY_SYSTEM_PROMPT,
                user_prompt=build_quote_prompt(batch),
                max_tokens=4096,
            )
        except Exception as exc:  # 실패한 묶음은 다음 생성 때 다시 보충한다
            logger.warning("VOC reaction quote backfill failed for %d items: %s", len(batch), exc)
            return None
        return parse_quotes(res, batch)

    quote_results = await asyncio.gather(*[_quotes(b) for b in quote_batches]) if quote_batches else []
    by_id_all = {s.id: s for s in sources}
    for result in quote_results:
        for sid, quote in (result or {}).items():
            src = by_id_all.get(sid)
            if src is None:
                continue
            _set_label(src, {**(voc_label(src) or {}), "quote": quote})
            changed[sid] = src

    labeled = [s for s in sources if is_consumer_voc(s) and voc_label(s) is not None]
    # 키워드 묶기는 새 판정이 있을 때만 (보충만 했으면 대표 키워드는 그대로)
    if newly_classified and labeled:
        keyword_counts: Counter[str] = Counter(
            str((voc_label(s) or {}).get("keyword") or "") for s in labeled
        )
        keyword_counts.pop("", None)
        if len(keyword_counts) > 1:
            try:
                res = await claude.complete_json(
                    system_prompt=MERGE_SYSTEM_PROMPT,
                    user_prompt=build_merge_prompt(keyword_counts),
                    max_tokens=4096,
                )
                theme_map = parse_merge(res, list(keyword_counts))
            except Exception as exc:  # 묶기에 실패하면 원래 키워드로 센다
                logger.warning("VOC keyword merge failed: %s", exc)
                theme_map = {}
            for src in labeled:
                label = dict(voc_label(src) or {})
                kw = str(label.get("keyword") or "")
                theme = theme_map.get(kw, kw) if kw else ""
                if label.get("theme") != theme:
                    label["theme"] = theme
                    _set_label(src, label)
                    changed[src.id] = src
    return list(changed.values())


def rank_voc_keywords(sources: list[RawSourceItem], *, top_n: int = 4, min_count: int = 1) -> dict[str, Any]:
    """긍정·부정(혼합 포함)별 대표 키워드 언급 수 순위. 비중은 같은 방향 발화 중 차지하는 비율."""
    buckets: dict[str, dict[str, list[RawSourceItem]]] = {POLARITY_POSITIVE: {}, POLARITY_NEGATIVE: {}}
    totals = Counter()
    for src in sources:
        if not is_consumer_voc(src) or voc_label(src) is None:
            continue
        pol = polarity(src.sentiment)
        if pol is None:
            continue
        totals[pol] += 1
        theme = voc_theme(src)
        if theme:
            buckets[pol].setdefault(theme, []).append(src)

    def _ranked(pol: str) -> list[dict[str, Any]]:
        total = max(1, totals[pol])
        ordered = sorted(buckets[pol].items(), key=lambda kv: (-len(kv[1]), kv[0]))
        return [
            {
                "keyword": theme,
                "count": len(items),
                "share_pct": round(len(items) / total * 100, 1),
                "sources": items,
            }
            for theme, items in ordered
            if len(items) >= min_count
        ][:top_n]

    return {
        "positive": _ranked(POLARITY_POSITIVE),
        "negative": _ranked(POLARITY_NEGATIVE),
        "positive_total": totals[POLARITY_POSITIVE],
        "negative_total": totals[POLARITY_NEGATIVE],
    }


def _published_key(src: RawSourceItem) -> datetime:
    # 시간대 정보가 섞여 있어도 비교할 수 있게 떼고 비교한다
    return src.published_at.replace(tzinfo=None) if src.published_at else datetime.min


def _mentions(text: str, words: list[str]) -> bool:
    compact = re.sub(r"\s+", "", text)
    return any(w and re.sub(r"\s+", "", w) in compact for w in words)


def has_translation(src: RawSourceItem) -> bool:
    meta = src.metadata_json if isinstance(src.metadata_json, dict) else {}
    return bool(meta.get(KO_QUOTE_KEY))


def has_verified_reaction(src: RawSourceItem) -> bool:
    """원문과 대조를 통과한 반응 문장이 있는지 (해외 원문 포함)."""
    quote = str((voc_label(src) or {}).get("quote") or "")
    return REACTION_MIN_CHARS <= len(quote) <= REACTION_MAX_CHARS


def reaction_quote(src: RawSourceItem) -> str:
    """장표에 그대로 인용할 반응 문장. 해외 원문은 원문 언어라 쓰지 않고 번역 인용을 쓴다."""
    if has_translation(src) or not has_verified_reaction(src):
        return ""
    return str((voc_label(src) or {}).get("quote") or "")


def pick_representative(items: list[RawSourceItem], quote_of: Any) -> RawSourceItem | None:
    """키워드 묶음의 대표 발화 (#154).

    1) 검증된 반응 문장이 있는 글 → 2) 인용문 20~120자이고 키워드가 직접 들어간 글. 각 단계에서 가장 최근 게시글.
    둘 다 없으면 대표 발화를 두지 않는다 (키워드와 무관한 문장을 억지로 넣지 않음)."""
    if not items:
        return None

    def _keywords(src: RawSourceItem) -> list[str]:
        label = voc_label(src) or {}
        return [str(label.get("theme") or ""), str(label.get("keyword") or "")]

    reacted = [s for s in items if has_verified_reaction(s)]  # 해외 원문은 번역 인용으로 보여준다
    direct = [
        s for s in items
        if QUOTE_MIN_CHARS <= len(_clean_text(quote_of(s))) <= QUOTE_MAX_CHARS
        and _mentions(_clean_text(quote_of(s)), _keywords(s))
    ]
    pool = reacted or direct
    return max(pool, key=_published_key) if pool else None


REPRESENTATIVE_RULE = (
    "상위 반응 키워드마다 해당 키워드 글 중 반응 문장이 확인된 가장 최근 게시글 1건 "
    "(AI 가 원문에서 그대로 뽑고 원문과 대조한 문장, 없으면 키워드가 직접 들어간 문장)"
)
# 각주용 짧은 선정 기준 (PPT 각주 칸이 두 줄 정도)
REPRESENTATIVE_RULE_SHORT = "선정: 상위 키워드별 반응 문장이 확인된 최근 발화 1건"
