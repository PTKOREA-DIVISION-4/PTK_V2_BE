"""키워드·해시태그 기반 일반 SNS 인기·급성장 콘텐츠 발굴 (#144).

공식 계정 밖 게시물을 틱톡 키워드·해시태그 검색과 유튜브 검색으로 모아, 관련성·기간으로 거른 뒤
2-A·2-B 성장 지표(하루 평균, 직전 수집 대비 최근 증가)로 줄 세운다. 외부 호출은 오케스트레이터가 한다.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from app.services.sns_ranking_service import BREAKOUT_MIN_RATIO, SnsRankingService

KEYWORD_MAX_TERMS = 6
HASHTAG_MAX_TERMS = 3
KEYWORD_TOP_LIMIT = 8
KEYWORD_RANK_KIND = "KEYWORD"
KEYWORD_OWNER_TYPE = "INDUSTRY"
# 원문 자료 채널 — 공식 SNS 재수집이 이 자료를 지우지 않도록 접미사로 구분한다
KEYWORD_CHANNEL_SUFFIX = "_keyword"

_GROUP_ORDER = {"INDUSTRY": 0, "OWN": 1, "COMPETITOR": 2}
_HASHTAG_CHARS = re.compile(r"[^0-9A-Za-z가-힣_]")


def _clean_term(term: Any) -> str:
    return re.sub(r"\s+", " ", str(term or "")).strip()


def build_keyword_targets(project: Any) -> tuple[list[str], list[str]]:
    """검색할 키워드·해시태그. 업종 → 자사 → 경쟁사 키워드 그룹 순, 그룹이 없으면 제품 카테고리·제품명.

    해시태그는 입력값을 먼저 쓰고, 없으면 앞쪽 키워드에서 공백을 뺀 형태로 만든다.
    """
    groups = sorted(
        list(getattr(project, "keyword_groups", None) or []),
        key=lambda g: _GROUP_ORDER.get(str(g.group_type or "").upper(), 9),
    )
    keywords: list[str] = []
    hashtags: list[str] = []
    for g in groups:
        for kw in g.keywords or []:
            term = _clean_term(kw)
            if len(term) >= 2 and term.lower() not in {k.lower() for k in keywords}:
                keywords.append(term)
        for tag in g.hashtags or []:
            term = _HASHTAG_CHARS.sub("", str(tag or ""))
            if len(term) >= 2 and term.lower() not in {t.lower() for t in hashtags}:
                hashtags.append(term)
    if not keywords:
        for fallback in (
            getattr(project, "product_category", None),
            f"{project.brand_name} {project.product_name}",
            getattr(project, "industry_category", None),
        ):
            term = _clean_term(fallback)
            if len(term) >= 2 and term.lower() not in {k.lower() for k in keywords}:
                keywords.append(term)
    keywords = keywords[:KEYWORD_MAX_TERMS]
    if not hashtags:
        for kw in keywords:
            term = _HASHTAG_CHARS.sub("", kw)
            if len(term) >= 2 and term.lower() not in {t.lower() for t in hashtags}:
                hashtags.append(term)
    return keywords, hashtags[:HASHTAG_MAX_TERMS]


def search_windows(period_start: date, today: date) -> tuple[str | None, str | None]:
    """조사 기간 시작일을 덮는 가장 좁은 검색 날짜 필터 (틱톡 date_posted, 유튜브 uploadDate)."""
    days = (today - period_start).days
    if days <= 1:
        return "yesterday", "today"
    if days <= 7:
        return "this-week", "this_week"
    if days <= 30:
        return "this-month", "this_month"
    if days <= 90:
        return "last-3-months", "this_year"
    if days <= 180:
        return "last-6-months", "this_year"
    return None, ("this_year" if days <= 365 else None)


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def is_relevant(post: dict[str, Any], term: str) -> bool:
    """캡션·해시태그에 검색어(공백 무시)가 들어 있어야 관련 게시물로 본다 — 검색 결과의 다른 언어·무관 영상을 거른다."""
    key = _norm(term).lstrip("#")
    if len(key) < 2:
        return False
    haystack = _norm(post.get("caption")) + " " + " ".join(_norm(h) for h in post.get("hashtags") or [])
    return key in haystack


SPAM_DIGIT_RUN = re.compile(r"\d{9,}")
BOOSTED_MIN_VIEWS = 50_000
BOOSTED_MAX_REACTION_PCT = 0.05


def is_spam_or_boosted(post: dict[str, Any]) -> bool:
    """연락처(9자리 이상 숫자)를 넣은 홍보글이나, 조회 5만 이상인데 반응률(좋아요+댓글/조회)이 0.05% 미만인 광고 부스팅 게시물.

    유튜브 검색 결과처럼 반응 수가 아예 없는(0) 응답은 반응률을 알 수 없으므로 부스팅 판정을 하지 않는다.
    """
    if SPAM_DIGIT_RUN.search(str(post.get("caption") or "").replace(" ", "").replace("-", "")):
        return True
    views = int(post.get("views") or 0)
    if views >= BOOSTED_MIN_VIEWS:
        reactions = int(post.get("likes") or 0) + int(post.get("comments") or 0)
        if reactions > 0 and reactions * 100.0 / views < BOOSTED_MAX_REACTION_PCT:
            return True
    return False


def rank_keyword_posts(
    results: list[tuple[str, list[dict[str, Any]]]],
    *,
    period_start: date,
    period_end: date,
    now: datetime | None = None,
    previous: dict[str, dict[str, Any]] | None = None,
    limit: int = KEYWORD_TOP_LIMIT,
) -> list[dict[str, Any]]:
    """(검색어, 결과) 목록 → 관련·기간 내 게시물을 합쳐 성장 지표로 정렬한 상위 게시물.

    정렬: 직전 수집 대비 최근 증가 배수가 2배 이상인 게시물 먼저, 그다음 게시 후 하루 평균 조회 순.
    같은 게시물이 여러 검색어에 걸리면 처음 걸린 검색어를 `matched_term` 으로 남긴다.
    """
    pool: dict[str, dict[str, Any]] = {}
    for term, posts in results:
        for post in posts:
            url = str(post.get("post_url") or "").strip()
            if not url or url in pool or not is_relevant(post, term) or is_spam_or_boosted(post):
                continue
            pub = SnsRankingService._parse_published(post.get("published_at"))
            if not SnsRankingService.is_within_period(pub, period_start, period_end):
                continue
            pool[url] = {**post, "published_at": pub, "matched_term": term}
    annotated = SnsRankingService.annotate_growth_metrics(list(pool.values()), now=now, previous=previous)
    annotated.sort(
        key=lambda p: (
            float(p.get("recent_growth_ratio") or 0) >= BREAKOUT_MIN_RATIO,
            float(p.get("recent_growth_ratio") or 0) if float(p.get("recent_growth_ratio") or 0) >= BREAKOUT_MIN_RATIO else 0.0,
            float(p.get("views_per_day") or 0),
        ),
        reverse=True,
    )
    out: list[dict[str, Any]] = []
    for idx, post in enumerate(annotated[:limit], start=1):
        platform = str(post.get("platform") or "TIKTOK").upper()
        views = int(post.get("views") or 0)
        likes = int(post.get("likes") or 0)
        comments = int(post.get("comments") or 0)
        out.append(
            {
                **post,
                "platform": platform,
                "views": views,
                "likes": likes,
                "comments": comments,
                "engagement_score": round(
                    SnsRankingService.compute_engagement_score(
                        platform=platform, views=views, likes=likes, comments=comments
                    ),
                    2,
                ),
                "is_creator_collab": bool(post.get("is_creator_collab")),
                "rank_order": idx,
            }
        )
    return out
