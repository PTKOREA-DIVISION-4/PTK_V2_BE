"""장표 생성 마지막 단계: 명사(체언) 종결 검증, 한국어 어절 균형 줄바꿈, 외톨이 어절(orphan) 방지."""
from __future__ import annotations

import math
import re
from typing import Any

from app.models.factbook import SlideDraft
from app.services.deck_sections import (
    TABLE_FREE_SLIDE_TYPES,
    clean_slide_text,
    enforce_nominal_ending,
    polish_korean_ppt_style,
)
from app.services.slide_pagination import text_px_width

_PAREN_SPLIT_RE = re.compile(r"\([^\)]*$")
_QUOTE_SPLIT_RE = re.compile(r"'[^']*$|\"[^\"]*$")
_NUM_UNIT_TAIL_RE = re.compile(r"(?:\d+(?:\.\d+)?%?|\d+위|\d+건|\d+배|\d+원|\d+명)$")
_UNIT_HEAD_RE = re.compile(r"^(?:원|억원|만원|건|배|명|위|개|%|p|점|월|일|년|주|배수|수준|증가|감소|확대|하락|우위|기록|차지|점유)\b")


def _visible_len_no_space(s: str) -> int:
    return len(re.sub(r"\s+", "", s))


def _is_good_break_boundary(left: str, right: str) -> bool:
    """괄호, 따옴표, 숫자+단위, 외톨이 어절(1~3자)이 찢어지지 않는 자연스러운 줄바꿈 경계인지 판별한다."""
    if not left or not right:
        return False
    if _PAREN_SPLIT_RE.search(left) or _QUOTE_SPLIT_RE.search(left):
        return False
    if _NUM_UNIT_TAIL_RE.search(left) and _UNIT_HEAD_RE.match(right):
        return False
    # 한 줄 끝이나 새 줄 시작이 1글자 조사/어근만 남는 경우 회피
    if _visible_len_no_space(right) <= 3:
        return False
    if _visible_len_no_space(left) <= 3:
        return False
    return True


def balance_korean_lines(
    text: str | None,
    *,
    max_width_px: float,
    font_px: float,
    max_lines: int = 2,
) -> str:
    """한 줄로 넘치는 문구를 어절/구두점 경계에서 균형 잡힌 줄로 정리해 외톨이 어절을 막는다."""
    raw = clean_slide_text(text)
    if not raw:
        return ""
    flat = re.sub(r"\s*\n+\s*", " ", raw).strip()
    if flat.startswith(("http://", "https://")):
        return flat
    if max_lines <= 1 or max_width_px <= 0:
        return flat

    total_px = text_px_width(flat, font_px)
    usable_px = max_width_px * 0.94
    if total_px <= usable_px:
        return flat

    # 2줄 분할 최적화 (헤드카피, 3단 핵심 발견, AS-IS/TO-BE 등)
    words = flat.split(" ")
    if len(words) < 2:
        return flat

    target_first_px = total_px * 0.54
    best_split: tuple[float, str, str] | None = None
    best_fallback: tuple[float, str, str] | None = None

    for idx in range(1, len(words)):
        left = " ".join(words[:idx]).strip()
        right = " ".join(words[idx:]).strip()
        if not left or not right:
            continue
        lw = text_px_width(left, font_px)
        rw = text_px_width(right, font_px)
        # 두 줄 모두 칸 폭 안에 들어가면 최우선, 못 들어가더라도 좌우 편차 최소화
        overflow_pen = max(0.0, lw - usable_px) * 4.0 + max(0.0, rw - usable_px) * 4.0
        # 구두점/줄표('—', ',') 바로 뒤 분리는 보너스
        clause_bonus = -font_px * 2.2 if left.endswith(("—", ",", ":", ")")) else 0.0
        orphan_pen = font_px * 8.0 if (_visible_len_no_space(right) <= 4 or _visible_len_no_space(left) <= 4) else 0.0
        score = abs(lw - target_first_px) + overflow_pen + orphan_pen + clause_bonus

        if _is_good_break_boundary(left, right):
            if best_split is None or score < best_split[0]:
                best_split = (score, left, right)
        elif best_fallback is None or score < best_fallback[0]:
            best_fallback = (score, left, right)

    chosen = best_split or best_fallback
    if not chosen:
        return flat
    _, left_str, right_str = chosen
    # 두 번째 줄도 max_lines>=3 이고 한 줄 폭을 크게 넘으면 한 번 더 자연스럽게 분할
    if max_lines >= 3 and text_px_width(right_str, font_px) > usable_px:
        right_str = balance_korean_lines(
            right_str, max_width_px=max_width_px, font_px=font_px, max_lines=max_lines - 1
        )
    return f"{left_str}\n{right_str}"


def format_multisection_prose(text: str | None, *, max_width_px: float = 540.0, font_px: float = 16.0) -> str:
    """복문 셀(심층 사례 개요/전략 등)을 문장 단위로 깔끔하게 줄 정리한다."""
    raw = polish_korean_ppt_style(text)
    if not raw or raw == "-" or raw.startswith(("http://", "https://")):
        return raw
    flat = re.sub(r"\s*\n+\s*", " ", raw).strip()
    sentences = [s.strip() for s in re.split(r"(?<=[가-힣A-Za-z0-9%\)])\.\s+", flat) if s.strip()]
    if len(sentences) <= 1:
        return flat
    return "\n".join(sentences)


def collect_slides_needing_nominal_polish(slides: list[SlideDraft]) -> list[dict[str, Any]]:
    """최종 생성본에서 '-다/-함/-음/-됨/-임/-바꿈/-큼' 잔여 문장을 찾아 경량 교정 대상 목록을 만든다."""
    from app.services.deck_sections import find_verbal_nominal_endings

    targets: list[dict[str, Any]] = []
    for s in slides:
        if s.slide_type in {"COVER", "INDEX", "SECTION_DIVIDER", "APPENDIX_SOURCES"}:
            continue
        if s.headcopy and find_verbal_nominal_endings(s.headcopy):
            targets.append({"slide_id": s.id, "path": "headcopy", "text": s.headcopy})
        for idx, b in enumerate(s.bullets_json or []):
            claim = str((b or {}).get("claim") or "")
            if claim and find_verbal_nominal_endings(claim):
                targets.append({"slide_id": s.id, "path": f"bullet.{idx}", "text": claim})
        if s.slide_type == "TREND_BENCHMARK_CASE_DETAIL" and isinstance(s.table_json, dict):
            for r_idx, row in enumerate(s.table_json.get("rows") or []):
                if isinstance(row, list) and len(row) > 1 and find_verbal_nominal_endings(str(row[1])):
                    targets.append({"slide_id": s.id, "path": f"table.{r_idx}.1", "text": str(row[1])})
        if isinstance(s.as_is_to_be_json, dict):
            for field in ("as_is_points", "key_issues", "to_be_directions"):
                for p_idx, val in enumerate(s.as_is_to_be_json.get(field) or []):
                    if isinstance(val, str) and find_verbal_nominal_endings(val):
                        targets.append({"slide_id": s.id, "path": f"a2b.{field}.{p_idx}", "text": val})
    return targets


def apply_nominal_polish_updates(
    slides: list[SlideDraft],
    updates: list[dict[str, Any]],
) -> int:
    """경량 LLM 교정 결과([{slide_id, path, revised}])를 슬라이드에 안전하게 반영한다."""
    by_id = {str(s.id): s for s in slides if s.id}
    applied = 0
    for item in updates:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("slide_id") or "")
        path = str(item.get("path") or "")
        revised = polish_korean_ppt_style(str(item.get("revised") or item.get("text") or ""))
        slide = by_id.get(sid)
        if not slide or not path or not revised:
            continue
        if path == "headcopy":
            slide.headcopy = revised[:180]
            applied += 1
        elif path.startswith("bullet."):
            try:
                b_idx = int(path.split(".", 1)[1])
            except ValueError:
                continue
            bullets = list(slide.bullets_json or [])
            if 0 <= b_idx < len(bullets) and isinstance(bullets[b_idx], dict):
                bullets[b_idx] = {**bullets[b_idx], "claim": revised[:180]}
                slide.bullets_json = bullets
                applied += 1
        elif path.startswith("table.") and isinstance(slide.table_json, dict):
            parts = path.split(".")
            if len(parts) != 3:
                continue
            try:
                r_idx, c_idx = int(parts[1]), int(parts[2])
            except ValueError:
                continue
            rows = [list(r) if isinstance(r, list) else r for r in (slide.table_json.get("rows") or [])]
            if 0 <= r_idx < len(rows) and isinstance(rows[r_idx], list) and 0 <= c_idx < len(rows[r_idx]):
                rows[r_idx][c_idx] = revised[:260]
                slide.table_json = {**slide.table_json, "rows": rows}
                applied += 1
        elif path.startswith("a2b.") and isinstance(slide.as_is_to_be_json, dict):
            parts = path.split(".")
            if len(parts) != 3:
                continue
            field = parts[1]
            try:
                p_idx = int(parts[2])
            except ValueError:
                continue
            a2b = dict(slide.as_is_to_be_json)
            arr = list(a2b.get(field) or [])
            if 0 <= p_idx < len(arr):
                arr[p_idx] = revised[:140]
                a2b[field] = arr
                slide.as_is_to_be_json = a2b
                applied += 1
    return applied


def polish_deck_linebreaks(slides: list[SlideDraft]) -> list[SlideDraft]:
    """모든 슬라이드에 순수 명사 종결 + 의미 단위 균형 줄바꿈 정리를 적용한다."""
    for s in slides:
        if s.slide_type in {"COVER", "INDEX", "SECTION_DIVIDER"}:
            if s.headcopy:
                s.headcopy = polish_korean_ppt_style(s.headcopy)[:400]
            continue

        # 1) 헤드카피: 명사 종결 + 1220px(웹 26/23px) 기준 2줄 균형 줄바꿈
        if s.headcopy:
            nom_hc = polish_korean_ppt_style(s.headcopy)
            hc_font = 26.0 if len(nom_hc) <= 44 else 23.0 if len(nom_hc) <= 68 else 20.0
            s.headcopy = balance_korean_lines(nom_hc, max_width_px=1210.0, font_px=hc_font, max_lines=2)[:400]

        # 2) 핵심 발견 bullets: 본문 전용 패널 vs 하단 3열 스트립 폭에 맞춰 균형 줄바꿈
        if s.bullets_json:
            has_body_content = bool(
                (s.table_json and s.slide_type not in TABLE_FREE_SLIDE_TYPES)
                or any(
                    isinstance(a, dict)
                    and a.get("asset_type") not in {"READING_GUIDE", "SLIDE_STYLE", "EVIDENCE_INDEX", "TREND_REFERENCE_GALLERY"}
                    for a in (s.visual_assets_json or [])
                )
            )
            n_bul = max(1, min(len(s.bullets_json), 3))
            if has_body_content:
                col_w_px = (1224.0 - 24.0 * (n_bul - 1)) / n_bul
                b_font_px = 17.0
                b_max_lines = 2
            else:
                col_w_px = 1140.0
                b_font_px = 20.0
                b_max_lines = 2

            new_bullets: list[dict[str, Any]] = []
            for b in s.bullets_json:
                if not isinstance(b, dict):
                    continue
                nb = dict(b)
                claim = polish_korean_ppt_style(str(nb.get("claim") or ""))
                if claim:
                    nb["claim"] = balance_korean_lines(
                        claim, max_width_px=col_w_px, font_px=b_font_px, max_lines=b_max_lines
                    )
                new_bullets.append(nb)
            s.bullets_json = new_bullets

        # 3) AS-IS -> TO-BE: 각 열(~560px) 기준 균형 줄바꿈
        if isinstance(s.as_is_to_be_json, dict):
            a2b = dict(s.as_is_to_be_json)
            for field in ("as_is_points", "key_issues", "to_be_directions"):
                raw_pts = a2b.get(field)
                if isinstance(raw_pts, list):
                    a2b[field] = [
                        balance_korean_lines(
                            polish_korean_ppt_style(str(item)),
                            max_width_px=540.0,
                            font_px=16.0,
                            max_lines=2,
                        )
                        for item in raw_pts
                        if str(item or "").strip()
                    ]
            s.as_is_to_be_json = a2b

        # 4) 브랜드별 트렌드 심층 사례(5-3): 다문장 복문 셀 문장별 줄 분리
        if s.slide_type == "TREND_BENCHMARK_CASE_DETAIL" and isinstance(s.table_json, dict):
            rows = list(s.table_json.get("rows") or [])
            new_rows: list[list[Any]] = []
            for row in rows:
                if isinstance(row, list) and len(row) >= 2:
                    new_rows.append([row[0], format_multisection_prose(str(row[1])), *row[2:]])
                else:
                    new_rows.append(row)
            s.table_json = {**s.table_json, "rows": new_rows}

    return slides
