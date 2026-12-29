"""해외 소비자 원문(Reddit 등) 인용문 한국어 번역.

원문(evidence_quote)은 그대로 두고 번역은 metadata_json["ko_quote"] 에 저장한다.
장표는 번역이 있으면 "(번역)" 표시와 함께 번역문을 인용한다 (deck_sections.voc_quote_text).
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from app.models.collection import RawSourceItem

logger = logging.getLogger(__name__)

KO_QUOTE_KEY = "ko_quote"
TRANSLATION_MARK = "(번역)"
MAX_TRANSLATE_ITEMS = 40
_HANGUL_RE = re.compile(r"[가-힣]")
_LATIN_RE = re.compile(r"[A-Za-z]")


def needs_korean_translation(text: str | None) -> bool:
    """한글이 거의 없고 영문이 충분하면 번역 대상 (짧은 브랜드명·해시태그만 있는 글은 제외)."""
    t = (text or "").strip()
    if not t:
        return False
    hangul = len(_HANGUL_RE.findall(t))
    latin = len(_LATIN_RE.findall(t))
    return latin >= 12 and hangul < latin * 0.2


async def translate_quotes_to_korean(
    items: list[RawSourceItem], claude: Any, *, limit: int = MAX_TRANSLATE_ITEMS
) -> int:
    """번역이 필요한 원문의 인용문을 한 번의 호출로 번역해 metadata_json 에 넣는다. 번역한 건수를 돌려준다.

    실패해도 수집을 막지 않는다 (번역 없이 원문 인용).
    """
    targets = [
        it for it in items if needs_korean_translation(it.evidence_quote or it.title)
    ][:limit]
    if not targets:
        return 0
    payload = [
        {"i": idx, "text": str(it.evidence_quote or it.title or "")[:400]}
        for idx, it in enumerate(targets)
    ]
    prompt = (
        "아래 해외 소비자 게시글 인용문을 자연스러운 한국어 구어체로 번역해줘.\n"
        "규칙: 의미를 더하거나 빼지 말 것, 브랜드·제품명은 원문 표기 유지, 각 120자 이내.\n"
        f"{json.dumps(payload, ensure_ascii=False)}\n\n"
        '반환 JSON 형식: {"translations": [{"i": 0, "ko": "..."}]}'
    )
    try:
        res = await claude.complete_json(
            system_prompt="You are a precise Korean translator for marketing research. Return RFC8259 JSON only.",
            user_prompt=prompt,
            max_tokens=4096,
        )
    except Exception as exc:  # 키 미설정·네트워크 오류 등
        logger.warning("VOC quote translation skipped: %s", exc)
        return 0
    done = 0
    for row in res.get("translations") or []:
        if not isinstance(row, dict):
            continue
        try:
            idx = int(row.get("i"))
        except (TypeError, ValueError):
            continue
        ko = re.sub(r"\s+", " ", str(row.get("ko") or "")).strip()[:200]
        if not (0 <= idx < len(targets)) or not ko or not _HANGUL_RE.search(ko):
            continue
        item = targets[idx]
        item.metadata_json = {**(item.metadata_json or {}), KO_QUOTE_KEY: ko}
        done += 1
    return done
