from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from statistics import median
import re
from typing import Any

from app.models.base import utcnow_naive


COLLAB_MARKERS = ("#광고", "#협찬", "#유료광고", "#제공", "#체험단", "#ad", "#sponsored")
BEHAVIOR_FORMAT_TOKENS = (
    "하울",
    "언박싱",
    "추천",
    "리뷰",
    "비교",
    "꿀팁",
    "일상",
    "브이로그",
    "겟레디",
    "내돈내산",
    "신상",
    "사용법",
    "후기",
    "스타일링",
    "테스트",
    "챌린지",
    "쇼츠",
    "릴스",
    "짐싸기",
    "왓츠인마이",
)
HASHTAG_RE = re.compile(r"#([0-9A-Za-z가-힣_]{2,24})")

# 급성장 판정: 계정 기간 내 게시물이 이만큼은 있어야 '평소' 를 말할 수 있다
BREAKOUT_MIN_SAMPLE = 5
# 계정 중앙값 대비 이 배수 이상이면 급성장 게시물로 본다
BREAKOUT_MIN_RATIO = 2.0
# 직전 스냅샷과 이만큼은 떨어져 있어야 '최근 증가' 로 본다 (같은 날 재수집·캐시 재사용 제외)
RECENT_MIN_INTERVAL_HOURS = 6.0
# 최근 증가 배수는 직전 대비 이만큼(%) 이상 늘어난 게시물에만 붙인다 — 몇십 회 늘어난 것이 '수백 배' 로 보이지 않게
RECENT_MIN_GROWTH_PCT = 10.0
# 계정 '평소' 하루 증가량의 하한 = 계정 게시물 중앙값의 1%/일 (거의 안 움직이는 오래된 글 때문에 기준이 0 에 붙지 않게)
RECENT_BASELINE_FLOOR_PCT_PER_DAY = 1.0


def _post_field(post: Any, key: str, default: Any = None) -> Any:
    if isinstance(post, dict):
        return post.get(key, default)
    return getattr(post, key, default)


class SnsRankingService:
    """Filters SNS posts strictly within project period and extracts TOP 5 per brand."""

    @staticmethod
    def is_within_period(
        published_at: datetime | None, period_start: date, period_end: date
    ) -> bool:
        if published_at is None:
            return False
        pub_date = published_at.date()
        return period_start <= pub_date <= period_end

    @staticmethod
    def compute_engagement_score(
        *, platform: str, views: int, likes: int, comments: int
    ) -> float:
        """Transparent engagement formula documented per platform."""
        plat = platform.upper()
        if plat in {"YOUTUBE", "TIKTOK"} and views > 0:
            return float(views + (likes * 5) + (comments * 10))
        return float(likes + (comments * 3) + (views * 0.1))

    @staticmethod
    def detect_creator_collab(caption: str, brand_keywords: list[str] | None = None) -> bool:
        lower = (caption or "").lower()
        return any(marker in lower for marker in COLLAB_MARKERS)

    @staticmethod
    def _parse_published(pub: Any) -> datetime | None:
        if isinstance(pub, str):
            try:
                return datetime.fromisoformat(pub.replace("Z", "+00:00")).replace(tzinfo=None)
            except ValueError:
                return None
        return pub if isinstance(pub, datetime) else None

    @staticmethod
    def growth_metric(post: dict[str, Any], *, use_views: bool) -> int:
        """급성장 비교에 쓰는 수치 — 조회수를 주는 계정은 조회수, 아니면 좋아요+댓글+공유."""
        if use_views:
            return int(post.get("views") or 0)
        return int(post.get("likes") or 0) + int(post.get("comments") or 0) + int(post.get("shares") or 0)

    @classmethod
    def annotate_growth_metrics(
        cls,
        posts: list[dict[str, Any]],
        *,
        now: datetime | None = None,
        previous: dict[str, dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """같은 계정의 기간 내 게시물 묶음에 급성장 지표를 붙인다 (추가 API 호출 없음).

        - views_per_day: 게시 후 경과일(최소 1일) 대비 하루 평균 조회(조회 미제공 계정은 반응 수)
        - breakout_ratio: 계정 기간 내 게시물 중앙값 대비 배수 (표본이 BREAKOUT_MIN_SAMPLE 미만이면 None)
        - engagement_rate_pct: (좋아요+댓글+공유) ÷ 조회수 × 100 (조회수 없으면 None)
        - recent_*: previous(게시물 주소 → 직전 스냅샷 수치·captured_at)가 있으면 직전 대비 증가량·증가율·간격,
          recent_growth_ratio 는 하루 평균 증가량의 계정 중앙값 대비 배수 (표본 BREAKOUT_MIN_SAMPLE 미만이면 None)
        """
        ref = now or utcnow_naive()
        # 절반 이상이 조회수를 주면 조회수로 비교한다 (인스타그램 사진·X 일부는 조회수가 비어 온다)
        with_views = sum(1 for p in posts if int(p.get("views") or 0) > 0)
        use_views = bool(posts) and with_views * 2 >= len(posts)
        metrics = [cls.growth_metric(p, use_views=use_views) for p in posts]
        positive = [m for m in metrics if m > 0]
        baseline = median(positive) if len(positive) >= BREAKOUT_MIN_SAMPLE else None
        recent: list[dict[str, Any] | None] = []
        for post, metric in zip(posts, metrics):
            prev = (previous or {}).get(str(post.get("post_url") or ""))
            prev_at = prev.get("captured_at") if prev else None
            hours = (ref - prev_at).total_seconds() / 3600.0 if isinstance(prev_at, datetime) else 0.0
            if not prev or hours < RECENT_MIN_INTERVAL_HOURS:
                recent.append(None)
                continue
            prev_metric = cls.growth_metric(prev, use_views=use_views)
            delta = metric - prev_metric
            recent.append(
                {
                    "recent_delta": delta,
                    "recent_growth_pct": round(delta / prev_metric * 100.0, 1) if prev_metric > 0 else None,
                    "recent_interval_hours": round(hours, 1),
                    "_delta_per_day": delta / (hours / 24.0),
                }
            )
        positive_daily = [r["_delta_per_day"] for r in recent if r and r["_delta_per_day"] > 0]
        recent_baseline = median(positive_daily) if len(positive_daily) >= BREAKOUT_MIN_SAMPLE else None
        if recent_baseline is not None:
            typical = median(positive) if positive else 0
            recent_baseline = max(recent_baseline, typical * RECENT_BASELINE_FLOOR_PCT_PER_DAY / 100.0)

        out: list[dict[str, Any]] = []
        for post, metric, rec in zip(posts, metrics, recent):
            pub = cls._parse_published(post.get("published_at"))
            age_days = max(1.0, (ref - pub).total_seconds() / 86400.0) if pub else None
            views = int(post.get("views") or 0)
            reactions = int(post.get("likes") or 0) + int(post.get("comments") or 0) + int(post.get("shares") or 0)
            out.append(
                {
                    **post,
                    "shares": int(post.get("shares") or 0),
                    "growth_basis": "views" if use_views else "reactions",
                    "views_per_day": round(metric / age_days, 1) if age_days else None,
                    "breakout_ratio": round(metric / baseline, 2) if baseline else None,
                    "engagement_rate_pct": round(reactions / views * 100.0, 2) if views > 0 else None,
                    "recent_delta": rec["recent_delta"] if rec else None,
                    "recent_growth_pct": rec["recent_growth_pct"] if rec else None,
                    "recent_interval_hours": rec["recent_interval_hours"] if rec else None,
                    "recent_growth_ratio": (
                        round(rec["_delta_per_day"] / recent_baseline, 2)
                        if rec
                        and recent_baseline
                        and rec["_delta_per_day"] > 0
                        and (rec["recent_growth_pct"] or 0) >= RECENT_MIN_GROWTH_PCT
                        else None
                    ),
                }
            )
        return out

    @staticmethod
    def breakout_score(post: Any) -> float:
        """급성장 판정 점수 — 누적 배수와 최근 증가 배수 중 큰 값."""
        return max(
            float(_post_field(post, "breakout_ratio", 0) or 0),
            float(_post_field(post, "recent_growth_ratio", 0) or 0),
        )

    @classmethod
    def rank_breakout_posts(
        cls,
        *,
        posts: list[dict[str, Any]],
        period_start: date,
        period_end: date,
        limit: int = 3,
        now: datetime | None = None,
        previous: dict[str, dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """계정 평소 대비 BREAKOUT_MIN_RATIO 배 이상인 게시물을 배수 순으로 고른다.

        누적 수치(기간 내 중앙값 대비) 또는 최근 증가(직전 수집 대비 하루 평균 증가량의 중앙값 대비) 중 큰 배수로 판정.
        """
        in_range: list[dict[str, Any]] = []
        for post in posts:
            pub = cls._parse_published(post.get("published_at"))
            if not cls.is_within_period(pub, period_start, period_end):
                continue
            in_range.append({**post, "published_at": pub})
        annotated = cls.annotate_growth_metrics(in_range, now=now, previous=previous)
        picked = [p for p in annotated if cls.breakout_score(p) >= BREAKOUT_MIN_RATIO]
        picked.sort(key=lambda p: (cls.breakout_score(p), p.get("views_per_day") or 0), reverse=True)
        out: list[dict[str, Any]] = []
        for idx, item in enumerate(picked[:limit], start=1):
            platform = str(item.get("platform") or "INSTAGRAM").upper()
            views = int(item.get("views") or 0)
            likes = int(item.get("likes") or 0)
            comments = int(item.get("comments") or 0)
            out.append(
                {
                    **item,
                    "platform": platform,
                    "views": views,
                    "likes": likes,
                    "comments": comments,
                    "engagement_score": round(
                        cls.compute_engagement_score(platform=platform, views=views, likes=likes, comments=comments), 2
                    ),
                    "is_creator_collab": bool(
                        item.get("is_creator_collab") or cls.detect_creator_collab(str(item.get("caption") or ""))
                    ),
                    "rank_order": idx,
                }
            )
        return out

    @classmethod
    def rank_top_posts(
        cls,
        *,
        posts: list[dict[str, Any]],
        period_start: date,
        period_end: date,
        limit: int = 5,
        brand_keywords: list[str] | None = None,
        now: datetime | None = None,
        previous: dict[str, dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        in_range: list[dict[str, Any]] = []
        for post in posts:
            pub = post.get("published_at")
            if isinstance(pub, str):
                try:
                    pub = datetime.fromisoformat(pub.replace("Z", "+00:00")).replace(tzinfo=None)
                except ValueError:
                    pub = None
            if not cls.is_within_period(pub, period_start, period_end):
                continue

            views = int(post.get("views") or 0)
            likes = int(post.get("likes") or 0)
            comments = int(post.get("comments") or 0)
            platform = str(post.get("platform") or "INSTAGRAM").upper()
            score = cls.compute_engagement_score(
                platform=platform, views=views, likes=likes, comments=comments
            )
            caption = str(post.get("caption") or "")
            is_collab = bool(
                post.get("is_creator_collab")
                or cls.detect_creator_collab(caption, brand_keywords)
            )
            enriched = {
                **post,
                "platform": platform,
                "published_at": pub,
                "views": views,
                "likes": likes,
                "comments": comments,
                "engagement_score": round(score, 2),
                "is_creator_collab": is_collab,
            }
            in_range.append(enriched)

        # 정렬 기준(누적 반응 지수)은 그대로 두고, 급성장 지표만 함께 붙인다
        in_range = cls.annotate_growth_metrics(in_range, now=now, previous=previous)
        in_range.sort(key=lambda p: p["engagement_score"], reverse=True)
        top_n = in_range[:limit]
        for idx, item in enumerate(top_n, start=1):
            item["rank_order"] = idx
        return top_n

    @staticmethod
    def analyze_sns_anomalies(
        posts: list[Any],
        *,
        follower_count: int | None = None,
    ) -> dict[str, Any]:
        """Compute engagement-rate ratios, follower view multiples, and paid-ad/collab skew signals."""
        per_post: list[dict[str, Any]] = []
        total_views = 0
        total_likes = 0
        total_comments = 0
        paid_ad_post_count = 0
        collab_views = 0
        collab_list: list[int] = []
        direct_list: list[int] = []

        for idx, post in enumerate(posts, start=1):
            views = int(_post_field(post, "views", 0) or 0)
            likes = int(_post_field(post, "likes", 0) or 0)
            comments = int(_post_field(post, "comments", 0) or 0)
            is_collab = bool(_post_field(post, "is_creator_collab", False))
            platform = str(_post_field(post, "platform", "INSTAGRAM") or "INSTAGRAM").upper()
            rank_order = int(_post_field(post, "rank_order", idx) or idx)

            total_views += views
            total_likes += likes
            total_comments += comments
            if is_collab:
                collab_views += views
                collab_list.append(views)
            else:
                direct_list.append(views)

            if views <= 0:
                continue

            like_to_view_pct = round((likes / views) * 100.0, 3)
            comment_to_view_pct = round((comments / views) * 100.0, 3)
            engagement_rate_pct = round(((likes + comments) / views) * 100.0, 3)
            views_to_followers_ratio = (
                round(views / follower_count, 2)
                if follower_count and follower_count > 0
                else None
            )
            paid_ad_suspected = bool(views >= 50_000 and engagement_rate_pct < 0.1)
            if paid_ad_suspected:
                paid_ad_post_count += 1

            per_post.append(
                {
                    "rank_order": rank_order,
                    "platform": platform,
                    "views": views,
                    "likes": likes,
                    "comments": comments,
                    "like_to_view_pct": like_to_view_pct,
                    "comment_to_view_pct": comment_to_view_pct,
                    "engagement_rate_pct": engagement_rate_pct,
                    "views_to_followers_ratio": views_to_followers_ratio,
                    "paid_ad_suspected": paid_ad_suspected,
                    "is_creator_collab": is_collab,
                }
            )

        avg_engagement_rate_pct = (
            round(((total_likes + total_comments) / total_views) * 100.0, 3)
            if total_views > 0
            else 0.0
        )
        collab_view_share_pct = (
            round((collab_views / total_views) * 100.0, 1) if total_views > 0 else 0.0
        )
        direct_avg_views = (
            round(sum(direct_list) / len(direct_list), 1) if direct_list else 0.0
        )
        collab_avg_views = (
            round(sum(collab_list) / len(collab_list), 1) if collab_list else 0.0
        )

        if paid_ad_post_count > 0:
            account_archetype = "유료 부스팅·광고 노출 중심형"
        elif collab_view_share_pct >= 70.0 and collab_avg_views > direct_avg_views * 3:
            account_archetype = "크리에이터 협업 편중형"
        else:
            account_archetype = "오가닉·브랜드 콘텐츠 균형형"

        if not posts or total_views == 0:
            diagnostic_summary = ""
        elif paid_ad_post_count > 0:
            diagnostic_summary = (
                f"고조회(5만+)·저참여(ER 0.1% 미만) 게시물 {paid_ad_post_count}건 탐지 "
                f"(평균 참여율 {avg_engagement_rate_pct:.2f}% → 유료 광고 노출 의존 의심)"
            )
        elif account_archetype == "크리에이터 협업 편중형":
            diagnostic_summary = (
                f"크리에이터 협업 조회 비중 {collab_view_share_pct:.1f}% "
                f"(협업 평균 {collab_avg_views:,.0f}회 vs 직접 {direct_avg_views:,.0f}회 → 협업 편중)"
            )
        else:
            diagnostic_summary = (
                f"총 조회 {total_views:,}회, 평균 참여율 {avg_engagement_rate_pct:.2f}%로 "
                "오가닉 반응 균형 유지"
            )

        return {
            "total_views": total_views,
            "avg_engagement_rate_pct": avg_engagement_rate_pct,
            "paid_ad_post_count": paid_ad_post_count,
            "collab_view_share_pct": collab_view_share_pct,
            "direct_avg_views": direct_avg_views,
            "collab_avg_views": collab_avg_views,
            "account_archetype": account_archetype,
            "diagnostic_summary": diagnostic_summary,
            "per_post_metrics": per_post,
        }

    @staticmethod
    def analyze_three_way_hashtags(
        *,
        own_posts: list[Any],
        comp_posts: list[Any],
        sources: list[Any],
        brand_name: str,
        competitor_names: list[str],
        product_name: str,
    ) -> dict[str, Any]:
        """Classify hashtags & behavioral/format tokens into Own vs Competitor vs Behavior Trends."""
        own_counts: Counter[str] = Counter()
        comp_counts: Counter[str] = Counter()
        behavior_counts: Counter[str] = Counter()

        brand_tokens = {
            t.lower()
            for t in re.split(r"[\s·/|]+", f"{brand_name} {product_name}")
            if len(t.strip()) >= 2
        }
        if brand_name.strip():
            brand_tokens.add(brand_name.strip().lower())

        comp_tokens: set[str] = set()
        for cname in competitor_names:
            for t in re.split(r"[\s·/|]+", cname or ""):
                if len(t.strip()) >= 2:
                    comp_tokens.add(t.strip().lower())

        texts: list[str] = []
        own_captions: list[str] = []
        for p in own_posts:
            cap = str(_post_field(p, "caption", "") or "")
            if cap:
                texts.append(cap)
                own_captions.append(cap)
        for p in comp_posts:
            cap = str(_post_field(p, "caption", "") or "")
            if cap:
                texts.append(cap)
        for s in sources:
            t = str(getattr(s, "title", "") or "")
            c = str(getattr(s, "content", "") or "")
            if t or c:
                texts.append(f"{t} {c}")

        collab_ignore = {"광고", "협찬", "유료광고", "제공", "체험단", "ad", "sponsored"}
        for text in texts:
            seen_tags_in_doc: set[str] = set()
            for raw_tag in HASHTAG_RE.findall(text):
                tag = raw_tag.strip()
                tag_l = tag.lower()
                if tag_l in collab_ignore or len(tag) < 2:
                    continue
                seen_tags_in_doc.add(tag_l)
                if any(bt in tag_l for bt in brand_tokens):
                    own_counts[tag] += 1
                elif any(ct in tag_l for ct in comp_tokens):
                    comp_counts[tag] += 1
                else:
                    behavior_counts[tag] += 1

            text_l = text.lower()
            for ftok in BEHAVIOR_FORMAT_TOKENS:
                if ftok in text_l and ftok not in seen_tags_in_doc:
                    if not any(bt in ftok for bt in brand_tokens) and not any(
                        ct in ftok for ct in comp_tokens
                    ):
                        behavior_counts[ftok] += 1

        def _format_bucket(counter: Counter[str]) -> list[dict[str, Any]]:
            total = sum(counter.values()) or 1
            return [
                {
                    "tag": f"#{tag}",
                    "count": cnt,
                    "share_pct": round((cnt / total) * 100.0, 1),
                }
                for tag, cnt in counter.most_common(8)
            ]

        behavior_list = _format_bucket(behavior_counts)
        top_format_words = [item["tag"].lstrip("#").lower() for item in behavior_list[:5]]
        check_words = set(top_format_words) | set(BEHAVIOR_FORMAT_TOKENS)

        if own_captions:
            aligned_cnt = sum(
                1
                for cap in own_captions
                if any(w in cap.lower() for w in check_words)
            )
            owned_alignment_pct = round((aligned_cnt / len(own_captions)) * 100.0, 1)
        else:
            owned_alignment_pct = 0.0

        top_beh_label = ", ".join(item["tag"] for item in behavior_list[:3]) or "실사용, 장면형"
        if not own_captions:
            gap_diag = f"소비자 행동, 장면 트렌드는 {top_beh_label} 중심"
        elif owned_alignment_pct < 35.0:
            gap_diag = (
                f"행동, 장면 트렌드({top_beh_label}) 대비 자사 콘텐츠 반영률 {owned_alignment_pct:.1f}% 저조, "
                "실사용 숏폼 포맷 전환 시급"
            )
        else:
            gap_diag = (
                f"행동, 장면 트렌드({top_beh_label})와 자사 콘텐츠 포맷 일치율 {owned_alignment_pct:.1f}% 수준 유지"
            )

        return {
            "own_tags": _format_bucket(own_counts),
            "competitor_tags": _format_bucket(comp_counts),
            "behavior_trend_tags": behavior_list,
            "owned_format_alignment_pct": owned_alignment_pct,
            "format_gap_diagnosis": gap_diag,
        }

    @staticmethod
    def summarize_post_fallback(
        post: Any,
        *,
        followers: int | None = None,
        transcript: str | None = None,
    ) -> dict[str, str]:
        """캡션, 자막, 정량 지표만으로 영상/게시물의 내용 요약과 흥행 요인을 명사 종결로 생성한다."""
        raw_caption = str(_post_field(post, "caption", "") or "")
        cleaned = re.sub(r"https?://\S+", " ", raw_caption)
        cleaned = re.sub(r"#[0-9A-Za-z가-힣_]+", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        transcript_clean = re.sub(r"\s+", " ", str(transcript or "")).strip()

        summary_src = cleaned or transcript_clean
        if summary_src:
            # 첫 문장 또는 44자 이내 핵심구 추출
            first_part = re.split(r"[.!?\n]| — ", summary_src)[0].strip()
            content_summary = first_part if len(first_part) <= 44 else first_part[:42].rstrip() + "…"
        else:
            brand = str(_post_field(post, "brand_label", "") or "")
            plat = str(_post_field(post, "platform", "SNS") or "SNS")
            content_summary = f"{brand} {plat} 공식 게시물 (세부 본문 미기재)"

        views = int(_post_field(post, "views", 0) or 0)
        likes = int(_post_field(post, "likes", 0) or 0)
        comments = int(_post_field(post, "comments", 0) or 0)
        is_collab = bool(_post_field(post, "is_creator_collab", False))
        lower_cap = raw_caption.lower()
        has_ad = any(m in lower_cap for m in ("#광고", "#협찬", "#유료광고", "#ad", "paid_partnership"))
        matched_formats = [tok for tok in BEHAVIOR_FORMAT_TOKENS if tok in lower_cap][:2]

        er_pct = round(((likes + comments) / views) * 100.0, 2) if views > 0 else 0.0
        v_ratio = (views / followers) if (views > 0 and followers and followers > 0) else None

        reason_parts: list[str] = []
        if is_collab or has_ad:
            reason_parts.append("크리에이터 협업, 광고 집행")
        if views >= 50_000 and er_pct < 0.1:
            reason_parts.append(f"대규모 노출 대비 낮은 반응률({er_pct:.2f}%), 광고 부스팅 중심")
        elif views > 0 and er_pct >= 1.5:
            reason_parts.append(f"높은 참여 반응률({er_pct:.2f}%) 기반 자연 확산")
        elif v_ratio is not None and v_ratio >= 5.0:
            reason_parts.append(f"팔로워 대비 {v_ratio:.1f}배 조회 도달")
        elif likes > 0 and views == 0:
            reason_parts.append(f"좋아요 {likes:,}건 중심 팬덤 공감 반응")

        if matched_formats:
            fmt_txt = ", ".join(matched_formats)
            if reason_parts:
                reason_parts.append(f"{fmt_txt} 포맷 호응")
            else:
                reason_parts.append(f"{fmt_txt} 소재 및 비주얼 집중")

        if not reason_parts:
            if comments >= 20:
                reason_parts.append(f"댓글 {comments:,}건 기반 자발적 관심 집중")
            elif views > 0:
                reason_parts.append(f"반응률 {er_pct:.2f}% 수준 채널 노출 성과")
            else:
                reason_parts.append("공식 채널 브랜드 메시지 노출 성과")

        why_trending = ", ".join(reason_parts[:2])
        if len(why_trending) > 52:
            why_trending = why_trending[:50].rstrip(", ") + "…"
        return {
            "content_summary": content_summary,
            "why_trending": why_trending,
        }
