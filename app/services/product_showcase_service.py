"""1-2 신제품 장표용 제품 이미지·소비자 후기 수집.

제품명은 LLM 합성 뒤에야 정해지므로, 합성된 제품 행마다 웹 검색(Perplexity)으로 후기 요약과
제품 이미지 후보를 찾는다. 수집 VOC 에 제품명이 직접 나오는 원문이 있으면 그것을 먼저 쓴다.

이미지는 후기 검색 결과에서 가져오지 않고(리뷰 안내 배너·남의 사진이 섞임) 제품 이미지 전용 검색 후보 중에서
Claude 가 제목·출처 URL 을 보고 '그 제품이 분명한' 것만 고른다. 애매하면 비운다 (가짜·엉뚱한 이미지 금지).
출처가 없는 후기도 버린다.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any
from urllib.parse import urlparse

from app.integrations.anthropic_client import AnthropicClient
from app.integrations.media_downloader import MediaDownloader
from app.integrations.perplexity_client import PerplexityClient
from app.services.deck_sections import clean_slide_text, polish_korean_ppt_style, smart_truncate
from app.services.localization import localize_system_tokens

logger = logging.getLogger(__name__)

PRODUCT_SHOWCASE_ASSET = "PRODUCT_SHOWCASE"
MAX_REVIEWS_PER_PRODUCT = 2

# 제품명에서 매칭 토큰을 뽑을 때 버리는 일반 단어 (업종 무관)
_GENERIC_TOKENS = {
    "신제품", "라인업", "컬렉션", "시리즈", "에디션", "한정", "모델", "제품", "주력", "리미티드",
    "스페셜", "신규", "출시", "new", "edition", "collection", "series", "limited",
}
_PAREN_RE = re.compile(r"[\(\[（【].*?[\)\]）】]")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?。])\s+|\n+")
_CITATION_RE = re.compile(r"\[(\d{1,2})\]")
_NEGATIVE_LABEL_RE = re.compile(r"^(아쉬운\s*점|단점|불만|아쉬움|개선점)\s*[:：]\s*")
_POSITIVE_LABEL_RE = re.compile(r"^(장점|만족\s*포인트|좋은\s*점|호평)\s*[:：]\s*")
_NO_REVIEW_RE = re.compile(r"(찾지\s*못|확인되지\s*않|없습니다|없음|없다)")
# '소비자 후기에 따르면', '리뷰에서는' 같은 머리말은 칸만 차지하므로 뗀다
_LEAD_IN_RE = re.compile(r"^(실사용\s*)?(소비자\s*)?(후기|리뷰|평가|의견)(들)?\s*(에\s*따르면|에서는|에서|상|는|은)\s*,?\s*")


def product_match_tokens(name: str, brand_names: list[str]) -> list[str]:
    """제품명에서 VOC 매칭용 핵심 토큰(괄호 속 규격·브랜드명·일반 단어 제외)을 최대 2개 뽑는다."""
    brands = {b.strip().lower() for b in brand_names if b and b.strip()}
    base = _PAREN_RE.sub(" ", name or "")
    tokens: list[str] = []
    for tok in re.split(r"[\s·/|,]+", base):
        t = tok.strip(" -_'\"")
        low = t.lower()
        if len(t) < 2 or low in brands or low in _GENERIC_TOKENS or re.fullmatch(r"[\d.]+", t):
            continue
        tokens.append(t)
    return tokens[:2]


def match_collected_reviews(
    name: str, voc_sources: list[Any], brand_names: list[str], *, limit: int = MAX_REVIEWS_PER_PRODUCT
) -> list[dict[str, Any]]:
    """수집 VOC 원문 중 제품 핵심 토큰이 들어간 문장을 후기로 쓴다 (원문 인용)."""
    tokens = product_match_tokens(name, brand_names)
    if not tokens:
        return []
    core = tokens[0].lower()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for src in voc_sources:
        body = clean_slide_text(f"{getattr(src, 'title', '') or ''}\n{getattr(src, 'content', '') or ''}")
        for sent in _SENTENCE_SPLIT_RE.split(body):
            s = sent.strip()
            if core not in s.lower() or not (10 <= len(s) <= 160) or s in seen:
                continue
            seen.add(s)
            sentiment = str(getattr(src, "sentiment", "") or "").upper()
            out.append(
                {
                    "text": smart_truncate(s, 70),
                    "tone": "NEGATIVE" if sentiment in {"NEGATIVE", "MIXED"} else "POSITIVE" if sentiment == "POSITIVE" else "NEUTRAL",
                    "kind": "QUOTE",
                    "source_name": localize_system_tokens(str(getattr(src, "channel", "") or "")),
                    "source_url": getattr(src, "source_url", None),
                }
            )
            break
        if len(out) >= limit:
            break
    return out


def _citation_url(citations: list[Any], idx: int) -> str | None:
    if 1 <= idx <= len(citations):
        c = citations[idx - 1]
        url = c if isinstance(c, str) else (c or {}).get("url")
        if isinstance(url, str) and url.startswith(("http://", "https://")):
            return url
    return None


def parse_review_summaries(content: str, citations: list[Any], *, limit: int = MAX_REVIEWS_PER_PRODUCT) -> list[dict[str, Any]]:
    """웹 검색 답변에서 인용 번호가 달린 후기 요약 문장만 뽑는다 (인용 없는 문장·'없음' 답변은 버림)."""
    out: list[dict[str, Any]] = []
    for raw_line in (content or "").splitlines():
        line = raw_line.strip().lstrip("-*•·0123456789. ").replace("**", "").strip()
        if not line:
            continue
        nums = [int(n) for n in _CITATION_RE.findall(line)]
        url = next((u for u in (_citation_url(citations, n) for n in nums) if u), None)
        if not url:
            continue
        tone = "NEUTRAL"
        if _NEGATIVE_LABEL_RE.search(line):
            tone, line = "NEGATIVE", _NEGATIVE_LABEL_RE.sub("", line)
        elif _POSITIVE_LABEL_RE.search(line):
            tone, line = "POSITIVE", _POSITIVE_LABEL_RE.sub("", line)
        text = _LEAD_IN_RE.sub("", _CITATION_RE.sub("", line).strip()).strip()
        if len(text) < 8 or _NO_REVIEW_RE.search(text):
            continue
        out.append(
            {
                "text": smart_truncate(polish_korean_ppt_style(text), 70),
                "tone": tone,
                "kind": "SUMMARY",
                "source_name": (urlparse(url).hostname or "").removeprefix("www."),
                "source_url": url,
            }
        )
        if len(out) >= limit:
            break
    return out


def pick_product_image_urls(images: list[Any]) -> list[dict[str, str]]:  # 크기·비율 1차 필터
    """검색 이미지 중 제품 사진으로 쓸 만한 것(300px 이상, 극단적 비율 제외)을 순서대로 고른다."""
    picked: list[dict[str, str]] = []
    for img in images or []:
        if not isinstance(img, dict):
            continue
        url = str(img.get("image_url") or "")
        if not url.startswith(("http://", "https://")):
            continue
        w, h = int(img.get("width") or 0), int(img.get("height") or 0)
        if w and h and (min(w, h) < 300 or not (0.45 <= w / h <= 2.2)):
            continue
        picked.append(
            {"image_url": url, "origin_url": str(img.get("origin_url") or ""), "title": str(img.get("title") or "")}
        )
    return picked


def heuristic_image_choice(name: str, candidates: list[dict[str, str]], brand_names: list[str]) -> int | None:
    """Claude 를 못 쓸 때: 이미지 제목·출처 URL 에 제품 핵심 토큰이 그대로 있는 첫 후보만 고른다."""
    tokens = [t.lower() for t in product_match_tokens(name, brand_names)]
    if not tokens:
        return None
    for i, cand in enumerate(candidates):
        hay = f"{cand.get('title', '')} {cand.get('origin_url', '')}".lower()
        if any(t in hay for t in tokens):
            return i
    return None


def parse_image_choices(raw: Any, candidate_counts: list[int]) -> list[int | None]:
    """Claude 응답 {"choices":[{"product":i,"image":j|null}]} 을 제품별 후보 번호로 바꾼다 (범위 밖·누락은 None)."""
    picks: list[int | None] = [None] * len(candidate_counts)
    rows = (raw or {}).get("choices") if isinstance(raw, dict) else None
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            p_idx = int(row.get("product"))
            img = row.get("image")
            c_idx = None if img is None else int(img)
        except (TypeError, ValueError):
            continue
        if 0 <= p_idx < len(picks) and c_idx is not None and 0 <= c_idx < candidate_counts[p_idx]:
            picks[p_idx] = c_idx
    return picks


class ProductShowcaseService:
    """합성된 신제품 행마다 제품 이미지 1장과 후기 최대 2개를 붙인다."""

    def __init__(
        self,
        perplexity: PerplexityClient | None = None,
        downloader: MediaDownloader | None = None,
        claude: AnthropicClient | None = None,
    ) -> None:
        self.perplexity = perplexity or PerplexityClient()
        self.downloader = downloader or MediaDownloader()
        self.claude = claude

    def is_configured(self) -> bool:
        return bool(getattr(self.perplexity, "api_key", ""))

    async def build_items(
        self,
        *,
        project_id: str,
        brand_name: str,
        brand_names: list[str],
        product_names: list[str],
        voc_sources: list[Any],
    ) -> list[dict[str, Any]]:
        gathered = await asyncio.gather(
            *(
                self._collect_one(brand_name=brand_name, brand_names=brand_names, name=name, voc_sources=voc_sources)
                for name in product_names
            )
        )
        reviews_by_product = [g[0] for g in gathered]
        candidates_by_product = [g[1] for g in gathered]
        picks = await self._choose_images(brand_name, brand_names, product_names, candidates_by_product)

        items: list[dict[str, Any]] = []
        for i, name in enumerate(product_names):
            item: dict[str, Any] = {"name": name, "local_path": None, "image_source_url": None, "reviews": reviews_by_product[i]}
            pick = picks[i]
            if pick is not None:
                cand = candidates_by_product[i][pick]
                downloaded = await self.downloader.download_image(
                    project_id=project_id, image_url=cand["image_url"], prefix=f"product_{i}"
                )
                if downloaded and min(int(downloaded.get("width") or 0), int(downloaded.get("height") or 0)) >= 200:
                    item["local_path"] = downloaded["local_path"]
                    item["image_source_url"] = cand["origin_url"] or cand["image_url"]
            items.append(item)
        return items

    async def _search(self, topic: str, prompt: str, *, images: bool) -> dict[str, Any]:
        try:
            return await self.perplexity.research_topic(topic_title=topic, query_prompt=prompt, return_images=images)
        except Exception as exc:  # 한 제품 실패가 덱 생성을 막지 않게
            logger.warning("product showcase search failed (%s): %s", topic, exc)
            return {}

    async def _collect_one(
        self, *, brand_name: str, brand_names: list[str], name: str, voc_sources: list[Any]
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        query_name = _PAREN_RE.sub(" ", name).strip() or name
        reviews = match_collected_reviews(name, voc_sources, brand_names)
        review_task = (
            self._search(
                f"product_review:{brand_name}:{name}",
                (
                    f"{brand_name} {query_name} 실사용 후기(블로그·쇼핑몰 리뷰·영상 후기)에서 소비자가 직접 말한 "
                    "장점과 아쉬운 점을 '장점:', '아쉬운 점:' 으로 시작하는 문장 1개씩, 각 40자 이내로 머리말 없이 쓰고 "
                    "문장 끝에 인용 번호를 달아줘. 후기를 못 찾으면 없다고만 답해."
                ),
                images=False,
            )
            if len(reviews) < MAX_REVIEWS_PER_PRODUCT
            else asyncio.sleep(0, result={})
        )
        image_task = self._search(
            f"product_image:{brand_name}:{name}",
            f"{brand_name} {query_name} 공식 제품 사진 (공식몰·상품 상세 페이지)과 제품 정식 영문/국문 명칭을 알려줘.",
            images=True,
        )
        review_res, image_res = await asyncio.gather(review_task, image_task)
        if len(reviews) < MAX_REVIEWS_PER_PRODUCT:
            reviews += parse_review_summaries(
                str(review_res.get("content") or ""), list(review_res.get("citations") or []),
                limit=MAX_REVIEWS_PER_PRODUCT - len(reviews),
            )
        return reviews, pick_product_image_urls(list(image_res.get("images") or []))[:8]

    async def _choose_images(
        self,
        brand_name: str,
        brand_names: list[str],
        product_names: list[str],
        candidates_by_product: list[list[dict[str, str]]],
    ) -> list[int | None]:
        counts = [len(c) for c in candidates_by_product]
        if not any(counts):
            return [None] * len(product_names)
        if self.claude is None or not self.claude.is_configured():
            return [heuristic_image_choice(n, c, brand_names) for n, c in zip(product_names, candidates_by_product)]
        payload = [
            {
                "product": i,
                "name": name,
                "candidates": [
                    {"image": j, "title": c.get("title", "")[:120], "origin_url": c.get("origin_url", "")[:200]}
                    for j, c in enumerate(cands)
                ],
            }
            for i, (name, cands) in enumerate(zip(product_names, candidates_by_product))
        ]
        try:
            raw = await self.claude.complete_json(
                system_prompt=(
                    "You select product photos for an executive marketing factbook. "
                    "Pick an image only if its title or source URL clearly shows it is the named product line "
                    "(official store product page, product shot, or a press photo naming that product). "
                    "Korean and English names of the same product are the same (e.g. a Korean transliteration). "
                    "A different size, capacity or color of the same product line is acceptable; prefer the official store product page. "
                    "Reject review-writing guides, event/promotion banners, store/brand pages without the product name, "
                    "other brands or models, and generic user photos. If unsure, return null. Return valid JSON only."
                ),
                user_prompt=(
                    f"브랜드: {brand_name}\n"
                    f"제품별 이미지 후보:\n{json.dumps(payload, ensure_ascii=False)}\n\n"
                    '반환: {"choices":[{"product":제품번호,"image":후보번호 또는 null}]}'
                ),
                max_tokens=600,
            )
        except Exception as exc:
            logger.warning("product image selection failed, leaving images empty: %s", exc)
            return [None] * len(product_names)
        return parse_image_choices(raw, counts)
