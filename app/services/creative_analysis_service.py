"""SNS 콘텐츠 크리에이티브 5기준 분석과 시즌·밈 우수 사례 리서치 (#146).

- 장표에 나가는 게시물(누적 TOP·급성장·키워드 발굴)의 썸네일·캡션·지표를 10건씩 묶어 Claude 가 1~5점 + 근거로 평가한다.
- 한 번 평가한 게시물은 주소 기준으로 다시 평가하지 않는다.
- 시즌·문화 맥락·밈 활용 우수 사례는 Perplexity 리서치 4건으로 모으고, Claude 종합 1회로 공통 패턴·사례 표를 만든다.
"""

from __future__ import annotations

import base64
import io
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.models.collection import SnsTopPost
from app.models.project import Project

CREATIVE_CRITERIA: list[tuple[str, str]] = [
    ("visual", "비주얼·연출"),
    ("storytelling", "기획·스토리텔링"),
    ("season_context", "시즌·문화 맥락"),
    ("meme_trend", "밈·트렌드 활용"),
    ("engagement", "참여·확산 유도"),
]
CREATIVE_CRITERIA_KEYS = [k for k, _ in CREATIVE_CRITERIA]
CREATIVE_LABELS = dict(CREATIVE_CRITERIA)

CREATIVE_BATCH_SIZE = 10
CREATIVE_MAX_POSTS = 60
CREATIVE_IMAGE_MAX_PX = 768
CREATIVE_REASON_MAX = 80
KEYWORD_GROUP_LABEL = "키워드 발굴"
SEASON_MEME_CHANNEL = "season_meme_research"
SEASON_MEME_CASE_LIMIT = 5
# 리서치 1건당 종합에 넘기고 저장하는 인용 URL 수 (부록 출처 표가 과하게 늘지 않게)
SEASON_MEME_CITATION_LIMIT = 8

PLATFORM_KO = {
    "INSTAGRAM": "인스타그램",
    "YOUTUBE": "유튜브",
    "TIKTOK": "틱톡",
    "X": "X",
    "FACEBOOK": "페이스북",
}

CREATIVE_SYSTEM_PROMPT = (
    "너는 글로벌 브랜드 SNS 콘텐츠를 평가하는 크리에이티브 디렉터다. "
    "게시물마다 제공된 썸네일 이미지·캡션·지표만 보고 5개 기준을 1~5점으로 평가한다. "
    "기준: visual(비주얼 완성도·연출 방식), storytelling(기획·스토리텔링 — 도입·전개·메시지), "
    "season_context(시즌·이벤트·문화적 맥락 활용), meme_trend(밈·트렌드 포맷 활용), "
    "engagement(참여·확산 유도 — 챌린지·질문·UGC·공유 유도 장치). "
    "점수: 1 없음·미흡, 2 약함, 3 보통, 4 우수, 5 탁월. 해당 요소가 보이지 않으면 1점이다. "
    "reason 은 이미지·캡션에서 실제로 보이는 근거를 한국어 명사 종결 한 줄(40자 이내)로 쓴다. 추측·과장 금지. "
    "summary 는 게시물 크리에이티브 핵심을 한국어 명사 종결 한 줄(40자 이내)로 쓴다. "
    'JSON 만 반환: {"posts": [{"index": 번호, "scores": {"visual": {"score": 1~5, "reason": "..."}, ...}, "summary": "..."}]}'
)

SYNTHESIS_SYSTEM_PROMPT = (
    "너는 한국 광고대행사의 전략 플래너다. 주어진 크리에이티브 점수 집계와 리서치 원문만 근거로 쓴다. "
    "숫자·사례·성과를 지어내지 않는다. 모든 문장은 한국어 명사 종결로 쓴다. JSON 만 반환한다."
)


@dataclass(frozen=True)
class ResearchQuery:
    title: str
    prompt: str


def group_label(post: SnsTopPost, brand_name: str) -> str:
    """집계 묶음 — 자사(협업 포함)는 자사 브랜드명, 경쟁사는 브랜드명, 키워드 발굴은 '키워드 발굴'."""
    if post.rank_kind == "KEYWORD" or post.owner_type == "INDUSTRY":
        return KEYWORD_GROUP_LABEL
    if post.owner_type == "OWN":
        return brand_name
    return post.brand_label


def select_posts_for_analysis(posts: list[SnsTopPost], limit: int = CREATIVE_MAX_POSTS) -> list[SnsTopPost]:
    """장표에 나가는 게시물을 주소 기준 중복 없이 고른다 — 키워드 발굴·급성장 먼저, 그다음 누적 TOP 순위 순."""
    kind_order = {"KEYWORD": 0, "BREAKOUT": 1}
    ordered = sorted(posts, key=lambda p: (kind_order.get(p.rank_kind or "TOP", 2), p.rank_order))
    seen: set[str] = set()
    out: list[SnsTopPost] = []
    for p in ordered:
        url = (p.post_url or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        out.append(p)
        if len(out) >= limit:
            break
    return out


def encode_thumbnail(path: str | None, max_px: int = CREATIVE_IMAGE_MAX_PX) -> dict[str, Any] | None:
    """썸네일을 긴 변 max_px 로 줄인 JPEG base64 이미지 블록. 파일이 없거나 열 수 없으면 None."""
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    try:
        from PIL import Image

        with Image.open(p) as img:
            img = img.convert("RGB")
            img.thumbnail((max_px, max_px))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=80)
    except Exception:
        return None
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode()},
    }


def _post_text(idx: int, post: SnsTopPost, group: str) -> str:
    caption = " ".join(str(post.caption or "").split())[:400] or "(캡션 없음)"
    metrics = f"조회 {post.views:,} · 좋아요 {post.likes:,} · 댓글 {post.comments:,}"
    if post.shares:
        metrics += f" · 공유 {post.shares:,}"
    published = post.published_at.strftime("%Y-%m-%d") if post.published_at else "-"
    return (
        f"[게시물 {idx}] {PLATFORM_KO.get((post.platform or '').upper(), post.platform)} · {group} · 게시 {published}\n"
        f"지표: {metrics}\n캡션: {caption}"
    )


def build_batch_content(
    batch: list[tuple[SnsTopPost, str, dict[str, Any] | None]],
) -> list[dict[str, Any]]:
    """(게시물, 묶음 이름, 이미지 블록) 목록 → Claude user 메시지 블록 (게시물마다 설명 → 썸네일 순)."""
    blocks: list[dict[str, Any]] = [
        {"type": "text", "text": f"아래 게시물 {len(batch)}건을 평가하라. index 는 [게시물 N] 번호와 같게 쓴다."}
    ]
    for idx, (post, group, image) in enumerate(batch, start=1):
        text = _post_text(idx, post, group)
        if image is None:
            text += "\n(썸네일 없음 — 캡션·지표만으로 평가)"
        blocks.append({"type": "text", "text": text})
        if image is not None:
            blocks.append(image)
    return blocks


def _clean_line(value: Any, limit: int = CREATIVE_REASON_MAX) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def parse_batch_result(raw: dict[str, Any], batch_size: int) -> dict[int, dict[str, Any]]:
    """Claude 응답 → {index: {"scores": {...}, "summary": str}}. 5기준이 다 있는 게시물만 남긴다."""
    out: dict[int, dict[str, Any]] = {}
    for entry in raw.get("posts") or []:
        if not isinstance(entry, dict):
            continue
        try:
            idx = int(entry.get("index"))
        except (TypeError, ValueError):
            continue
        if idx < 1 or idx > batch_size:
            continue
        raw_scores = entry.get("scores") if isinstance(entry.get("scores"), dict) else {}
        scores: dict[str, dict[str, Any]] = {}
        for key in CREATIVE_CRITERIA_KEYS:
            cell = raw_scores.get(key)
            if not isinstance(cell, dict):
                break
            try:
                score = max(1, min(5, int(round(float(cell.get("score"))))))
            except (TypeError, ValueError):
                break
            scores[key] = {"score": score, "reason": _clean_line(cell.get("reason"))}
        if len(scores) != len(CREATIVE_CRITERIA_KEYS):
            continue
        out[idx] = {"scores": scores, "summary": _clean_line(entry.get("summary"))}
    return out


def build_season_meme_queries(project: Project) -> list[ResearchQuery]:
    """시즌·문화 맥락·밈 활용 우수 사례 리서치 4건."""
    category = (project.product_category or project.industry_category or "").strip() or project.industry_category
    industry = project.industry_category
    target = (getattr(project, "target_audience", None) or "").strip() or "핵심 타깃 소비자"
    months = ""
    if project.period_start and project.period_end:
        months = f"{project.period_start.month}월~{project.period_end.month}월"
    fmt = (
        " 사례마다 브랜드, 캠페인명, 집행 시기, 활용한 시즌·문화 맥락 또는 밈, 실행 방식(채널·포맷), "
        "공개된 성과 수치(조회·참여·판매 등 출처에 있는 것만)를 정리하고 출처를 인용하라. 수치를 추정하지 마라."
    )
    return [
        ResearchQuery(
            title=f"{category} 시즌·문화 맥락 활용 글로벌 SNS 캠페인 사례",
            prompt=(
                f"최근 1~2년 {industry}·{category} 및 유사 카테고리 글로벌 브랜드가 {months or '연중'} 시즌"
                "(명절·연말·스포츠 이벤트·문화 기념일 등)의 문화적 맥락을 활용해 화제가 된 SNS 캠페인 사례 3~5개. "
                "단순 시즌 인사 콘텐츠는 제외하고 문화적 맥락을 재해석해 차별화한 사례 중심." + fmt
            ),
        ),
        ResearchQuery(
            title=f"{category} 밈·트렌드 활용 브랜드 콘텐츠 사례",
            prompt=(
                f"최근 1년 {industry}·{category} 브랜드가 틱톡·인스타그램·X 등에서 유행한 밈이나 트렌드 포맷"
                "(트렌드 재킹, 챌린지, 밈 패러디 등)을 활용해 확산된 콘텐츠 사례 3~5개. "
                "밈의 원래 맥락과 브랜드가 그것을 어떻게 변형했는지 포함." + fmt
            ),
        ),
        ResearchQuery(
            title=f"국내 {category} 시즌·밈 마케팅 우수 사례",
            prompt=(
                f"최근 1년 국내 {industry}·{category} 브랜드의 시즌 이벤트·밈 활용 SNS 마케팅 우수 사례 3~5개. "
                "한국 소비자 문화(유행어·밈·시즌 이슈)를 활용한 방식 중심." + fmt
            ),
        ),
        ResearchQuery(
            title=f"{target} 대상 참여·확산형 콘텐츠 사례",
            prompt=(
                f"최근 1년 {target}을 겨냥한 {industry}·유사 카테고리 브랜드의 참여·확산형 SNS 콘텐츠"
                "(UGC 챌린지, 참여형 이벤트, 공유 유도 포맷) 우수 사례 3~5개." + fmt
            ),
        ),
    ]


def aggregate_scores(
    posts: list[SnsTopPost],
    analyses: dict[str, Any],
    *,
    brand_name: str,
    thumbnail_by_url: dict[str, str] | None = None,
) -> dict[str, Any]:
    """게시물별 평가 → 묶음(자사·경쟁사별·키워드 발굴) × 기준 평균과 기준별 최고 사례.

    analyses: {post_url: SnsCreativeAnalysis 또는 {"scores", "summary"} dict}
    """
    thumbs = thumbnail_by_url or {}
    groups: list[str] = []
    per_group: dict[str, list[tuple[SnsTopPost, dict[str, Any]]]] = {}
    for p in posts:
        a = analyses.get(p.post_url)
        if a is None:
            continue
        scores = a.get("scores") if isinstance(a, dict) else getattr(a, "scores", None)
        if not isinstance(scores, dict) or not scores:
            continue
        g = group_label(p, brand_name)
        if g not in per_group:
            per_group[g] = []
            groups.append(g)
        per_group[g].append((p, scores))
    # 자사 먼저, 키워드 발굴 마지막
    groups.sort(key=lambda g: (g != brand_name, g == KEYWORD_GROUP_LABEL))

    rows: list[dict[str, Any]] = []
    best: list[dict[str, Any]] = []
    for key, label in CREATIVE_CRITERIA:
        cells: list[dict[str, Any]] = []
        for g in groups:
            items = [(p, s[key]) for p, s in per_group[g] if isinstance(s.get(key), dict)]
            if not items:
                continue
            avg = sum(int(c["score"]) for _, c in items) / len(items)
            top_post, top_cell = max(items, key=lambda it: (int(it[1]["score"]), it[0].views_per_day or 0))
            cells.append(
                {
                    "brand": g,
                    "score": max(1, min(5, int(round(avg)))),
                    "avg": round(avg, 1),
                    "evidence_count": len(items),
                    "evidence": [
                        {
                            "title": _clean_line(top_post.caption, 60) or f"{g} 게시물",
                            "quote": top_cell.get("reason") or "",
                            "channel": PLATFORM_KO.get((top_post.platform or "").upper(), top_post.platform),
                            "source_url": top_post.post_url,
                            "thumbnail_path": thumbs.get(top_post.post_url),
                        }
                    ],
                }
            )
        rows.append({"axis": label, "key": key, "scores": cells})
        everyone = [(p, s[key], g) for g in groups for p, s in per_group[g] if isinstance(s.get(key), dict)]
        if everyone:
            bp, bc, bg = max(everyone, key=lambda it: (int(it[1]["score"]), it[0].views_per_day or 0))
            best.append(
                {
                    "key": key,
                    "label": label,
                    "group": bg,
                    "platform": bp.platform,
                    "post_url": bp.post_url,
                    "caption": _clean_line(bp.caption, 40),
                    "score": int(bc["score"]),
                    "reason": bc.get("reason") or "",
                }
            )
    return {
        "groups": groups,
        "group_counts": {g: len(per_group[g]) for g in groups},
        "rows": rows,
        "best": best,
        "analyzed": sum(len(v) for v in per_group.values()),
    }


def build_synthesis_prompt(
    aggregate: dict[str, Any],
    research: list[dict[str, Any]],
    *,
    brand_name: str,
) -> str:
    """종합 1회 프롬프트 — 점수 집계 + 리서치 원문(인용 URL 포함)."""
    lines = [f"자사 브랜드: {brand_name}", "", "## 크리에이티브 5기준 묶음별 평균 (1~5점)"]
    for row in aggregate.get("rows") or []:
        cells = ", ".join(f"{c['brand']} {c['avg']}" for c in row.get("scores") or [])
        lines.append(f"- {row['axis']}: {cells}")
    lines.append("")
    lines.append("## 기준별 최고 사례")
    for b in aggregate.get("best") or []:
        lines.append(f"- {b['label']}: {b['group']} {b['score']}점 — {b['reason']}")
    lines.append("")
    lines.append("## 시즌·밈 리서치 원문")
    for i, r in enumerate(research, start=1):
        cites = "\n".join(f"  - {u}" for u in (r.get("citations") or [])[:SEASON_MEME_CITATION_LIMIT])
        lines.append(f"### 리서치 {i}. {r.get('title')}\n{str(r.get('content') or '')[:3000]}\n인용 URL:\n{cites}")
    lines.append("")
    lines.append(
        "다음 JSON 을 반환하라:\n"
        '{"headcopy": "자사 대비 경쟁사·키워드 발굴 콘텐츠 크리에이티브 격차 핵심 한 문장(40자 이내)", '
        '"patterns": ["고성과 콘텐츠 공통 크리에이티브 패턴", "자사 크리에이티브 공백(점수 근거)", "자사 적용 방향"] (각 60자 이내), '
        '"cases": [{"brand": "브랜드", "campaign": "캠페인·콘텐츠명(20자 이내)", "season_context": "활용한 시즌·문화 맥락(35자 이내)", '
        '"meme_usage": "밈·트렌드 활용 방식(35자 이내)", "performance": "리서치에 나온 성과 수치(40자 이내), 없으면 공개 수치 없음", '
        '"implication": "자사 적용 시사점(35자 이내)", "source_url": "위 인용 URL 중 하나"}] (최대 5개)}\n'
        "cases 는 리서치 원문에 있는 사례만, source_url 은 반드시 위 인용 URL 목록에서 그대로 고른다."
    )
    return "\n".join(lines)


def _sentence(value: Any, limit: int) -> str:
    """종합 문장 — 장표 공통 정리가 '2.8점·밈' 을 '2.8점 (밈)' 으로 바꾸지 않게 가운뎃점을 쉼표로 바꾼다."""
    return _clean_line(str(value or "").replace("·", ", "), limit)


def sanitize_insight(raw: dict[str, Any], allowed_urls: set[str]) -> dict[str, Any]:
    """종합 응답 정리 — 인용 URL 목록에 없는 출처의 사례는 버린다."""
    patterns = [_sentence(p, 75) for p in (raw.get("patterns") or []) if str(p or "").strip()][:3]
    cases: list[dict[str, str]] = []
    for c in raw.get("cases") or []:
        if not isinstance(c, dict):
            continue
        url = str(c.get("source_url") or "").strip()
        if url not in allowed_urls:
            continue
        brand = _clean_line(c.get("brand"), 40)
        campaign = _clean_line(c.get("campaign"), 30)
        if not brand or not campaign:
            continue
        cases.append(
            {
                "brand": brand,
                "campaign": campaign,
                "season_context": _clean_line(c.get("season_context"), 45),
                "meme_usage": _clean_line(c.get("meme_usage"), 45),
                "performance": _clean_line(c.get("performance"), 50) or "공개 수치 없음",
                "implication": _clean_line(c.get("implication"), 45),
                "source_url": url,
            }
        )
        if len(cases) >= SEASON_MEME_CASE_LIMIT:
            break
    return {
        "headcopy": _sentence(raw.get("headcopy"), 60),
        "patterns": patterns,
        "cases": cases,
    }
