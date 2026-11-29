from __future__ import annotations

from datetime import date
from typing import Any

from app.models.collection import DataLabSeries


class DataLabMetricsService:
    """Computes transparent search volume sums, Share of Search (%), growth rate, and peaks.

    Strictly avoids opaque/arbitrary scoring; every metric embeds its exact calculation basis.
    """

    @staticmethod
    def compute_series_metrics(
        *,
        project_id: str,
        metric_type: str,
        raw_results: list[dict[str, Any]],
        owner_type_by_label: dict[str, str],
        period_start: date,
        period_end: date,
        time_unit: str = "week",
        is_anchor_normalized: bool = False,
    ) -> list[DataLabSeries]:
        if not raw_results:
            return []

        per_series_sums: list[tuple[dict[str, Any], list[dict[str, Any]], float]] = []
        total_sum = 0.0

        for entry in raw_results:
            points = [
                {
                    "period": str(pt.get("period", "")),
                    "ratio": round(float(pt.get("ratio", 0.0)), 4),
                }
                for pt in (entry.get("data") or [])
                if isinstance(pt, dict)
            ]
            s_sum = round(sum(pt["ratio"] for pt in points), 4)
            total_sum += s_sum
            per_series_sums.append((entry, points, s_sum))

        denom = total_sum if total_sum > 0 else 1.0
        anchor_note = (
            " (5개 초과 비교군으로 자사 기준 Anchor 비례 환산 적용)"
            if is_anchor_normalized
            else ""
        )
        basis_label = (
            "검색량 상대지수(최댓값=100) 구간 합산 점유율"
            if metric_type == "SEARCH_TREND"
            else "쇼핑 클릭 상대지수(최댓값=100) 구간 합산 점유율"
        )
        methodology = (
            f"출처: 네이버 데이터랩 | 기간: {period_start.isoformat()}~{period_end.isoformat()} ({time_unit}) | "
            f"기준: {basis_label}{anchor_note}"
        )

        entities: list[DataLabSeries] = []
        # Compute share percentages and normalize last element if rounding drifts slightly from 100.0
        raw_shares = [
            round((s_sum / denom) * 100.0, 2) if total_sum > 0 else 0.0
            for _, _, s_sum in per_series_sums
        ]
        if total_sum > 0 and raw_shares:
            diff = round(100.0 - sum(raw_shares), 2)
            raw_shares[0] = round(raw_shares[0] + diff, 2)

        for idx, (entry, points, s_sum) in enumerate(per_series_sums):
            label = str(entry.get("title") or entry.get("groupName") or f"Group {idx+1}")
            owner_type = owner_type_by_label.get(label, "COMPETITOR")

            # Growth rate: second half average vs first half average
            growth_rate = 0.0
            if len(points) >= 2:
                mid = len(points) // 2
                first_half = [p["ratio"] for p in points[:mid]]
                second_half = [p["ratio"] for p in points[mid:]]
                first_avg = sum(first_half) / max(1, len(first_half))
                second_avg = sum(second_half) / max(1, len(second_half))
                if first_avg > 0:
                    growth_rate = round(((second_avg - first_avg) / first_avg) * 100.0, 2)

            peak_pt = max(points, key=lambda p: p["ratio"], default=None)
            entities.append(
                DataLabSeries(
                    project_id=project_id,
                    metric_type=metric_type,
                    group_label=label,
                    owner_type=owner_type,
                    period_start=period_start,
                    period_end=period_end,
                    time_unit=time_unit,
                    points_json=points,
                    cumulative_index_sum=round(s_sum, 2),
                    share_of_search_pct=raw_shares[idx],
                    growth_rate_pct=growth_rate,
                    peak_date=peak_pt["period"] if peak_pt else None,
                    peak_value=round(peak_pt["ratio"], 2) if peak_pt else 0.0,
                    methodology_note=methodology,
                )
            )
        return entities

    @staticmethod
    def detect_macro_own_decoupling(datalab_series: list[DataLabSeries]) -> dict[str, Any]:
        """Detect divergence between category/macro demand direction and own-brand momentum."""
        pool = [s for s in datalab_series if s.metric_type == "SEARCH_TREND"]
        if not pool:
            pool = [s for s in datalab_series if s.metric_type == "SHOPPING_INSIGHT"]

        own_series = next((s for s in pool if s.owner_type == "OWN"), None)
        macro_series = next((s for s in pool if s.owner_type == "INDUSTRY"), None)
        non_own = [s for s in pool if s.owner_type != "OWN"]

        if own_series is None or (macro_series is None and not non_own):
            return {
                "is_decoupled": False,
                "macro_label": "카테고리 평균",
                "macro_growth_pct": 0.0,
                "own_label": own_series.group_label if own_series else "자사",
                "own_growth_pct": round(float(own_series.growth_rate_pct), 1) if own_series else 0.0,
                "gap_pct": 0.0,
                "macro_points": [],
                "own_points": list(own_series.points_json or []) if own_series else [],
                "headline_hint": "거시 수요와 자사 검색 추이의 비교 표본 부족",
            }

        if macro_series is not None:
            macro_label = macro_series.group_label
            macro_growth_pct = round(float(macro_series.growth_rate_pct or 0.0), 1)
            macro_points = [
                {"period": str(pt.get("period", "")), "ratio": round(float(pt.get("ratio", 0.0)), 2)}
                for pt in (macro_series.points_json or [])
                if isinstance(pt, dict)
            ]
        else:
            macro_label = "카테고리 전체 평균"
            macro_growth_pct = round(
                sum(float(s.growth_rate_pct or 0.0) for s in non_own) / len(non_own), 1
            )
            by_period: dict[str, list[float]] = {}
            for s in non_own:
                for pt in (s.points_json or []):
                    if isinstance(pt, dict) and pt.get("period"):
                        by_period.setdefault(str(pt["period"]), []).append(float(pt.get("ratio", 0.0)))
            macro_points = [
                {"period": p, "ratio": round(sum(vals) / len(vals), 2)}
                for p, vals in sorted(by_period.items(), key=lambda x: x[0])
            ]

        own_growth_pct = round(float(own_series.growth_rate_pct or 0.0), 1)
        gap_pct = round(own_growth_pct - macro_growth_pct, 1)
        is_decoupled = bool(
            (macro_growth_pct > 2.0 and own_growth_pct < -2.0)
            or (macro_growth_pct < -2.0 and own_growth_pct > 2.0)
            or abs(gap_pct) >= 12.0
        )

        own_points = [
            {"period": str(pt.get("period", "")), "ratio": round(float(pt.get("ratio", 0.0)), 2)}
            for pt in (own_series.points_json or [])
            if isinstance(pt, dict)
        ]

        if is_decoupled and gap_pct < 0:
            headline_hint = (
                f"거시 수요({macro_label} {macro_growth_pct:+.1f}%) 대비 자사({own_growth_pct:+.1f}%) "
                f"역행 디커플링({gap_pct:+.1f}%p) 발생 — 시장 확대 수혜 이탈 점검 필요"
            )
        elif is_decoupled and gap_pct > 0:
            headline_hint = (
                f"거시 정체·하락({macro_label} {macro_growth_pct:+.1f}%) 속 자사({own_growth_pct:+.1f}%) "
                f"역주행 성장({gap_pct:+.1f}%p) 기록"
            )
        else:
            headline_hint = (
                f"{macro_label}({macro_growth_pct:+.1f}%)와 자사({own_growth_pct:+.1f}%) "
                f"동조 흐름(격차 {gap_pct:+.1f}%p)"
            )

        return {
            "is_decoupled": is_decoupled,
            "macro_label": macro_label,
            "macro_growth_pct": macro_growth_pct,
            "own_label": own_series.group_label,
            "own_growth_pct": own_growth_pct,
            "gap_pct": gap_pct,
            "macro_points": macro_points,
            "own_points": own_points,
            "headline_hint": headline_hint,
        }
