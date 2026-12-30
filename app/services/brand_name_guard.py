from __future__ import annotations

import re
from typing import Any

from app.models.factbook import SlideDraft
from app.models.project import Project

# Hangul Unicode decomposition tables
_HANGUL_BASE = 0xAC00
_HANGUL_END = 0xD7A3
_CHOSEONG = (
    "ㄱ", "ㄲ", "ㄴ", "ㄷ", "ㄸ", "ㄹ", "ㅁ", "ㅂ", "ㅃ", "ㅅ",
    "ㅆ", "ㅇ", "ㅈ", "ㅉ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ",
)
_JUNGSEONG = (
    "ㅏ", "ㅐ", "ㅑ", "ㅒ", "ㅓ", "ㅔ", "ㅕ", "ㅖ", "ㅗ", "ㅘ",
    "ㅙ", "ㅚ", "ㅛ", "ㅜ", "ㅝ", "ㅞ", "ㅟ", "ㅠ", "ㅡ", "ㅢ", "ㅣ",
)
_JONGSEONG = (
    "", "ㄱ", "ㄲ", "ㄳ", "ㄴ", "ㄵ", "ㄶ", "ㄷ", "ㄹ", "ㄺ",
    "ㄻ", "ㄼ", "ㄽ", "ㄾ", "ㄿ", "ㅀ", "ㅁ", "ㅂ", "ㅄ", "ㅅ",
    "ㅆ", "ㅇ", "ㅈ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ",
)

# Common Korean particles that frequently attach to brand nouns
_PARTICLE_SUFFIXES = (
    "에서는", "으로는", "에게는", "에서도", "으로서", "으로써", "이라는", "라고는",
    "에서", "으로", "에게", "까지", "부터", "처럼", "보다", "마저", "조차", "밖에",
    "에는", "에도", "에만", "과의", "와의", "이나", "이며", "이고", "이다", "라는",
    "은", "는", "이", "가", "을", "를", "의", "에", "로", "와", "과", "도", "만", "별", "측", "사",
)

_TOKEN_RE = re.compile(r"[가-힣A-Za-z0-9]+")


def decompose_hangul(text: str) -> str:
    """Decompose Hangul syllables into Jamo characters for phonetic/typo distance comparison."""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if _HANGUL_BASE <= code <= _HANGUL_END:
            offset = code - _HANGUL_BASE
            cho = offset // 588
            jung = (offset % 588) // 28
            jong = offset % 28
            out.append(_CHOSEONG[cho])
            out.append(_JUNGSEONG[jung])
            if jong:
                out.append(_JONGSEONG[jong])
        else:
            out.append(ch.lower())
    return "".join(out)


def _levenshtein(a: str, b: str, max_dist: int = 3) -> int:
    if a == b:
        return 0
    if abs(len(a) - len(b)) > max_dist:
        return max_dist + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i] + [0] * len(b)
        row_min = i
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
            if curr[j] < row_min:
                row_min = curr[j]
        if row_min > max_dist:
            return max_dist + 1
        prev = curr
    return prev[-1]


def _strip_particle(token: str, target_len: int) -> tuple[str, str]:
    """Split a trailing Korean particle from token if the stem length aligns with target_len."""
    if len(token) <= target_len:
        return token, ""
    for suffix in _PARTICLE_SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= max(2, target_len - 1):
            stem = token[: len(token) - len(suffix)]
            if abs(len(stem) - target_len) <= 1:
                return stem, suffix
    return token, ""


def canonical_brand_list(project: Project) -> list[str]:
    """Return deduplicated canonical brand names (own brand + competitors) ordered longest-first."""
    raw = [project.brand_name, *(c.brand_name for c in project.competitors)]
    seen: set[str] = set()
    out: list[str] = []
    for name in raw:
        cleaned = " ".join((name or "").split()).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def build_brand_whitelist_prompt_block(project: Project) -> str:
    """Prompt instruction block enforcing exact canonical brand spelling."""
    own = project.brand_name.strip()
    comps = [c.brand_name.strip() for c in project.competitors if (c.brand_name or "").strip()]
    comp_text = ", ".join(f"'{c}'" for c in comps) if comps else "없음"
    return (
        "[브랜드명 정확 표기 규칙 — 필수 준수]\n"
        f"- 자사 브랜드 정규 표기: '{own}'\n"
        f"- 경쟁사 브랜드 정규 표기: {comp_text}\n"
        "- 위 브랜드명은 철자·띄어쓰기를 1글자도 바꾸지 말고 그대로만 사용(오타·임의 약칭 금지).\n"
        "- 특정 브랜드의 게시물·사례를 다루는 장표에서는 실제 해당 장표에 포함된 브랜드만 리드 문장과 본문에 언급."
        + _excluded_brand_line(project)
    )


def _excluded_brand_line(project: Project) -> str:
    """분석에서 제외할 브랜드 (#156). 이름이 비슷한 계열 브랜드를 자사로 섞어 쓰지 않게 한다."""
    excluded = [str(e).strip() for e in (getattr(project, "excluded_brands", None) or []) if str(e).strip()]
    if not excluded:
        return ""
    names = ", ".join(f"'{e}'" for e in excluded)
    return (
        f"\n- 분석 제외 브랜드: {names} — '{project.brand_name.strip()}' 와 별개 브랜드. "
        "이 브랜드의 제품·매장·캠페인·후기를 자사 내용으로 쓰지 말고 언급하지 않음."
    )


def normalize_brand_typos(
    text: str | None,
    canonical_brands: list[str],
) -> tuple[str, list[tuple[str, str]]]:
    """Fix near-miss Korean/English brand typos (1-2 Jamo edits or spacing mismatch) against canonical_brands."""
    if not text or not canonical_brands:
        return text or "", []
    if text.startswith(("http://", "https://")):
        return text, []

    brands = sorted(
        [b.strip() for b in canonical_brands if b and b.strip()],
        key=len,
        reverse=True,
    )
    brand_set_lower = {b.lower() for b in brands}
    compact_map = {re.sub(r"\s+", "", b).lower(): b for b in brands if " " in b}
    precomputed = [
        (b, decompose_hangul(re.sub(r"\s+", "", b)), len(re.sub(r"\s+", "", b)))
        for b in brands
        if len(re.sub(r"\s+", "", b)) >= 3
    ]

    result = text
    corrections: list[tuple[str, str]] = []

    # 1) Fix spacing mismatches for multi-word brands (e.g., "내셔널 지오그래픽" vs "내셔널지오그래픽")
    for b in brands:
        compact = re.sub(r"\s+", "", b)
        if len(compact) >= 4:
            # Allow optional single space between characters for Hangul multi-syllable names
            if " " not in b and all(_HANGUL_BASE <= ord(ch) <= _HANGUL_END for ch in b):
                spaced_pattern = re.compile(r"\s?".join(re.escape(ch) for ch in b))
                def _fix_space(m: re.Match[str], target: str = b) -> str:
                    found = m.group(0)
                    if found != target and " " in found:
                        corrections.append((found, target))
                        return target
                    return found
                result = spaced_pattern.sub(_fix_space, result)
            elif " " in b and compact in result:
                result = result.replace(compact, b)
                corrections.append((compact, b))

    # 2) Token-level Jamo typo correction
    def _replace_token(match: re.Match[str]) -> str:
        tok = match.group(0)
        if tok.lower() in brand_set_lower:
            return tok
        if tok.lower() in compact_map:
            target = compact_map[tok.lower()]
            corrections.append((tok, target))
            return target

        best_brand: str | None = None
        best_suffix = ""
        best_dist = 99

        for b, b_jamo, b_len in precomputed:
            stem, suffix = _strip_particle(tok, b_len)
            if stem.lower() in brand_set_lower:
                return tok
            # Guard against short words or very different lengths
            max_len_diff = 0 if b_len <= 4 else 1
            if abs(len(stem) - b_len) > max_len_diff:
                continue
            # Require at least one matching Hangul/Latin character overlap to avoid unrelated words
            if stem[0].lower() != b[0].lower() and stem[-1].lower() != b[-1].lower():
                # Allow first syllable initial consonant typo like 쌤/샘 (same jungseong+jongseong)
                if not (
                    _HANGUL_BASE <= ord(stem[0]) <= _HANGUL_END
                    and _HANGUL_BASE <= ord(b[0]) <= _HANGUL_END
                    and (ord(stem[0]) - _HANGUL_BASE) % 588 == (ord(b[0]) - _HANGUL_BASE) % 588
                ):
                    continue
            s_jamo = decompose_hangul(stem)
            max_dist = 1 if b_len <= 4 else 2
            dist = _levenshtein(s_jamo, b_jamo, max_dist=max_dist)
            if 0 < dist <= max_dist:
                similarity = 1.0 - (dist / max(len(s_jamo), len(b_jamo), 1))
                if similarity >= 0.80 and dist < best_dist:
                    best_dist = dist
                    best_brand = b
                    best_suffix = suffix

        if best_brand is not None:
            corrections.append((tok, best_brand + best_suffix))
            return best_brand + best_suffix
        return tok

    result = _TOKEN_RE.sub(_replace_token, result)
    return result, corrections


def find_brand_typos(text: str | None, canonical_brands: list[str]) -> list[tuple[str, str]]:
    """Detect brand spelling typos without modifying the input string."""
    _, corrections = normalize_brand_typos(text, canonical_brands)
    return corrections


def extract_rendered_sns_brands(slide: SlideDraft, known_brands: list[str]) -> list[str]:
    """Identify which brands are actually rendered inside a slide's SNS_TOP5_CARD visual assets."""
    found: list[str] = []
    for asset in slide.visual_assets_json or []:
        if not isinstance(asset, dict) or asset.get("asset_type") != "SNS_TOP5_CARD":
            continue
        meta = asset.get("metadata") if isinstance(asset.get("metadata"), dict) else {}
        explicit = str(meta.get("brand_label") or "").strip()
        if explicit and explicit not in found:
            found.append(explicit)
            continue
        title = str(asset.get("title") or "")
        for b in known_brands:
            if b and b in title and b not in found:
                found.append(b)
    return found


def detect_sns_brand_mismatches(
    slides: list[SlideDraft],
    known_brands: list[str],
) -> list[tuple[SlideDraft, list[str], list[str]]]:
    """Find COMPETITOR_SNS_TOP5 slides whose headcopy names a brand not present in rendered SNS cards."""
    mismatches: list[tuple[SlideDraft, list[str], list[str]]] = []
    for s in slides:
        if s.slide_type != "COMPETITOR_SNS_TOP5":
            continue
        rendered = extract_rendered_sns_brands(s, known_brands)
        if not rendered:
            continue
        hc = str(s.headcopy or "")
        mentioned = [b for b in known_brands if b and b in hc]
        unrendered_mentioned = [b for b in mentioned if b not in rendered]
        rendered_mentioned = [b for b in mentioned if b in rendered]
        if unrendered_mentioned and not rendered_mentioned:
            mismatches.append((s, unrendered_mentioned, rendered))
    return mismatches


def _fix_str(value: Any, brands: list[str], log: list[str]) -> Any:
    if not isinstance(value, str) or not value:
        return value
    fixed, corr = normalize_brand_typos(value, brands)
    for old, new in corr:
        log.append(f"{old}→{new}")
    return fixed


def apply_brand_name_guard(deck: list[SlideDraft], project: Project) -> list[str]:
    """Correct brand spelling typos across all slides and ensure SNS headcopies match rendered brands."""
    brands = canonical_brand_list(project)
    if not brands:
        return []
    changes: list[str] = []

    for slide in deck:
        slide.title = _fix_str(slide.title, brands, changes)[:240]
        slide.headcopy = _fix_str(slide.headcopy, brands, changes)[:400]
        if slide.footnote:
            slide.footnote = _fix_str(slide.footnote, brands, changes)[:500]

        if slide.kpi_cards_json:
            for kpi in slide.kpi_cards_json:
                if isinstance(kpi, dict):
                    for k in ("label", "value", "delta", "basis"):
                        if kpi.get(k):
                            kpi[k] = _fix_str(kpi[k], brands, changes)

        if slide.bullets_json:
            for b in slide.bullets_json:
                if isinstance(b, dict):
                    for k in ("claim", "evidence_quote", "source_name"):
                        if b.get(k):
                            b[k] = _fix_str(b[k], brands, changes)

        if isinstance(slide.table_json, dict):
            headers = slide.table_json.get("headers") or []
            slide.table_json["headers"] = [_fix_str(h, brands, changes) for h in headers]
            rows = slide.table_json.get("rows") or []
            slide.table_json["rows"] = [
                [_fix_str(c, brands, changes) for c in r] if isinstance(r, list) else r
                for r in rows
            ]

        if isinstance(slide.as_is_to_be_json, dict):
            for k in ("as_is_points", "key_issues", "to_be_directions"):
                vals = slide.as_is_to_be_json.get(k)
                if isinstance(vals, list):
                    slide.as_is_to_be_json[k] = [_fix_str(v, brands, changes) for v in vals]

        if slide.visual_assets_json:
            for asset in slide.visual_assets_json:
                if not isinstance(asset, dict):
                    continue
                for k in ("title", "caption", "annotation_text"):
                    if asset.get(k):
                        asset[k] = _fix_str(asset[k], brands, changes)
                meta = asset.get("metadata")
                if isinstance(meta, dict):
                    if meta.get("reading_guide"):
                        meta["reading_guide"] = _fix_str(meta["reading_guide"], brands, changes)
                    for row in meta.get("rows") or []:
                        if isinstance(row, dict):
                            for sc in row.get("scores") or []:
                                if isinstance(sc, dict) and sc.get("note"):
                                    sc["note"] = _fix_str(sc["note"], brands, changes)
                    for fr in meta.get("frames") or []:
                        if isinstance(fr, dict):
                            for fk in ("tag", "title", "caption"):
                                if fr.get(fk):
                                    fr[fk] = _fix_str(fr[fk], brands, changes)

    # Ensure OWN SNS/collab slides never leak competitor SNS cards
    comp_brands_lower = {
        c.brand_name.strip().lower()
        for c in project.competitors
        if (c.brand_name or "").strip() and c.brand_name.strip().lower() != project.brand_name.strip().lower()
    }
    if comp_brands_lower:
        own_sns_slide_types = {
            "OWN_CREATOR_COLLABS",
            "OWN_INSTAGRAM_TOP5",
            "OWN_YOUTUBE_TOP5",
            "OWN_SNS_TOP5",
            "OWN_SNS_BREAKOUT",
        }
        for slide in deck:
            if slide.slide_type not in own_sns_slide_types or not slide.visual_assets_json:
                continue
            filtered_assets: list[dict[str, Any]] = []
            for asset in slide.visual_assets_json:
                if isinstance(asset, dict) and asset.get("asset_type") == "SNS_TOP5_CARD":
                    bl = str((asset.get("metadata") or {}).get("brand_label") or "").strip().lower()
                    title_l = str(asset.get("title") or "").lower()
                    if any(cb in bl or cb in title_l for cb in comp_brands_lower):
                        changes.append(f"자사 SNS 장표에서 경쟁사 카드 제거({bl or title_l[:20]})")
                        continue
                filtered_assets.append(asset)
            slide.visual_assets_json = filtered_assets

    # Fix COMPETITOR_SNS_TOP5 headcopy vs rendered-cards brand mismatch
    for slide, wrong_brands, rendered_brands in detect_sns_brand_mismatches(deck, brands):
        rendered_label = ", ".join(rendered_brands)
        platforms = sorted(
            {
                str((a.get("metadata") or {}).get("platform") or "").upper()
                for a in (slide.visual_assets_json or [])
                if isinstance(a, dict) and a.get("asset_type") == "SNS_TOP5_CARD"
            }
            - {""}
        )
        plat_text = "/".join(platforms) if platforms else "SNS"
        old_hc = slide.headcopy
        slide.headcopy = f"{rendered_label} 공식 {plat_text} 인기 게시물 반응 패턴 및 핵심 소구점 분석"
        changes.append(
            f"SNS 불일치 교정({','.join(wrong_brands)}→{rendered_label}): {old_hc[:30]}"
        )

    return changes
