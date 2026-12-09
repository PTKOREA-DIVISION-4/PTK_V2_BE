from __future__ import annotations

from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.font_manager as fm
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, MaxNLocator
import textwrap



def korean_number(value: float) -> str:
    """큰 수를 한국식 단위로 줄인다 (3000000 → 300만, 150000000 → 1.5억). 축 숫자가 길어져 잘리지 않게 쓴다."""
    abs_v = abs(value)

    def _trim(n: float) -> str:
        return f"{n:.1f}".rstrip("0").rstrip(".")

    if abs_v >= 1e12:
        return f"{_trim(value / 1e12)}조"
    if abs_v >= 1e8:
        return f"{_trim(value / 1e8)}억"
    if abs_v >= 1e4:
        return f"{_trim(value / 1e4)}만"
    return f"{value:,.0f}" if abs(value - round(value)) < 0.01 else f"{value:,.1f}"


_KOREAN_FORMATTER = FuncFormatter(lambda v, _pos: korean_number(v))

_UNIT_MULTIPLIERS: tuple[tuple[str, float], ...] = (
    ("십억", 1e9),
    ("천만", 1e7),
    ("백만", 1e6),
    ("십만", 1e5),
    ("조", 1e12),
    ("억", 1e8),
    ("만", 1e4),
    ("천", 1e3),
)


def _normalize_unit_series(values: list[float], unit: str) -> tuple[list[float], str]:
    """'십억 원' 같은 배수 단위가 붙은 시계열을 기본 단위('원') 기준 실수로 환산해 이중 단위('5.8만 십억 원')를 막는다."""
    u = str(unit or "").strip()
    if not u:
        return values, ""
    for prefix, mult in _UNIT_MULTIPLIERS:
        if prefix in u:
            base = u.replace(prefix, "", 1).strip()
            return [v * mult for v in values], base
    return values, u


def _wrap_label(text: str, width: int = 9) -> str:
    """범주 라벨을 자르지 않고 줄바꿈한다 (한글 기준 width 글자)."""
    return "\n".join(textwrap.wrap(str(text), width=width, break_long_words=True)) or str(text)


def _wrap_title(text: str, width: int = 40) -> str:
    return "\n".join(textwrap.wrap(str(text), width=width)) or str(text)


def _register_pretendard_fonts() -> None:
    font_dirs = [
        Path.home() / "Library" / "Fonts",
        Path("/Library/Fonts"),
        Path("/usr/share/fonts"),
    ]
    for base in font_dirs:
        if not base.exists():
            continue
        for ttf in base.glob("Pretendard-*.ttf"):
            try:
                fm.fontManager.addfont(str(ttf))
            except Exception:
                continue


def _configure_korean_font() -> None:
    _register_pretendard_fonts()
    preferred = [
        "Pretendard",
        "AppleGothic",
        "Apple SD Gothic Neo",
        "Malgun Gothic",
        "NanumGothic",
        "Noto Sans CJK KR",
        "Noto Sans KR",
    ]
    available = {f.name for f in fm.fontManager.ttflist}
    for name in preferred:
        if name in available:
            plt.rcParams["font.family"] = name
            break
    plt.rcParams["axes.unicode_minus"] = False


_configure_korean_font()


def build_datalab_trend_chart(
    *,
    series_list: list[Any],
    output_path: Path,
    title: str = "네이버 데이터랩 검색 관심도 추이",
    annotate_peaks: bool = False,
) -> Path | None:
    if not series_list:
        return None
    _configure_korean_font()
    fig, ax = plt.subplots(figsize=(6.4, 3.3), dpi=200)
    # Division 4 monochrome + orange accent palette
    palette = ["#111111", "#E9501F", "#4A4A4A", "#8C8C8C", "#E5E5E5"]

    has_points = False
    x: list[str] = []
    for idx, series in enumerate(series_list[:5]):
        pts = getattr(series, "points_json", None) or []
        if not pts:
            continue
        has_points = True
        x = [
            p["period"][5:] if len(str(p.get("period", ""))) >= 10 else str(p.get("period", ""))
            for p in pts
        ]
        y = [float(p.get("ratio", 0.0)) for p in pts]
        is_own = getattr(series, "owner_type", "") == "OWN"
        color = "#E9501F" if is_own else palette[(idx % (len(palette) - 1)) + 1 if idx > 0 else 2]
        if is_own and idx == 0:
            color = "#111111"
        ax.plot(
            x,
            y,
            label=getattr(series, "group_label", f"Series {idx+1}"),
            color=color,
            linewidth=2.6 if is_own else 1.8,
            marker="o" if len(x) <= 12 else None,
            markersize=4,
        )
        if annotate_peaks and y and (is_own or idx == 0):
            # 자사(또는 첫 시리즈) 피크 시점을 차트 위에 바로 표시 — 별도 피크 표를 대신한다.
            peak_i = max(range(len(y)), key=lambda i: y[i])
            ax.scatter([x[peak_i]], [y[peak_i]], s=36, color=color, zorder=4)
            ax.annotate(
                f"피크 {x[peak_i]} ({y[peak_i]:.0f})",
                xy=(peak_i, y[peak_i]),
                xytext=(0, 8),
                textcoords="offset points",
                ha="center",
                fontsize=8.0,
                fontweight="bold",
                color=color,
            )

    if not has_points:
        plt.close(fig)
        return None

    ax.set_title(title, fontsize=10.5, fontweight="bold", color="#111111", pad=24, loc="left")
    ax.set_ylabel("상대 검색지수 (최대=100)", fontsize=8.5, color="#4A4A4A")
    ax.set_ylim(0, 108)
    ax.grid(axis="y", linestyle="--", alpha=0.35, color="#E5E5E5")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#E5E5E5")
    ax.spines["bottom"].set_color("#E5E5E5")
    if len(x) > 8:
        ax.xaxis.set_major_locator(MaxNLocator(nbins=8))
    ax.tick_params(axis="x", labelsize=7.5, rotation=20, colors="#4A4A4A")
    ax.tick_params(axis="y", labelsize=8, colors="#4A4A4A")
    ax.legend(fontsize=7.8, frameon=False, loc="lower left", bbox_to_anchor=(0.0, 1.01), ncol=3)

    fig.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=200, facecolor="#FFFFFF")
    plt.close(fig)
    return output_path


def build_share_of_search_chart(
    *,
    series_list: list[Any],
    output_path: Path,
    title: str = "경쟁군 검색 점유율 (Share of Search, %)",
    shopping_series: list[Any] | None = None,
) -> Path | None:
    if not series_list:
        return None
    _configure_korean_font()
    search_items = list(series_list[:5])
    labels = [getattr(s, "group_label", "")[:18] for s in search_items]
    search_vals = [float(getattr(s, "share_of_search_pct", 0.0)) for s in search_items]

    # Match Shopping Insight by group_label when available to visualize funnel gap cleanly
    shop_by_label = {
        getattr(s, "group_label", ""): float(getattr(s, "share_of_search_pct", 0.0))
        for s in (shopping_series or [])
    }
    has_shopping = bool(shopping_series) and any(
        getattr(s, "group_label", "") in shop_by_label for s in search_items
    )

    fig, ax = plt.subplots(figsize=(5.6, 3.0), dpi=200)
    y_pos = list(range(len(labels)))

    if has_shopping:
        shop_vals = [shop_by_label.get(getattr(s, "group_label", ""), 0.0) for s in search_items]
        bar_h = 0.34
        bars_s = ax.barh(
            [y - bar_h / 2 for y in y_pos],
            search_vals,
            height=bar_h,
            color="#111111",
            label="통합검색 SoS (%)",
        )
        bars_sh = ax.barh(
            [y + bar_h / 2 for y in y_pos],
            shop_vals,
            height=bar_h,
            color="#E9501F",
            label="쇼핑 클릭 점유율 (%)",
        )
        max_x = max(search_vals + shop_vals + [10.0])
        ax.set_xlim(0, max_x * 1.28)
        for bar, val in zip(bars_s, search_vals):
            ax.text(
                bar.get_width() + 0.8,
                bar.get_y() + bar.get_height() / 2,
                f"{val:.1f}%",
                va="center",
                fontsize=7.6,
                fontweight="bold",
                color="#111111",
            )
        for bar, val in zip(bars_sh, shop_vals):
            ax.text(
                bar.get_width() + 0.8,
                bar.get_y() + bar.get_height() / 2,
                f"{val:.1f}%",
                va="center",
                fontsize=7.6,
                fontweight="bold",
                color="#E9501F",
            )
        ax.legend(fontsize=8.0, frameon=False, loc="lower left", bbox_to_anchor=(0.0, 1.01), ncol=2)
    else:
        colors = [
            "#E9501F" if getattr(s, "owner_type", "") == "OWN" else "#111111"
            for s in search_items
        ]
        bars = ax.barh(y_pos, search_vals, color=colors, height=0.52)
        ax.set_xlim(0, max(search_vals + [10.0]) * 1.25)
        for bar, val in zip(bars, search_vals):
            ax.text(
                bar.get_width() + 1.0,
                bar.get_y() + bar.get_height() / 2,
                f"{val:.1f}%",
                va="center",
                fontsize=8.5,
                fontweight="bold",
                color="#111111",
            )

    ax.set_yticks(y_pos)
    ax.set_yticklabels([_wrap_label(l) for l in labels], fontsize=8.5, color="#111111")
    ax.invert_yaxis()
    ax.set_title(title[:42], fontsize=9.8, fontweight="bold", color="#111111", pad=24 if has_shopping else 10, loc="left")
    ax.set_xlabel("구간 합산 점유율 (%)", fontsize=8, color="#4A4A4A")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#E5E5E5")
    ax.spines["bottom"].set_color("#E5E5E5")
    ax.grid(axis="x", linestyle="--", alpha=0.35, color="#E5E5E5")

    fig.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=200, facecolor="#FFFFFF")
    plt.close(fig)
    return output_path


def build_horizontal_bar_chart(
    *,
    items: list[dict[str, Any]],
    unit: str,
    title: str,
    output_path: Path,
) -> Path | None:
    """Renders crisp Division 4 horizontal bar charts for market sizes, prices, or frequencies."""
    valid = [
        it for it in items
        if isinstance(it, dict) and str(it.get("label") or "").strip() and isinstance(it.get("value"), (int, float))
    ][:7]
    if not valid:
        return None
    _configure_korean_font()
    labels = [str(it["label"])[:20] for it in valid]
    raw_values = [float(it["value"]) for it in valid]
    values, base_unit = _normalize_unit_series(raw_values, unit)
    colors = ["#E9501F" if it.get("highlight") else "#111111" for it in valid]

    fig, ax = plt.subplots(figsize=(5.8, 3.0), dpi=200)
    y_pos = list(range(len(labels)))
    bars = ax.barh(y_pos, values, color=colors, height=0.52)
    ax.set_yticks(y_pos)
    ax.set_yticklabels([_wrap_label(l) for l in labels], fontsize=8.5, color="#111111")
    ax.invert_yaxis()
    max_v = max(values) if values else 1.0
    ax.set_xlim(0, max_v * 1.28)
    ax.xaxis.set_major_formatter(_KOREAN_FORMATTER)
    ax.set_title(_wrap_title(title), fontsize=10, fontweight="bold", color="#111111", pad=8)
    if base_unit:
        ax.set_xlabel(f"단위: {base_unit}", fontsize=8, color="#4A4A4A")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#E5E5E5")
    ax.spines["bottom"].set_color("#E5E5E5")
    ax.grid(axis="x", linestyle="--", alpha=0.35, color="#E5E5E5")

    for bar, val in zip(bars, values):
        fmt_v = korean_number(val)
        suffix = f" {base_unit}" if base_unit and len(base_unit) <= 6 else ""
        ax.text(
            bar.get_width() + (max_v * 0.02),
            bar.get_y() + bar.get_height() / 2,
            f"{fmt_v}{suffix}",
            va="center",
            fontsize=8.2,
            fontweight="bold",
            color="#111111",
        )

    fig.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=200, facecolor="#FFFFFF")
    plt.close(fig)
    return output_path


def build_consumer_sentiment_chart(
    *,
    positive: int,
    negative: int,
    neutral: int,
    output_path: Path,
    brands: list[dict[str, Any]] | None = None,
    channels: list[dict[str, Any]] | None = None,
    title: str = "수집 VOC 감성 비율 (100% 누적)",
) -> Path | None:
    """Render a 100% horizontal stacked bar chart (Positive | Neutral | Negative)."""
    _configure_korean_font()
    rows: list[tuple[str, int, int, int]] = []
    if brands:
        for b in brands[:5]:
            if not isinstance(b, dict):
                continue
            pos = int(b.get("positive") or 0)
            neu = int(b.get("neutral") or 0)
            neg = int(b.get("negative") or 0)
            total = pos + neu + neg
            if total > 0:
                label = str(b.get("brand") or "-")[:12]
                rows.append((label, pos, neu, neg))
    if not rows:
        total_single = int(positive) + int(neutral) + int(negative)
        if total_single <= 0:
            return None
        rows = [("전체", int(positive), int(neutral), int(negative))]

    labels = [r[0] for r in rows]
    pos_pcts: list[float] = []
    neu_pcts: list[float] = []
    neg_pcts: list[float] = []
    for _, pos, neu, neg in rows:
        tot = max(1, pos + neu + neg)
        p_pct = round((pos / tot) * 100.0, 1)
        n_pct = round((neg / tot) * 100.0, 1)
        m_pct = round(max(0.0, 100.0 - p_pct - n_pct), 1)
        pos_pcts.append(p_pct)
        neu_pcts.append(m_pct)
        neg_pcts.append(n_pct)

    channel_rows = [
        c for c in (channels or [])
        if isinstance(c, dict) and str(c.get("label") or "").strip() and int(c.get("value") or 0) > 0
    ][:6]
    fig_h = max(2.2, 1.4 + len(rows) * 0.52)
    if channel_rows:
        fig_h += 0.6 + len(channel_rows) * 0.34
        fig, (ax, ax_ch) = plt.subplots(
            2, 1, figsize=(5.6, fig_h), dpi=200,
            gridspec_kw={"height_ratios": [max(1, len(rows)) * 0.9 + 0.8, len(channel_rows) * 0.6 + 0.4]},
        )
    else:
        fig, ax = plt.subplots(figsize=(5.6, fig_h), dpi=200)
        ax_ch = None
    ax.set_axisbelow(True)
    y_pos = list(range(len(labels)))
    bar_h = 0.48 if len(rows) > 1 else 0.40

    ax.barh(y_pos, pos_pcts, height=bar_h, color="#111111", label="긍정")
    ax.barh(y_pos, neu_pcts, left=pos_pcts, height=bar_h, color="#8C8C8C", label="중립")
    left_neg = [p + n for p, n in zip(pos_pcts, neu_pcts)]
    ax.barh(y_pos, neg_pcts, left=left_neg, height=bar_h, color="#DC2626", label="부정 및 우려")

    for i in range(len(rows)):
        if pos_pcts[i] >= 10.0:
            ax.text(pos_pcts[i] / 2.0, y_pos[i], f"{pos_pcts[i]:.1f}%", ha="center", va="center", color="#FFFFFF", fontsize=8.2, fontweight="bold")
        if neu_pcts[i] >= 10.0:
            ax.text(pos_pcts[i] + neu_pcts[i] / 2.0, y_pos[i], f"{neu_pcts[i]:.1f}%", ha="center", va="center", color="#FFFFFF", fontsize=8.0, fontweight="bold")
        if neg_pcts[i] >= 10.0:
            ax.text(left_neg[i] + neg_pcts[i] / 2.0, y_pos[i], f"{neg_pcts[i]:.1f}%", ha="center", va="center", color="#FFFFFF", fontsize=8.2, fontweight="bold")

    ax.set_yticks(y_pos)
    ax.set_yticklabels([_wrap_label(l) for l in labels], fontsize=9.0, fontweight="bold", color="#111111")
    ax.invert_yaxis()
    ax.set_xlim(0, 100)
    ax.set_xlabel("비중 (%)", fontsize=8.2, color="#4A4A4A")
    ax.set_title(title[:46], fontsize=10.0, fontweight="bold", color="#111111", pad=22, loc="left")
    ax.legend(fontsize=8.2, frameon=False, loc="lower left", bbox_to_anchor=(0.0, 1.01), ncol=3)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#E5E5E5")
    ax.spines["bottom"].set_color("#E5E5E5")
    ax.grid(axis="x", linestyle="--", alpha=0.30, color="#E5E5E5")

    if ax_ch is not None:
        ch_labels = [str(c["label"])[:14] for c in channel_rows]
        ch_vals = [int(c.get("value") or 0) for c in channel_rows]
        ch_y = list(range(len(ch_labels)))
        ch_bars = ax_ch.barh(ch_y, ch_vals, height=0.5, color="#111111")
        ax_ch.set_yticks(ch_y)
        ax_ch.set_yticklabels([_wrap_label(l) for l in ch_labels], fontsize=8.6, color="#111111")
        ax_ch.invert_yaxis()
        ch_max = max(ch_vals + [1])
        ax_ch.set_xlim(0, ch_max * 1.35)
        for bar, c in zip(ch_bars, channel_rows):
            share = c.get("share_pct")
            share_txt = f" ({float(share):.0f}%)" if share is not None else ""
            ax_ch.text(
                bar.get_width() + ch_max * 0.02,
                bar.get_y() + bar.get_height() / 2,
                f"{int(c.get('value') or 0)}건{share_txt}",
                va="center",
                fontsize=8.2,
                fontweight="bold",
                color="#111111",
            )
        ax_ch.set_title("채널별 소비자 발화 수", fontsize=9.5, fontweight="bold", color="#111111", loc="left", pad=6)
        for side in ("top", "right"):
            ax_ch.spines[side].set_visible(False)
        ax_ch.spines["left"].set_color("#E5E5E5")
        ax_ch.spines["bottom"].set_color("#E5E5E5")
        ax_ch.tick_params(axis="x", labelsize=8, colors="#4A4A4A")

    fig.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=200, facecolor="#FFFFFF")
    plt.close(fig)
    return output_path


def build_price_discount_chart(
    *,
    items: list[dict[str, Any]],
    unit: str = "만원",
    title: str = "주요 라인업 정가 vs 할인가 비교",
    output_path: Path,
) -> Path | None:
    """Render a dumbbell chart: list price (grey) ─ sale price (orange) with the discount % at the end.

    정가와 할인가를 선으로 이어 '할인 폭'이 선 길이로 바로 읽히게 한다.
    """
    valid = [
        it for it in items
        if isinstance(it, dict) and str(it.get("label") or "").strip() and float(it.get("list_price") or 0) > 0
    ][:6]
    if not valid:
        return None
    _configure_korean_font()
    labels = [str(it["label"])[:18] for it in valid]
    list_vals = [float(it.get("list_price") or 0) for it in valid]
    sale_vals = [float(it.get("sale_price") or it.get("list_price") or 0) for it in valid]

    fig_h = max(2.4, 1.2 + len(valid) * 0.46)
    fig, ax = plt.subplots(figsize=(5.8, fig_h), dpi=200)
    y_pos = list(range(len(labels)))
    all_vals = [v for v in (list_vals + sale_vals) if v > 0]
    max_v = max(all_vals) if all_vals else 1.0
    min_v = min(all_vals) if all_vals else 0.0

    for y, lp, sp in zip(y_pos, list_vals, sale_vals):
        ax.plot([sp, lp], [y, y], color="#E5E5E5", linewidth=3.2, solid_capstyle="round", zorder=1)
    list_sizes = [115 if abs(lp - sp) <= max_v * 0.005 else 58 for lp, sp in zip(list_vals, sale_vals)]
    sale_sizes = [46 if abs(lp - sp) <= max_v * 0.005 else 58 for lp, sp in zip(list_vals, sale_vals)]
    ax.scatter(list_vals, y_pos, s=list_sizes, color="#8C8C8C", zorder=2, label="공식 정가")
    ax.scatter(sale_vals, y_pos, s=sale_sizes, color="#E9501F", zorder=3, label="실판매/할인가")

    ax.set_xlim(max(0.0, min_v * 0.72), max_v * 1.28)
    ax.xaxis.set_major_formatter(
        FuncFormatter(lambda v, _p: f"{v:,.0f}" if unit == "원" else f"{v:g}")
    )
    for idx in range(len(valid)):
        disc = valid[idx].get("discount_pct")
        if not disc and list_vals[idx] > 0 and sale_vals[idx] < list_vals[idx]:
            disc = (1 - sale_vals[idx] / list_vals[idx]) * 100
        disc_str = f"  -{float(disc):.0f}%" if disc else ""
        val_txt = f"{sale_vals[idx]:,.0f}{unit}" if unit == "원" else f"{sale_vals[idx]:g}{unit}"
        ax.text(
            max(list_vals[idx], sale_vals[idx]) + max_v * 0.03,
            y_pos[idx],
            f"{val_txt}{disc_str}",
            va="center",
            fontsize=8.5,
            fontweight="bold",
            color="#111111",
        )

    ax.set_yticks(y_pos)
    ax.set_yticklabels([_wrap_label(l) for l in labels], fontsize=8.8, color="#111111")
    ax.set_ylim(len(labels) - 0.5, -0.5)
    ax.set_title(_wrap_title(title), fontsize=10, fontweight="bold", color="#111111", pad=24, loc="left")
    ax.set_xlabel(f"단위: {unit}", fontsize=8.5, color="#4A4A4A")
    ax.legend(fontsize=8.0, frameon=False, loc="lower left", bbox_to_anchor=(0.0, 1.01), ncol=2)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color("#E5E5E5")
    ax.tick_params(axis="y", length=0)
    ax.grid(axis="x", linestyle="--", alpha=0.35, color="#E5E5E5")

    fig.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=200, facecolor="#FFFFFF")
    plt.close(fig)
    return output_path


def build_press_monthly_chart(
    *,
    items: list[dict[str, Any]],
    title: str = "월별 언론 보도(News/PR) 추이",
    output_path: Path,
) -> Path | None:
    """Render vertical bar chart for monthly News/PR volume highlighting the peak month."""
    valid = [it for it in items if isinstance(it, dict) and str(it.get("label") or "").strip()]
    if not valid:
        return None
    _configure_korean_font()
    labels = [str(it["label"]) for it in valid]
    vals = [int(it.get("value") or 0) for it in valid]
    peak = max(vals) if vals else 0
    colors = ["#E9501F" if (v == peak and peak > 0) else "#111111" for v in vals]

    fig, ax = plt.subplots(figsize=(5.6, 3.0), dpi=200)
    bars = ax.bar(labels, vals, color=colors, width=0.52)
    ax.set_ylim(0, max(vals + [1]) * 1.32)
    ax.set_title(_wrap_title(title), fontsize=10, fontweight="bold", color="#111111", pad=8)
    ax.set_ylabel("보도 기사 수 (건)", fontsize=8.5, color="#4A4A4A")
    ax.tick_params(axis="x", labelsize=8.2, rotation=15, colors="#111111")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(axis="y", linestyle="--", alpha=0.35, color="#E5E5E5")
    for bar, v in zip(bars, vals):
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + 0.12,
            f"{v}건",
            ha="center",
            va="bottom",
            fontsize=8.5,
            fontweight="bold",
            color="#111111",
        )

    fig.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=200, facecolor="#FFFFFF")
    plt.close(fig)
    return output_path


def build_press_brand_chart(
    *,
    items: list[dict[str, Any]],
    title: str = "브랜드별 언론 보도 기사 건수 비교",
    output_path: Path,
) -> Path | None:
    return build_horizontal_bar_chart(
        items=items,
        unit="건",
        title=title,
        output_path=output_path,
    )


def build_press_brand_topic_chart(
    *,
    rows: list[dict[str, Any]],
    topics: list[str],
    title: str = "브랜드별 언론 보도량 및 주제 구성",
    output_path: Path,
) -> Path | None:
    """Horizontal stacked bar: one bar per brand, segments = press topics (counts)."""
    valid = [
        r for r in rows
        if isinstance(r, dict) and str(r.get("brand") or "").strip() and sum(int(v or 0) for v in (r.get("counts") or [])) > 0
    ][:5]
    if not valid or not topics:
        return None
    _configure_korean_font()
    topic_list = [str(t)[:12] for t in topics[:5]]
    palette = ["#111111", "#E9501F", "#4A4A4A", "#8C8C8C", "#E5E5E5"]
    labels = [str(r["brand"])[:14] for r in valid]
    counts = [[int(v or 0) for v in (r.get("counts") or [])][: len(topic_list)] for r in valid]
    counts = [c + [0] * (len(topic_list) - len(c)) for c in counts]
    totals = [sum(c) for c in counts]

    fig_h = max(2.4, 1.5 + len(valid) * 0.5)
    fig, ax = plt.subplots(figsize=(5.8, fig_h), dpi=200)
    ax.set_axisbelow(True)
    y_pos = list(range(len(labels)))
    lefts = [0] * len(labels)
    for t_idx, topic in enumerate(topic_list):
        vals = [c[t_idx] for c in counts]
        ax.barh(y_pos, vals, left=lefts, height=0.5, color=palette[t_idx % len(palette)], label=topic)
        for i, v in enumerate(vals):
            if v > 0 and v / max(1, max(totals)) >= 0.08:
                txt_color = "#FFFFFF" if t_idx in (0, 1, 2) else "#111111"
                ax.text(lefts[i] + v / 2, y_pos[i], f"{v}", ha="center", va="center", fontsize=8.0, fontweight="bold", color=txt_color)
        lefts = [lft + v for lft, v in zip(lefts, vals)]
    max_t = max(totals + [1])
    for i, tot in enumerate(totals):
        ax.text(tot + max_t * 0.02, y_pos[i], f"{tot}건", va="center", fontsize=8.5, fontweight="bold", color="#111111")
    ax.set_xlim(0, max_t * 1.2)
    ax.set_yticks(y_pos)
    ax.set_yticklabels([_wrap_label(l) for l in labels], fontsize=8.8, fontweight="bold", color="#111111")
    ax.invert_yaxis()
    ax.set_title(_wrap_title(title), fontsize=10, fontweight="bold", color="#111111", pad=24, loc="left")
    ax.legend(fontsize=7.8, frameon=False, loc="lower left", bbox_to_anchor=(0.0, 1.01), ncol=min(5, len(topic_list)))
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.spines["left"].set_color("#E5E5E5")
    ax.spines["bottom"].set_color("#E5E5E5")
    ax.grid(axis="x", linestyle="--", alpha=0.30, color="#E5E5E5")

    fig.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=200, facecolor="#FFFFFF")
    plt.close(fig)
    return output_path


def build_market_size_series_chart(
    *,
    items: list[dict[str, Any]],
    unit: str,
    title: str = "연도별 시장 규모",
    output_path: Path,
) -> Path | None:
    """Vertical bars for a single same-unit yearly market-size series (latest year highlighted)."""
    valid = [
        it for it in items
        if isinstance(it, dict) and str(it.get("label") or "").strip() and isinstance(it.get("value"), (int, float))
    ][:8]
    if len(valid) < 2:
        return None
    _configure_korean_font()
    labels = [str(it["label"]) for it in valid]
    raw_vals = [float(it["value"]) for it in valid]
    vals, base_unit = _normalize_unit_series(raw_vals, unit)
    colors = ["#E9501F" if (it.get("highlight") or i == len(valid) - 1) else "#111111" for i, it in enumerate(valid)]

    fig, ax = plt.subplots(figsize=(5.8, 3.0), dpi=200)
    bars = ax.bar(labels, vals, color=colors, width=0.52)
    ax.set_ylim(0, max(vals) * 1.25)
    ax.set_title(_wrap_title(title), fontsize=10, fontweight="bold", color="#111111", pad=8, loc="left")
    if base_unit:
        ax.set_ylabel(f"단위: {base_unit}", fontsize=8.5, color="#4A4A4A")
    for bar, v in zip(bars, vals):
        fmt_v = f"{korean_number(v)}{base_unit}" if base_unit and len(base_unit) <= 2 else korean_number(v)
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height(), fmt_v, ha="center", va="bottom", fontsize=8.5, fontweight="bold", color="#111111")
    ax.tick_params(axis="x", labelsize=8.5, colors="#111111")
    ax.yaxis.set_major_formatter(_KOREAN_FORMATTER)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.grid(axis="y", linestyle="--", alpha=0.35, color="#E5E5E5")

    fig.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=200, facecolor="#FFFFFF")
    plt.close(fig)
    return output_path


def build_marketing_heatmap_chart(
    *,
    brands: list[str],
    rows: list[dict[str, Any]],
    title: str = "마케팅 활동 6분류 강도 히트맵 (1~5점)",
    output_path: Path,
) -> Path | None:
    """Render annotated 6xN matrix heatmap in Division 4 Cream/Orange scale."""
    if not brands or not rows:
        return None
    _configure_korean_font()

    axes_labels = [str(r.get("axis") or "")[:14] for r in rows[:6]]
    matrix: list[list[int]] = []
    for r in rows[:6]:
        scores = r.get("scores") or []
        row_vals: list[int] = []
        for idx, b in enumerate(brands):
            matched = next((sc for sc in scores if isinstance(sc, dict) and sc.get("brand") == b), None)
            if matched is None and idx < len(scores) and isinstance(scores[idx], dict):
                matched = scores[idx]
            val = int(matched.get("score", 1)) if isinstance(matched, dict) else 1
            row_vals.append(max(1, min(5, val)))
        matrix.append(row_vals)

    color_map = {
        1: ("#FAFAFA", "#8C8C8C"),
        2: ("#E5E5E5", "#111111"),
        3: ("#F9C8B8", "#111111"),
        4: ("#111111", "#FFFFFF"),
        5: ("#E9501F", "#FFFFFF"),
    }

    fig, ax = plt.subplots(figsize=(5.8, 3.2), dpi=200)
    ax.set_xlim(0, len(brands))
    ax.set_ylim(0, len(axes_labels))
    for r_idx, row_vals in enumerate(matrix):
        y = len(axes_labels) - 1 - r_idx
        for c_idx, val in enumerate(row_vals):
            bg, fg = color_map.get(val, ("#FAFAFA", "#111111"))
            rect = plt.Rectangle((c_idx + 0.05, y + 0.08), 0.90, 0.84, facecolor=bg, edgecolor="#E5E5E5", linewidth=0.8)
            ax.add_patch(rect)
            ax.text(
                c_idx + 0.5,
                y + 0.5,
                f"{val}점",
                ha="center",
                va="center",
                fontsize=9,
                fontweight="bold",
                color=fg,
            )

    ax.set_xticks([i + 0.5 for i in range(len(brands))])
    ax.set_xticklabels([b[:12] for b in brands], fontsize=8.8, fontweight="bold", color="#111111")
    ax.xaxis.tick_top()
    ax.set_yticks([len(axes_labels) - 1 - i + 0.5 for i in range(len(axes_labels))])
    ax.set_yticklabels([_wrap_label(l) for l in axes_labels], fontsize=8.8, fontweight="bold", color="#111111")
    for sp in ax.spines.values():
        sp.set_visible(False)
    ax.tick_params(length=0)
    ax.set_title(_wrap_title(title), fontsize=10, fontweight="bold", color="#111111", pad=20)

    fig.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=200, facecolor="#FFFFFF")
    plt.close(fig)
    return output_path


def build_positioning_map_chart(
    *,
    points: list[dict[str, Any]],
    title: str = "검색 점유율(SoS) × 성장률(%) 2x2 포지셔닝 맵",
    output_path: Path,
) -> Path | None:
    """Render a 2x2 strategic quadrant scatter plot with non-overlapping brand labels."""
    valid = [p for p in points if isinstance(p, dict) and str(p.get("label") or "").strip()]
    if len(valid) < 2:
        return None
    _configure_korean_font()
    sos_vals = [float(p.get("sos") or 0.0) for p in valid]
    growth_vals = [float(p.get("growth") or 0.0) for p in valid]

    mid_x = sum(sos_vals) / len(sos_vals)
    mid_y = 0.0
    max_x = max(sos_vals + [10.0]) * 1.25
    min_y = min(growth_vals + [-10.0]) - 8.0
    max_y = max(growth_vals + [10.0]) + 10.0

    fig, ax = plt.subplots(figsize=(5.8, 3.3), dpi=200)
    ax.axvline(mid_x, color="#E5E5E5", linestyle="--", linewidth=1.1, zorder=1)
    ax.axhline(mid_y, color="#E5E5E5", linestyle="--", linewidth=1.1, zorder=1)

    placed_boxes: list[tuple[float, float]] = []
    x_span = max(1e-6, max_x)
    y_span = max(1e-6, max_y - min_y)
    norm_pts = [(float(pt.get("sos") or 0.0) / x_span, (float(pt.get("growth") or 0.0) - min_y) / y_span) for pt in valid]
    # (dx_pt, dy_pt, ha, va) candidates ordered from cleanest to furthest offset
    candidates: tuple[tuple[float, float, str, str], ...] = (
        (0, 9, "center", "bottom"),
        (0, -11, "center", "top"),
        (10, 6, "left", "bottom"),
        (-10, 6, "right", "bottom"),
        (10, -8, "left", "top"),
        (-10, -8, "right", "top"),
        (0, 18, "center", "bottom"),
        (0, -20, "center", "top"),
        (16, 12, "left", "bottom"),
        (-16, -14, "right", "top"),
    )

    for idx, p in enumerate(valid):
        x = float(p.get("sos") or 0.0)
        y = float(p.get("growth") or 0.0)
        is_own = bool(p.get("is_own", False))
        lbl = str(p.get("label") or "")[:16]
        ax.scatter(
            [x],
            [y],
            s=170 if is_own else 105,
            color="#E9501F" if is_own else "#111111",
            alpha=0.92,
            edgecolors="#FFFFFF",
            linewidth=1.5,
            zorder=4 if is_own else 3,
            label="자사" if is_own else ("경쟁사" if idx == 1 else None),
        )
        nx, ny = norm_pts[idx]
        best_cand = candidates[0]
        best_score = -1.0
        for dx, dy, ha, va in candidates:
            # Approximate normalized label center (~420pt wide, ~240pt tall figure)
            lx = nx + (dx + (18 if ha == "left" else (-18 if ha == "right" else 0))) / 360.0
            ly = ny + dy / 200.0
            if lx < 0.05 or lx > 0.95 or ly < 0.06 or ly > 0.94:
                continue
            min_dist = min(
                [
                    ((lx - px) ** 2 + (ly - py) ** 2) ** 0.5
                    for j, (px, py) in enumerate(norm_pts)
                    if j != idx
                ]
                + [
                    ((lx - bx) ** 2 + (ly - by) ** 2) ** 0.5
                    for bx, by in placed_boxes
                ]
                or [1.0]
            )
            if min_dist > best_score:
                best_score = min_dist
                best_cand = (dx, dy, ha, va)
        dx, dy, ha, va = best_cand
        placed_boxes.append(
            (
                nx + (dx + (18 if ha == "left" else (-18 if ha == "right" else 0))) / 360.0,
                ny + dy / 200.0,
            )
        )
        ax.annotate(
            f"{lbl} ({x:.1f}%)",
            (x, y),
            xytext=(dx, dy),
            textcoords="offset points",
            ha=ha,
            va=va,
            fontsize=8.0,
            fontweight="bold" if is_own else "normal",
            color="#E9501F" if is_own else "#111111",
            arrowprops={"arrowstyle": "-", "color": "#C4C4C4", "lw": 0.6} if abs(dx) >= 14 or abs(dy) >= 16 else None,
        )

    ax.set_xlim(0, max_x)
    ax.set_ylim(min_y, max_y)
    ax.text(max_x * 0.97, max_y - 2.0, "고점유, 성장 우위", ha="right", va="top", fontsize=7.5, color="#111111", fontweight="bold")
    ax.text(max_x * 0.03, min_y + 2.0, "저점유, 정체 구간", ha="left", va="bottom", fontsize=7.5, color="#8C8C8C")
    ax.set_title(title[:46], fontsize=9.8, fontweight="bold", color="#111111", pad=22, loc="left")
    ax.set_xlabel("검색 점유율 (%)", fontsize=8.2, color="#4A4A4A")
    ax.set_ylabel("전기 대비 증감률 (%)", fontsize=8.2, color="#4A4A4A")
    ax.legend(fontsize=8.0, frameon=False, loc="lower left", bbox_to_anchor=(0.0, 1.01), ncol=2)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#E5E5E5")
    ax.spines["bottom"].set_color("#E5E5E5")
    ax.grid(linestyle=":", alpha=0.35, color="#E5E5E5")

    fig.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=200, facecolor="#FFFFFF")
    plt.close(fig)
    return output_path


def build_decoupling_dual_chart(
    *,
    decoupling: dict[str, Any],
    output_path: Path,
) -> Path | None:
    """Render 1x2 side-by-side Macro Demand vs Own Brand divergence subplots."""
    macro_pts = [p for p in (decoupling.get("macro_points") or []) if isinstance(p, dict)]
    own_pts = [p for p in (decoupling.get("own_points") or []) if isinstance(p, dict)]
    if len(macro_pts) < 2 or len(own_pts) < 2:
        return None
    _configure_korean_font()

    macro_lbl = str(decoupling.get("macro_label") or "카테고리 수요")[:18]
    own_lbl = str(decoupling.get("own_label") or "자사 추이")[:18]
    macro_g = float(decoupling.get("macro_growth_pct") or 0.0)
    own_g = float(decoupling.get("own_growth_pct") or 0.0)
    gap_pct = float(decoupling.get("gap_pct") or 0.0)

    fig, axes = plt.subplots(1, 2, figsize=(6.4, 3.3), dpi=200)
    panels = [
        (axes[0], macro_pts, f"{macro_lbl} ({macro_g:+.1f}%)", "#111111" if macro_g >= 0 else "#4A4A4A"),
        (axes[1], own_pts, f"{own_lbl} ({own_g:+.1f}%)", "#DC2626" if own_g < 0 else "#E9501F"),
    ]
    for ax, pts, subtitle, color in panels:
        xs = [str(p.get("period") or "")[-5:] for p in pts]
        ys = [float(p.get("ratio") or 0.0) for p in pts]
        ax.plot(xs, ys, color=color, linewidth=2.2, marker="o", markersize=3.5)
        ax.fill_between(range(len(xs)), ys, color=color, alpha=0.10)
        step = max(1, len(xs) // 4)
        ax.set_xticks([i for i in range(0, len(xs), step)])
        ax.set_xticklabels([xs[i] for i in range(0, len(xs), step)], fontsize=7.5, color="#4A4A4A")
        ax.set_ylim(0, max(ys + [20.0]) * 1.18)
        ax.set_title(subtitle, fontsize=9.0, fontweight="bold", color=color, loc="left", pad=8)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_color("#E5E5E5")
        ax.spines["bottom"].set_color("#E5E5E5")
        ax.grid(axis="y", linestyle="--", alpha=0.35, color="#E5E5E5")
        ax.tick_params(axis="y", labelsize=7.5, colors="#4A4A4A")
        ax.yaxis.set_major_formatter(_KOREAN_FORMATTER)

    fig.suptitle(
        f"시장 수요 vs 자사 흐름 비교 (격차 {gap_pct:+.1f}%p)",
        fontsize=10.0,
        fontweight="bold",
        color="#111111",
        y=0.98,
    )
    fig.tight_layout(rect=(0.0, 0.0, 1.0, 0.92))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=200, facecolor="#FFFFFF")
    plt.close(fig)
    return output_path
