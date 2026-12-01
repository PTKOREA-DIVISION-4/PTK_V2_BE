"""Deterministic aggregation service for News/PR coverage metrics."""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

from app.services.press_relevance_service import format_press_date, is_rule_off_topic, press_item_date


def _extract_year_month(raw: Any) -> str | None:
    if not raw:
        return None
    s = str(raw).strip()
    m = re.search(r"(20[2-3][0-9])[./-](\d{1,2})", s)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    return None


PR_BOILERPLATE_SIGNALS = ("밝혔다", "출시한다고", "선보인다", "진행한다", "관계자는", "보도자료")
EDITORIAL_SIGNALS = ("분석", "취재", "르포", "인터뷰", "비교", "트렌드", "현장")


def _tokenize_press_title(title: str) -> set[str]:
    stripped = re.sub(r"\[[^\]]*\]", " ", title or "")
    stripped = re.sub(r"[^0-9A-Za-z가-힣\s]", " ", stripped)
    return {tok.lower() for tok in stripped.split() if len(tok) >= 2}


def cluster_press_releases(
    press_items: list[Any],
    *,
    similarity_threshold: float = 0.45,
) -> dict[str, Any]:
    """Group syndicated press-release reprints into unique issue clusters and score PR quality."""
    if not press_items:
        return {
            "unique_issue_count": 0,
            "syndicated_article_count": 0,
            "pr_release_ratio_pct": 0.0,
            "editorial_ratio_pct": 0.0,
            "top_clusters": [],
        }

    clusters: list[dict[str, Any]] = []
    for item in press_items:
        title = str(getattr(item, "title", "") or "")
        content = str(getattr(item, "content", "") or "")
        meta = getattr(item, "metadata_json", None) or {}
        brand = str(meta.get("brand_name") or "-").strip() or "-"
        tokens = _tokenize_press_title(title)
        norm_title = " ".join(sorted(tokens))

        matched_cluster: dict[str, Any] | None = None
        for cl in clusters:
            cl_tokens = cl["tokens"]
            if norm_title and cl["norm_title"] and (
                norm_title in cl["norm_title"] or cl["norm_title"] in norm_title
            ):
                matched_cluster = cl
                break
            if tokens and cl_tokens:
                union = tokens | cl_tokens
                jaccard = len(tokens & cl_tokens) / max(1, len(union))
                if jaccard >= similarity_threshold:
                    matched_cluster = cl
                    break

        if matched_cluster is None:
            clusters.append(
                {
                    "representative_title": title.strip()[:72],
                    "tokens": set(tokens),
                    "norm_title": norm_title,
                    "brand": brand,
                    "items": [(title, content)],
                }
            )
        else:
            matched_cluster["items"].append((title, content))

    syndicated_article_count = 0
    pr_article_count = 0
    editorial_article_count = 0
    top_clusters: list[dict[str, Any]] = []

    for cl in clusters:
        outlet_count = len(cl["items"])
        blob = " ".join(f"{t} {c}" for t, c in cl["items"])
        is_editorial_hint = any(sig in blob for sig in EDITORIAL_SIGNALS)
        is_pr_hint = any(sig in blob for sig in PR_BOILERPLATE_SIGNALS)
        is_syndicated = bool(outlet_count >= 2 or (is_pr_hint and not is_editorial_hint))

        if outlet_count >= 2:
            syndicated_article_count += outlet_count
        if is_syndicated:
            pr_article_count += outlet_count
        else:
            editorial_article_count += outlet_count

        top_clusters.append(
            {
                "representative_title": cl["representative_title"],
                "outlet_count": outlet_count,
                "brand": cl["brand"],
                "is_syndicated": is_syndicated,
            }
        )

    total = len(press_items)
    top_clusters.sort(key=lambda c: (-c["outlet_count"], c["representative_title"]))
    return {
        "unique_issue_count": len(clusters),
        "syndicated_article_count": syndicated_article_count,
        "pr_release_ratio_pct": round((pr_article_count / total) * 100.0, 1),
        "editorial_ratio_pct": round((editorial_article_count / total) * 100.0, 1),
        "top_clusters": top_clusters[:5],
    }


_NOISE_AWARD_TOKENS = ("수상", "어워드", "대행사", "대상 선정", "소비자만족지수", "올해의 브랜드 대상")


def _is_relevant_press_item(item: Any, brand_names: list[str]) -> bool:
    """Filter out unrelated press articles (e.g. agency award blurbs) that lack brand focus."""
    title = (getattr(item, "title", "") or "").strip()
    content_head = (getattr(item, "content", "") or "")[:240]
    lower_title = title.lower()
    lower_head = f"{title} {content_head}".lower()
    clean_brands = [b.strip().lower() for b in brand_names if b and b.strip()]
    if not clean_brands:
        return True
    if is_rule_off_topic(item, brand_names):
        return False
    in_title = any(b in lower_title for b in clean_brands)
    if any(tok in title for tok in _NOISE_AWARD_TOKENS) and not in_title:
        return False
    if in_title or any(b in lower_head for b in clean_brands):
        return True
    meta = getattr(item, "metadata_json", None) or {}
    meta_brand = str(meta.get("brand_name") or "").strip().lower()
    return bool(meta_brand and meta_brand in clean_brands and not any(tok in title for tok in _NOISE_AWARD_TOKENS))


class PressMetricsService:
    """Computes verified monthly counts, topic mix, and brand shares from collected news sources."""

    @staticmethod
    def summarize_press(
        *,
        sources: list[Any],
        brand_names: list[str],
    ) -> dict[str, Any]:
        press_items = [
            s
            for s in sources
            if getattr(s, "review_status", "PENDING") != "REJECTED"
            and (
                getattr(s, "channel", "") == "news_press"
                or "보도" in (getattr(s, "title", "") or "")
            )
            and _is_relevant_press_item(s, brand_names)
        ]

        monthly: Counter[str] = Counter()
        topics: Counter[str] = Counter()
        by_brand: Counter[str] = Counter({b: 0 for b in brand_names if b})
        brand_topic: dict[str, Counter[str]] = {b: Counter() for b in brand_names if b}
        headline_by_brand: dict[str, list[str]] = {}

        for item in press_items:
            meta = getattr(item, "metadata_json", None) or {}
            title = getattr(item, "title", "") or ""
            content = getattr(item, "content", "") or ""
            blob = f"{title} {content}"

            # Only count month if explicitly parsed from date metadata/article text (never invent fake months)
            ym = _extract_year_month(press_item_date(item)) or _extract_year_month(title)
            if ym:
                monthly[ym] += 1

            topic = str(meta.get("topic_tag") or "").strip()
            if not topic:
                if any(k in blob for k in ("출시", "신제품", "컬렉션", "런칭", "론칭")):
                    topic = "신제품 출시"
                elif any(k in blob for k in ("협업", "콜라보", "모델")):
                    topic = "협업·콜라보"
                elif any(k in blob for k in ("팝업", "플래그십", "스토어", "오픈")):
                    topic = "팝업·체험"
                elif any(k in blob for k in ("매출", "영업이익", "실적", "성장")):
                    topic = "실적·경영"
                else:
                    topic = "일반 보도"
            topics[topic] += 1

            b_name = str(meta.get("brand_name") or "").strip()
            resolved_brand: str | None = b_name if b_name and b_name in by_brand else None
            if resolved_brand is None:
                resolved_brand = next((b for b in brand_names if b and b in blob), None)
            if resolved_brand is not None:
                by_brand[resolved_brand] += 1
                brand_topic[resolved_brand][topic] += 1
                if resolved_brand not in headline_by_brand:
                    headline_by_brand[resolved_brand] = [
                        format_press_date(press_item_date(item)),
                        resolved_brand,
                        topic,
                        title[:60],
                        str(getattr(item, "source_url", "") or ""),
                    ]

        sorted_months = sorted(monthly.items(), key=lambda x: x[0])
        sorted_topics = sorted(topics.items(), key=lambda x: (-x[1], x[0]))
        brand_items = [
            {"label": b, "value": by_brand.get(b, 0), "highlight": idx == 0}
            for idx, b in enumerate(brand_names)
            if b
        ]
        # 최근 보도부터 (보도일을 모르는 기사는 뒤로)
        dated = sorted(press_items, key=lambda it: press_item_date(it) or "", reverse=True)
        sample_rows = [
            [
                format_press_date(press_item_date(it)),
                str((getattr(it, "metadata_json", None) or {}).get("brand_name") or "-"),
                str((getattr(it, "metadata_json", None) or {}).get("topic_tag") or "보도"),
                (getattr(it, "title", "") or "")[:60],
                str(getattr(it, "source_url", "") or ""),
            ]
            for it in dated
        ]
        topic_order = [t for t, _ in sorted_topics]
        brand_topic_matrix = {
            "brands": [b for b in brand_names if b],
            "topics": topic_order,
            "rows": [
                {"brand": b, "counts": [brand_topic[b].get(t, 0) for t in topic_order], "is_own": idx == 0}
                for idx, b in enumerate(b for b in brand_names if b)
            ],
        }
        brand_headline_rows = [headline_by_brand[b] for b in brand_names if b in headline_by_brand]
        clustering = cluster_press_releases(press_items)
        return {
            "total_articles": len(press_items),
            "monthly_items": [{"label": m, "value": c, "highlight": False} for m, c in sorted_months],
            "topic_items": [{"label": t, "value": c, "highlight": i == 0} for i, (t, c) in enumerate(sorted_topics)],
            "brand_items": brand_items,
            "sample_rows": sample_rows,
            "brand_topic_matrix": brand_topic_matrix,
            "brand_headline_rows": brand_headline_rows,
            "unique_issue_count": clustering["unique_issue_count"],
            "syndicated_article_count": clustering["syndicated_article_count"],
            "pr_release_ratio_pct": clustering["pr_release_ratio_pct"],
            "editorial_ratio_pct": clustering["editorial_ratio_pct"],
            "top_clusters": clustering["top_clusters"],
        }
