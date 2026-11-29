from __future__ import annotations

from collections import Counter
from datetime import date, datetime
import re
from typing import Any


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

    @classmethod
    def rank_top_posts(
        cls,
        *,
        posts: list[dict[str, Any]],
        period_start: date,
        period_end: date,
        limit: int = 5,
        brand_keywords: list[str] | None = None,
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
            diagnostic_summary = "조회수·참여율 교차 판별을 위한 게시물 표본 부족"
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

        top_beh_label = ", ".join(item["tag"] for item in behavior_list[:3]) or "실사용·장면형"
        if not own_captions:
            gap_diag = f"소비자 행동 트렌드({top_beh_label}) 대비 자사 채널 포맷 표본 부족으로 추가 점검 필요"
        elif owned_alignment_pct < 35.0:
            gap_diag = (
                f"행동·장면 트렌드({top_beh_label}) 대비 자사 콘텐츠 반영률 {owned_alignment_pct:.1f}%로 낮아 "
                "실사용 숏폼 포맷 전환 시급"
            )
        else:
            gap_diag = (
                f"행동·장면 트렌드({top_beh_label})와 자사 콘텐츠 포맷 일치율 {owned_alignment_pct:.1f}% 수준 유지"
            )

        return {
            "own_tags": _format_bucket(own_counts),
            "competitor_tags": _format_bucket(comp_counts),
            "behavior_trend_tags": behavior_list,
            "owned_format_alignment_pct": owned_alignment_pct,
            "format_gap_diagnosis": gap_diag,
        }
