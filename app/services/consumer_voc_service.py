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

logger = logging.getLogger(__name__)


def _clean_text(text: str | None) -> str:
    """판정 입력·키워드용 가벼운 정리 (장표 문구 정리는 deck_sections 가 맡는다)."""
    return re.sub(r"\s+", " ", (text or "").replace("**", "")).strip()

VOC_META_KEY = "voc"
VOC_BATCH_SIZE = 50
VOC_SNIPPET_MAX = 220
VOC_KEYWORD_MAX = 12
VOC_SENTIMENTS = ("POSITIVE", "NEGATIVE", "NEUTRAL", "MIXED")
POLARITY_POSITIVE = "POSITIVE"
POLARITY_NEGATIVE = "NEGATIVE"
# 대표 발화로 쓰려면 인용문이 이 정도는 돼야 한다 (짧은 감탄사 제외)
QUOTE_MIN_CHARS = 20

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


def build_classify_prompt(project: Project, batch: list[RawSourceItem]) -> str:
    items = [
        {
            "i": idx,
            "title": _clean_text(src.title)[:100],
            "text": _clean_text(src.evidence_quote or src.content or "")[:VOC_SNIPPET_MAX],
        }
        for idx, src in enumerate(batch)
    ]
    return (
        f"분석 대상: 브랜드='{project.brand_name}', 제품='{project.product_name}', 카테고리='{market_label(project)}'\n"
        "아래 소비자 게시글마다 판정해줘.\n"
        "1. sentiment: 글쓴이가 제품·브랜드에 보인 반응. POSITIVE(만족·추천) | NEGATIVE(불만·우려·이탈) | "
        "MIXED(장점과 아쉬움이 함께) | NEUTRAL(정보 공유·질문·광고처럼 평가가 없음) 중 하나.\n"
        "2. keyword: 글쓴이가 반응한 핵심 속성 하나를 2~8자 한국어 명사구로 (예: 흡입력, 소음, 가격, 배터리 지속, 디자인). "
        "MIXED 면 아쉬움 쪽 속성, NEUTRAL 이면 빈 문자열. 브랜드명은 키워드로 쓰지 않는다.\n\n"
        f"게시글:\n{json.dumps(items, ensure_ascii=False)}\n\n"
        '반환 형식: {"items": [{"i": 0, "sentiment": "POSITIVE", "keyword": "흡입력"}]}'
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
        if sentiment == "NEUTRAL":
            keyword = ""
        out[batch[idx].id] = {"sentiment": sentiment, "keyword": keyword}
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

    labeled = [s for s in sources if is_consumer_voc(s) and voc_label(s) is not None]
    if changed and labeled:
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


def rank_voc_keywords(sources: list[RawSourceItem], *, top_n: int = 4) -> dict[str, Any]:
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
            for theme, items in ordered[:top_n]
        ]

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


def pick_representative(items: list[RawSourceItem], quote_of: Any) -> RawSourceItem | None:
    """키워드 묶음의 대표 발화.

    1) 인용문이 20자 이상이고 키워드(대표·원래 키워드)가 직접 들어간 글 → 2) 인용문 20자 이상 → 3) 전체 중 가장 최근 게시글."""
    if not items:
        return None

    def _keywords(src: RawSourceItem) -> list[str]:
        label = voc_label(src) or {}
        return [str(label.get("theme") or ""), str(label.get("keyword") or "")]

    usable = [s for s in items if len(_clean_text(quote_of(s))) >= QUOTE_MIN_CHARS]
    direct = [s for s in usable if _mentions(_clean_text(quote_of(s)), _keywords(s))]
    pool = direct or usable or items
    return max(pool, key=_published_key)


REPRESENTATIVE_RULE = "상위 반응 키워드마다 키워드가 직접 들어간 발화를 우선해 가장 최근 게시글 1건"
# 각주용 짧은 선정 기준 (PPT 각주 칸이 두 줄 정도)
REPRESENTATIVE_RULE_SHORT = "선정: 상위 키워드별 최근 발화 1건 (키워드 직접 언급 우선)"
