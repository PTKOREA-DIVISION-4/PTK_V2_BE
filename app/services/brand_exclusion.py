"""분석에서 제외할 브랜드 (#156).

같은 그룹의 이름이 비슷한 계열 브랜드(예: 'A브랜드' 와 'A브랜드 레드')는 단순 부분 문자열 매칭으로는
자사 원문으로 섞여 들어온다. 사용자가 지정한 제외 브랜드를 기준으로 원문을 세 가지로 나눈다.

- 제외 브랜드 언급이 없으면 유지
- 제외 브랜드 표기를 지운 뒤 자사·경쟁사 언급이 남지 않으면 제외 (규칙 판정)
- 자사 언급도 함께 남으면 혼재 → AI 가 '자사 분석 대상 원문인지' 판정
- 경쟁사만 남으면 유지 (경쟁사 분석용)

판정 결과는 원문 metadata_json["brand_exclusion"] 에 제외 브랜드 목록과 함께 저장한다.
목록이 바뀌면 다시 판정하고, 원문 자체는 지우지 않으므로 목록을 비우면 그대로 되돌아온다.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Iterable

from sqlalchemy import inspect as sa_inspect

from app.models.collection import RawSourceItem
from app.models.project import Project

logger = logging.getLogger(__name__)

EXCLUSION_META_KEY = "brand_exclusion"
MAX_EXCLUDED_BRANDS = 6
MAX_BRAND_CHARS = 60
JUDGE_BATCH_SIZE = 50
JUDGE_SNIPPET_MAX = 400

VERDICT_KEEP = "KEEP"
VERDICT_EXCLUDE = "EXCLUDE"

JUDGE_SYSTEM_PROMPT = (
    "너는 브랜드 팩트북의 원문을 검수하는 마케팅 리서처다. "
    "이름이 비슷한 계열 브랜드 원문이 분석 대상 브랜드 원문으로 잘못 섞이지 않게 가려낸다. JSON 만 반환한다."
)


def clean_excluded_brands(values: Iterable[str] | None, brand_name: str | None) -> list[str]:
    """앞뒤 공백 제거, 중복·자사 브랜드명과 같은 항목 제거, 최대 6개."""
    own = _compact(brand_name or "")
    out: list[str] = []
    seen: set[str] = set()
    for raw in values or []:
        name = re.sub(r"\s+", " ", str(raw or "")).strip()[:MAX_BRAND_CHARS]
        key = _compact(name)
        if not key or key == own or key in seen:
            continue
        seen.add(key)
        out.append(name)
        if len(out) >= MAX_EXCLUDED_BRANDS:
            break
    return out


def project_excluded_brands(project: Project) -> list[str]:
    return clean_excluded_brands(getattr(project, "excluded_brands", None) or [], project.brand_name)


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text or "").lower()


def _brand_pattern(name: str) -> re.Pattern[str] | None:
    tokens = [re.escape(t) for t in re.split(r"\s+", name.strip()) if t]
    if not tokens:
        return None
    # 띄어쓰기 유무가 섞여 쓰이므로 토큰 사이 공백은 있어도 없어도 맞춘다
    return re.compile(r"\s*".join(tokens), re.IGNORECASE)


def strip_excluded(text: str, excluded: Iterable[str]) -> str:
    """제외 브랜드 표기를 지운다. 긴 이름부터 지워 'A브랜드 레드 키즈' 같은 확장명도 통째로 지운다."""
    out = text or ""
    for name in sorted({e for e in excluded if e and e.strip()}, key=len, reverse=True):
        pat = _brand_pattern(name)
        if pat is not None:
            out = pat.sub(" ", out)
    return out


def mentions(text: str, name: str) -> bool:
    pat = _brand_pattern(name)
    return bool(pat and pat.search(text or ""))


def _source_text(src: RawSourceItem) -> str:
    return f"{src.title or ''} {src.content or ''} {src.evidence_quote or ''}"


def _competitor_names(project: Project) -> list[str]:
    names = [(c.brand_name or "").strip() for c in (project.competitors or [])]
    names += [str(b).strip() for b in (project.benchmark_brands or []) if str(b).strip()]
    return [n for n in names if n]


def _loaded_keyword_groups(project: Project) -> list[Any]:
    # 비동기 세션에서 지연 로딩을 일으키지 않게, 이미 불러온 경우에만 쓴다
    try:
        if "keyword_groups" in sa_inspect(project).unloaded:
            return []
    except Exception:
        pass
    return list(getattr(project, "keyword_groups", None) or [])


def own_markers(project: Project) -> list[str]:
    """자사 언급으로 볼 표기: 브랜드명·제품명·자사 키워드 그룹.

    브랜드명이 영문('Nike')이고 본문은 한글('나이키')인 경우처럼 브랜드명만으로는 자사 언급을 놓친다.
    그대로 두면 '계열 브랜드만 다룬 글' 로 잘못 빠지므로 제품명·자사 키워드도 함께 본다."""
    markers = [project.brand_name or "", project.product_name or ""]
    for g in _loaded_keyword_groups(project):
        if str(getattr(g, "group_type", "")) == "OWN":
            markers += [str(k) for k in (getattr(g, "keywords", None) or [])]
    seen: set[str] = set()
    out: list[str] = []
    for m in markers:
        key = _compact(m)
        if len(key) >= 2 and key not in seen:
            seen.add(key)
            out.append(m.strip())
    return out


def rule_verdict(project: Project, src: RawSourceItem, excluded: list[str]) -> str | None:
    """규칙으로 정해지면 KEEP/EXCLUDE, 혼재라 AI 판정이 필요하면 None."""
    text = _source_text(src)
    if not any(mentions(text, e) for e in excluded):
        return VERDICT_KEEP
    rest = strip_excluded(text, excluded)
    if any(mentions(rest, m) for m in own_markers(project)):
        return None
    if any(mentions(rest, c) for c in _competitor_names(project)):
        return VERDICT_KEEP
    return VERDICT_EXCLUDE


def exclusion_label(src: RawSourceItem) -> dict[str, Any] | None:
    meta = src.metadata_json if isinstance(src.metadata_json, dict) else {}
    label = meta.get(EXCLUSION_META_KEY)
    return label if isinstance(label, dict) and label.get("verdict") in (VERDICT_KEEP, VERDICT_EXCLUDE) else None


def is_excluded(src: RawSourceItem, excluded: list[str] | None = None) -> bool:
    """저장된 판정이 '제외' 이고, 판정 당시 제외 목록이 지금 목록과 같을 때만 제외로 본다."""
    label = exclusion_label(src)
    if not label or label.get("verdict") != VERDICT_EXCLUDE:
        return False
    if excluded is None:
        return True
    return _snapshot(label.get("excluded")) == _snapshot(excluded)


def _snapshot(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    return sorted(_compact(str(v)) for v in values if str(v).strip())


def _needs_judgement(src: RawSourceItem, excluded: list[str]) -> bool:
    label = exclusion_label(src)
    return label is None or _snapshot(label.get("excluded")) != _snapshot(excluded)


def _set_label(src: RawSourceItem, excluded: list[str], verdict: str, by: str, reason: str = "") -> None:
    meta = dict(src.metadata_json or {}) if isinstance(src.metadata_json, dict) else {}
    meta[EXCLUSION_META_KEY] = {
        "excluded": list(excluded),
        "verdict": verdict,
        "by": by,  # RULE | AI
        **({"reason": reason[:80]} if reason else {}),
    }
    src.metadata_json = meta  # 새 dict 로 바꿔야 JSON 컬럼 변경이 저장된다


def _clear_label(src: RawSourceItem) -> bool:
    meta = src.metadata_json if isinstance(src.metadata_json, dict) else {}
    if EXCLUSION_META_KEY not in meta:
        return False
    meta = dict(meta)
    meta.pop(EXCLUSION_META_KEY, None)
    src.metadata_json = meta
    return True


def build_judge_prompt(project: Project, batch: list[RawSourceItem], excluded: list[str]) -> str:
    items = []
    for s in batch:
        body = re.sub(r"\s+", " ", f"{s.content or ''} {s.evidence_quote or ''}").strip()
        items.append({"id": s.id, "title": (s.title or "")[:120], "text": body[:JUDGE_SNIPPET_MAX]})
    excluded_text = ", ".join(f"'{e}'" for e in excluded)
    return (
        f"분석 대상 브랜드: '{project.brand_name}' (제품: '{project.product_name}')\n"
        f"분석에서 제외할 브랜드(이름이 비슷한 다른 브랜드): {excluded_text}\n\n"
        "아래 게시글은 두 브랜드가 함께 언급된다. 각 게시글이 분석 대상 브랜드 자체에 대한 정보·반응을 담고 있으면 "
        "about_target=true, 주로 제외 브랜드의 제품·매장·캠페인·후기를 다루고 분석 대상 브랜드는 그룹명·비교로만 "
        "스쳐 지나가면 false 로 판정한다.\n"
        f"게시글:\n{json.dumps(items, ensure_ascii=False)}\n\n"
        '반환 형식: {"items":[{"id":"...","about_target":true,"reason":"20자 이내 근거"}]}'
    )


def parse_judgements(res: Any, batch: list[RawSourceItem]) -> dict[str, tuple[str, str]]:
    ids = {s.id for s in batch}
    rows = res.get("items") if isinstance(res, dict) else None
    out: dict[str, tuple[str, str]] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        sid = str(row.get("id") or "")
        flag = row.get("about_target")
        if sid not in ids or not isinstance(flag, bool):
            continue
        out[sid] = (VERDICT_KEEP if flag else VERDICT_EXCLUDE, str(row.get("reason") or "").strip())
    return out


async def apply_brand_exclusion(
    claude: Any, project: Project, sources: list[RawSourceItem]
) -> tuple[list[RawSourceItem], list[RawSourceItem]]:
    """(분석에 쓸 원문, 판정이 바뀌어 저장해야 할 원문) 을 돌려준다.

    제외 목록이 비어 있으면 이전 판정 흔적만 지운다. AI 판정이 실패한 혼재 원문은 유지하고 다음 생성 때 다시 판정한다."""
    excluded = project_excluded_brands(project)
    changed: dict[str, RawSourceItem] = {}
    if not excluded:
        for s in sources:
            if _clear_label(s):
                changed[s.id] = s
        return list(sources), list(changed.values())

    mixed: list[RawSourceItem] = []
    for s in sources:
        if not _needs_judgement(s, excluded):
            continue
        verdict = rule_verdict(project, s, excluded)
        if verdict is None:
            mixed.append(s)
        else:
            _set_label(s, excluded, verdict, "RULE")
            changed[s.id] = s

    if mixed and claude is not None and claude.is_configured():
        batches = [mixed[i : i + JUDGE_BATCH_SIZE] for i in range(0, len(mixed), JUDGE_BATCH_SIZE)]

        async def _judge(batch: list[RawSourceItem]) -> dict[str, tuple[str, str]]:
            try:
                res = await claude.complete_json(
                    system_prompt=JUDGE_SYSTEM_PROMPT,
                    user_prompt=build_judge_prompt(project, batch, excluded),
                    max_tokens=4096,
                )
            except Exception as exc:  # 실패한 묶음은 유지하고 다음 생성 때 다시 판정
                logger.warning("Brand exclusion judgement failed for %d items: %s", len(batch), exc)
                return {}
            return parse_judgements(res, batch)

        by_id = {s.id: s for s in mixed}
        for result in await asyncio.gather(*[_judge(b) for b in batches]):
            for sid, (verdict, reason) in result.items():
                _set_label(by_id[sid], excluded, verdict, "AI", reason)
                changed[sid] = by_id[sid]

    kept = [s for s in sources if not is_excluded(s, excluded)]
    dropped = len(sources) - len(kept)
    if dropped:
        logger.info("Brand exclusion: dropped %d of %d sources for project %s", dropped, len(sources), project.id)
    return kept, list(changed.values())


def filter_excluded_posts(project: Project, posts: list[Any]) -> list[Any]:
    """키워드 발굴 SNS 게시물(자사 계정 밖) 중 제외 브랜드만 다루는 게시물을 뺀다. 규칙 판정만 쓴다."""
    excluded = project_excluded_brands(project)
    if not excluded:
        return posts
    out = []
    for p in posts:
        if getattr(p, "rank_kind", "TOP") == "TOP":
            out.append(p)
            continue
        text = f"{getattr(p, 'brand_label', '') or ''} {getattr(p, 'caption', '') or ''}"
        if any(mentions(text, e) for e in excluded):
            rest = strip_excluded(text, excluded)
            if not any(mentions(rest, m) for m in own_markers(project)):
                continue
        out.append(p)
    return out


def exclusion_prompt_note(project: Project) -> str:
    """Perplexity·Claude 프롬프트에 붙이는 제외 지시. 제외 목록이 없으면 빈 문자열."""
    excluded = project_excluded_brands(project)
    if not excluded:
        return ""
    names = ", ".join(f"'{e}'" for e in excluded)
    return (
        f"\n\n[제외 브랜드] {names} 는 '{project.brand_name}' 와 이름이 비슷하지만 별개 브랜드로 분석 대상이 아니다. "
        "이 브랜드의 제품·매장·캠페인·수치·후기는 포함하지 말고, 섞여 있으면 빼고 서술한다."
    )


def datalab_overlap_note(project: Project) -> str:
    """검색량은 키워드 단위라 자사명을 포함하는 계열 브랜드 검색이 섞일 수 있다. 그럴 때만 각주 문구를 준다."""
    own = _compact(project.brand_name)
    overlapping = [e for e in project_excluded_brands(project) if own and own in _compact(e)]
    if not overlapping:
        return ""
    return f"'{project.brand_name}' 검색량에 계열 브랜드({', '.join(overlapping)}) 검색 포함 가능"


def append_datalab_overlap_note(project: Project, slides: list[Any]) -> int:
    """데이터랩 검색량을 쓰는 장표 각주에 계열 브랜드 검색 포함 가능 문구를 붙인다. 붙인 장표 수를 돌려준다."""
    note = datalab_overlap_note(project)
    if not note:
        return 0
    count = 0
    for slide in slides:
        fn = getattr(slide, "footnote", None) or ""
        has_chart = any(
            str((a or {}).get("asset_type") or "").startswith("DATALAB")
            for a in (getattr(slide, "visual_assets_json", None) or [])
        )
        if not (has_chart or "데이터랩" in fn) or note in fn:
            continue
        slide.footnote = f"{fn} | {note}" if fn else note
        count += 1
    return count
