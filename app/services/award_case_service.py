"""광고제 수상작·우수 캠페인 Case Study (#148).

흐름: 후보 리서치 3건 → Claude 사례 선정 1회 → 사례별 심층 리서치 + 케이스 필름 자막 → 사례별 Claude 정리.
11개 세부 분석 항목마다 출처(리서치 인용 번호 또는 케이스 필름)를 붙이고, 출처가 없는 항목은 '공개 자료 없음'으로 둔다.
수상·선정 근거(Why)를 출처로 확인할 수 없는 사례는 버린다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.models.project import Project

AWARD_CASE_CHANNEL = "award_case_research"
AWARD_CASE_LIMIT = 4
AWARD_CITATION_LIMIT = 8
AWARD_ITEM_MAX = 80
AWARD_TRANSCRIPT_MAX = 3000
NO_PUBLIC_DATA = "공개 자료 없음"

# (키, 장표 라벨, 설명) — 회의록 '세부 분석 항목' 순서
AWARD_CASE_ITEMS: list[tuple[str, str, str]] = [
    ("background", "Campaign Background", "캠페인 추진 배경 및 시장 상황"),
    ("objective", "Objective", "캠페인 목적 및 해결 과제"),
    ("insight", "Consumer Insight", "타깃 소비자 인사이트"),
    ("creative_idea", "Creative Idea", "핵심 크리에이티브 아이디어 및 기획 의도"),
    ("storytelling", "Storytelling", "영상 도입부·내용 전개·결말 구성 방식"),
    ("usp", "Unique Selling Point", "제품 및 브랜드 핵심 차별점 소구 방식"),
    ("visual_production", "Visual & Production", "비주얼, 영상 연출, 편집 및 제작 완성도"),
    ("differentiation", "Differentiation", "기존 캠페인 대비 차별화 포인트"),
    ("why", "Why", "수상 및 우수 사례 선정 이유와 객관적 근거"),
    ("performance", "Performance", "캠페인 성과 및 소비자 반응"),
    ("implication", "Implication", "향후 마케팅 및 콘텐츠 기획 업무 적용 시사점"),
]
AWARD_ITEM_KEYS = [k for k, _, _ in AWARD_CASE_ITEMS]
AWARD_ITEM_LABELS = {k: label for k, label, _ in AWARD_CASE_ITEMS}
# 사례 장표 2장 구성: 1장 = 기획(배경~USP), 2장 = 실행·성과(스토리텔링~시사점)
AWARD_PAGE_KEYS: list[list[str]] = [
    ["background", "objective", "insight", "creative_idea", "usp"],
    ["storytelling", "visual_production", "differentiation", "why", "performance", "implication"],
]

_YOUTUBE_RE = re.compile(
    r"https?://(?:www\.|m\.)?(?:youtube\.com/(?:watch\?v=|shorts/)|youtu\.be/)([A-Za-z0-9_-]{11})"
)

SELECTION_SYSTEM_PROMPT = (
    "너는 한국 광고대행사의 전략 플래너다. 주어진 리서치 원문에 실제로 나온 광고제 수상작·우수 캠페인만 고른다. "
    "사례·수상 내역을 지어내지 않는다. JSON 만 반환한다."
)

STRUCTURE_SYSTEM_PROMPT = (
    "너는 한국 광고대행사의 전략 플래너다. 주어진 리서치 원문과 케이스 필름 자막만 근거로 캠페인을 분석한다. "
    "원문에 없는 내용·수치를 지어내지 않는다. 근거가 없는 항목은 text 를 '공개 자료 없음' 으로 둔다. "
    "모든 text 는 한국어 명사 종결 한 문장(60자 이내)으로 쓴다. JSON 만 반환한다."
)


@dataclass(frozen=True)
class AwardQuery:
    title: str
    prompt: str


def _clean(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split()).replace("·", ", ")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def build_discovery_queries(project: Project) -> list[AwardQuery]:
    """후보 수상작 리서치 3건 — 글로벌 크리에이티브 광고제, 효과 광고제, 국내·아시아 광고제."""
    category = (project.product_category or project.industry_category or "").strip() or project.industry_category
    industry = project.industry_category
    target = (getattr(project, "target_audience", None) or "").strip()
    target_txt = f" {target} 대상" if target else ""
    fmt = (
        " 2023년 이후 수상작 위주로 5개를 고르고, 각각 브랜드, 캠페인명, 광고제·연도·부문·수상 등급, "
        "한 줄 요약, 케이스 필름 링크(있으면)를 정리하라. 수상 내역은 출처에 있는 것만 쓰고 출처를 인용하라."
    )
    return [
        AwardQuery(
            title=f"{category} 글로벌 크리에이티브 광고제 수상작",
            prompt=(
                f"{industry}·{category} 및 유사 카테고리 브랜드의{target_txt} 캠페인 중 칸 라이언즈, 원쇼, D&AD, "
                "클리오 등 글로벌 크리에이티브 광고제 수상작." + fmt
            ),
        ),
        AwardQuery(
            title=f"{category} 마케팅 효과 광고제 수상 캠페인",
            prompt=(
                f"{industry}·{category} 및 유사 카테고리 브랜드의{target_txt} 캠페인 중 에피(Effie) 등 "
                "마케팅 효과·성과 중심 광고제 수상작. 성과 수치가 공개된 사례 우선." + fmt
            ),
        ),
        AwardQuery(
            title=f"국내·아시아 {category} 광고제 수상작",
            prompt=(
                f"{industry}·{category} 및 유사 카테고리 브랜드의{target_txt} 캠페인 중 대한민국광고대상, "
                "스파이크스 아시아, 애드페스트 등 국내·아시아 광고제 수상작." + fmt
            ),
        ),
    ]


def build_selection_prompt(project: Project, research: list[dict[str, Any]], limit: int = AWARD_CASE_LIMIT) -> str:
    lines = [
        f"자사: {project.brand_name} {project.product_name} ({project.industry_category})",
        f"타깃: {getattr(project, 'target_audience', None) or '-'}",
        "",
    ]
    for i, r in enumerate(research, start=1):
        cites = "\n".join(f"  - {u}" for u in (r.get("citations") or [])[:AWARD_CITATION_LIMIT])
        lines.append(f"### 리서치 {i}. {r.get('title')}\n{str(r.get('content') or '')[:3500]}\n인용 URL:\n{cites}")
    lines.append(
        f"\n위 리서치에 나온 수상작 중 자사·타깃에 시사점이 큰 캠페인 {limit}개를 서로 다른 브랜드 위주로 골라 JSON 으로 반환하라:\n"
        '{"cases": [{"brand": "브랜드", "campaign": "캠페인명", "award": "광고제·연도·부문·등급", '
        '"relevance": "자사에 주는 시사점 한 줄", "source_url": "수상 내역이 나온 인용 URL(위 목록에서 그대로)"}]}'
    )
    return "\n".join(lines)


def sanitize_selection(raw: dict[str, Any], allowed_urls: set[str], limit: int = AWARD_CASE_LIMIT) -> list[dict[str, str]]:
    """사례 선정 응답 정리 — 수상 출처가 인용 목록에 없거나 브랜드·캠페인이 빈 사례, 중복 사례는 버린다."""
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for c in raw.get("cases") or []:
        if not isinstance(c, dict):
            continue
        url = str(c.get("source_url") or "").strip()
        brand = _clean(c.get("brand"), 40)
        campaign = _clean(c.get("campaign"), 50)
        if url not in allowed_urls or not brand or not campaign:
            continue
        key = (brand.lower(), campaign.lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "brand": brand,
                "campaign": campaign,
                "award": _clean(c.get("award"), 60),
                "relevance": _clean(c.get("relevance"), 80),
                "source_url": url,
            }
        )
        if len(out) >= limit:
            break
    return out


def build_deep_dive_query(case: dict[str, str]) -> AwardQuery:
    items = "; ".join(f"{label}({desc})" for _, label, desc in AWARD_CASE_ITEMS)
    return AwardQuery(
        title=f"{case['brand']} '{case['campaign']}' 수상 캠페인 심층 분석",
        prompt=(
            f"{case['brand']}의 '{case['campaign']}' 캠페인({case.get('award') or '광고제 수상작'})을 다음 항목별로 상세히 조사하라: "
            f"{items}. 심사평·수상 발표·업계 기사·케이스 스터디를 근거로 하고, 성과 수치는 출처에 있는 것만 쓰라. "
            "유튜브 케이스 필름 링크가 있으면 함께 적어라. 모든 내용에 출처를 인용하라."
        ),
    )


def find_case_film_url(content: str, citations: list[str]) -> str | None:
    """심층 리서치 본문·인용에서 유튜브 케이스 필름 주소를 찾는다."""
    for text in [*citations, content or ""]:
        m = _YOUTUBE_RE.search(str(text))
        if m:
            return f"https://www.youtube.com/watch?v={m.group(1)}"
    return None


def youtube_thumbnail_url(video_url: str | None) -> str | None:
    m = _YOUTUBE_RE.search(video_url or "")
    return f"https://i.ytimg.com/vi/{m.group(1)}/hqdefault.jpg" if m else None


def build_structure_prompt(case: dict[str, str], research: dict[str, Any], transcript: str) -> str:
    cites = research.get("citations") or []
    cite_lines = "\n".join(f"[{i}] {u}" for i, u in enumerate(cites, start=1))
    item_lines = "\n".join(f'- "{k}": {label} — {desc}' for k, label, desc in AWARD_CASE_ITEMS)
    film = f"\n## 케이스 필름 자막 (source 는 \"film\")\n{transcript[:AWARD_TRANSCRIPT_MAX]}" if transcript else ""
    return (
        f"## 사례\n브랜드: {case['brand']}\n캠페인: {case['campaign']}\n수상: {case.get('award') or '-'}\n\n"
        f"## 심층 리서치 원문\n{str(research.get('content') or '')[:5000]}\n\n## 인용 목록\n{cite_lines}{film}\n\n"
        f"## 분석 항목\n{item_lines}\n\n"
        "다음 JSON 을 반환하라. source 는 근거가 된 인용 번호(정수) 또는 자막이면 \"film\":\n"
        '{"headline": "이 캠페인의 핵심을 한 문장(40자 이내)", "award": "광고제·연도·부문·등급", '
        '"items": {"background": {"text": "...", "source": 1}, ... 11개 키 모두}}'
    )


def sanitize_case(
    raw: dict[str, Any],
    case: dict[str, str],
    citations: list[str],
    case_film_url: str | None,
) -> dict[str, Any] | None:
    """사례 정리 응답 → 저장용 dict. Why 항목의 출처가 없으면 None (사례 버림)."""
    raw_items = raw.get("items") if isinstance(raw.get("items"), dict) else {}
    items: dict[str, dict[str, Any]] = {}
    for key in AWARD_ITEM_KEYS:
        cell = raw_items.get(key) if isinstance(raw_items.get(key), dict) else {}
        text = _clean(cell.get("text"), AWARD_ITEM_MAX)
        src = cell.get("source")
        url: str | None = None
        if src == "film" and case_film_url:
            url = case_film_url
        else:
            try:
                idx = int(src)
                if 1 <= idx <= len(citations):
                    url = citations[idx - 1]
            except (TypeError, ValueError):
                url = None
        if not text or text == NO_PUBLIC_DATA or url is None:
            items[key] = {"text": NO_PUBLIC_DATA, "source_url": None}
        else:
            items[key] = {"text": text, "source_url": url}
    if items["why"]["source_url"] is None:
        return None
    sources: list[str] = []
    for cell in items.values():
        u = cell["source_url"]
        if u and u not in sources:
            sources.append(u)
    return {
        "brand": case["brand"],
        "campaign": case["campaign"],
        "award": _clean(raw.get("award"), 60) or case.get("award") or "",
        "headline": _clean(raw.get("headline"), 60),
        "items": items,
        "case_film_url": case_film_url,
        "sources": sources,
    }
