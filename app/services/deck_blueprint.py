from __future__ import annotations

from app.models.collection import DataLabSeries, MediaAsset, RawSourceItem, SnsTopPost
from app.models.factbook import FactItem, SlideDraft
from app.models.project import Project
from app.schemas.common import SectionCode, SummarySplitMode
from app.services.evidence_map import refresh_evidence_map
from app.services.project_labels import market_label
from app.services.deck_sections import (
    _fmt_kr_num,
    attach_verified_source_urls,
    build_competitor_section_slides,
    build_consumer_section_slides,
    build_market_section_slides,
    build_own_section_slides,
    build_section5_slides,
    build_trend_benchmark_section_slides,
    clean_slide_text,
    facts_to_bullets,
    format_post_metrics_caption,
    polish_korean_ppt_style,
    recompute_index_slide,
    sanitize_slide_draft,
    smart_truncate,
)

__all__ = [
    "attach_verified_source_urls",
    "build_deterministic_deck",
    "build_section5_slides",
    "clean_slide_text",
    "facts_to_bullets",
    "format_post_metrics_caption",
    "polish_korean_ppt_style",
    "recompute_index_slide",
    "sanitize_slide_draft",
    "smart_truncate",
]


def build_deterministic_deck(
    *,
    project: Project,
    sources: list[RawSourceItem],
    facts: list[FactItem],
    datalab_series: list[DataLabSeries],
    sns_posts: list[SnsTopPost],
    media_assets: list[MediaAsset],
    split_mode: SummarySplitMode,
    creative: dict | None = None,
) -> list[SlideDraft]:
    """Build a high-density 36~42 slide multi-section deck with INDEX, section dividers, and verified links."""
    asset_by_id = {a.id: a for a in media_assets}
    facts_by_sec: dict[str, list[FactItem]] = {}
    for f in facts:
        facts_by_sec.setdefault(f.section_code, []).append(f)

    own_dl = [
        s for s in datalab_series if s.owner_type == "OWN" and s.metric_type == "SEARCH_TREND"
    ]
    search_dl = [s for s in datalab_series if s.metric_type == "SEARCH_TREND"]
    collab_label = f"{project.brand_name} 협업"
    # 급성장(BREAKOUT) 게시물은 전용 장표에만 쓴다 — 기존 TOP 5·협업·인사이트 장표는 누적 TOP 만 본다
    all_sns_posts = sns_posts
    breakout_sns = [p for p in all_sns_posts if getattr(p, "rank_kind", None) == "BREAKOUT"]
    keyword_sns = [p for p in all_sns_posts if getattr(p, "rank_kind", None) == "KEYWORD"]
    sns_posts = [p for p in all_sns_posts if getattr(p, "rank_kind", None) in (None, "TOP")]
    own_breakout = [p for p in breakout_sns if p.owner_type == "OWN" and p.brand_label != collab_label]
    comp_breakout = [p for p in breakout_sns if p.owner_type == "COMPETITOR" and p.brand_label != collab_label]
    own_sns = [
        p for p in sns_posts if p.owner_type == "OWN" and p.brand_label != collab_label
    ]
    comp_sns = [
        p for p in sns_posts if p.owner_type == "COMPETITOR" and p.brand_label != collab_label
    ]
    collab_sns = [
        p
        for p in sns_posts
        if p.owner_type == "OWN" and (p.is_creator_collab or p.brand_label == collab_label)
    ][:6]
    profile_sources = [
        s for s in sources if (s.metadata_json or {}).get("is_account_profile")
    ]

    comp_names = (
        ", ".join(f"{c.brand_name} {c.product_name}".strip() for c in project.competitors)
        or "주요 경쟁군"
    )
    dl_note = (
        own_dl[0].methodology_note
        if own_dl
        else f"출처: 네이버 데이터랩 ({project.period_start}~{project.period_end})"
    )

    slides: list[SlideDraft] = []
    order = 1

    # ── 0-0. COVER (앞장 표지) ──────────────────────────────────────────────
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.OVERVIEW.value,
            slide_order=order,
            slide_type="COVER",
            title=project.name[:90],
            headcopy=f"{project.brand_name} {project.product_name} 시장·경쟁·소비자 팩트북",
            kpi_cards_json=[
                {
                    "label": "분석 대상",
                    "value": f"{project.brand_name} · {project.product_name}",
                    "delta": project.industry_category,
                    "basis": None,
                },
                {
                    "label": "조사 기간",
                    "value": f"{project.period_start} ~ {project.period_end}",
                    "delta": f"경쟁 {len(project.competitors)}종",
                    "basis": None,
                },
                {
                    "label": "주요 경쟁사",
                    "value": comp_names[:30],
                    "delta": project.industry_category,
                    "basis": None,
                },
            ],
            table_json=None,
            bullets_json=[],
            footnote="PTKOREA",
        )
    )
    order += 1

    # ── 0-1. INDEX (populated dynamically after all slides assemble) ──────────
    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.OVERVIEW.value,
            slide_order=order,
            slide_type="INDEX",
            title="목차",
            headcopy=f"{project.brand_name} {project.product_name} 팩트북 목차",
            kpi_cards_json=[],
            table_json={"headers": ["PART", "핵심 분석 영역", "장표 수", "페이지"], "rows": []},
            bullets_json=[],
            footnote=f"{project.brand_name} · {project.product_name} ({project.period_start} ~ {project.period_end})",
        )
    )
    order += 1

    # ── 0. EXECUTIVE SUMMARY ────────────────────────────────────────────────
    exec_kpis: list[dict[str, Any]] = []
    if own_dl:
        exec_kpis.append(
            {
                "label": "자사 검색 점유율(SoS)",
                "value": f"{own_dl[0].share_of_search_pct:.1f}%",
                "delta": f"전기 대비 {own_dl[0].growth_rate_pct:+.1f}%",
                "basis": "경쟁군 대비",
            }
        )
    if own_sns:
        top_post = own_sns[0]
        exec_kpis.append(
            {
                "label": "대표 SNS 최고 반응",
                "value": f"조회 {_fmt_kr_num(top_post.views)}" if top_post.views > 0 else f"좋아요 {_fmt_kr_num(top_post.likes)}",
                "delta": top_post.platform,
                "basis": "기간 내 TOP 1",
            }
        )
    labeled_consumer = [
        f for f in facts_by_sec.get(SectionCode.CONSUMER.value, []) if f.category_tag in {"POSITIVE", "NEGATIVE"}
    ]
    if len(labeled_consumer) >= 3:
        pos_c = sum(1 for f in labeled_consumer if f.category_tag == "POSITIVE")
        exec_kpis.append(
            {
                "label": "소비자 긍정 VOC 비중",
                "value": f"{(pos_c / len(labeled_consumer)) * 100:.0f}%",
                "delta": "긍정·부정 발화 기준",
                "basis": "커뮤니티·블로그",
            }
        )

    def _sec_one_liner(sec_code: str, fallback: str) -> str:
        sec_f = facts_by_sec.get(sec_code, [])
        if sec_f:
            return smart_truncate(polish_korean_ppt_style(sec_f[0].claim_text), 70)
        return fallback

    slides.append(
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.OVERVIEW.value,
            slide_order=order,
            slide_type="OVERVIEW",
            title="0. 핵심 요약",
            headcopy=f"{project.brand_name} {project.product_name} 핵심 현황 및 전략 인사이트 요약",
            kpi_cards_json=exec_kpis,
            table_json={
                "headers": ["핵심 영역", "주요 현황 및 인사이트"],
                "rows": [
                    ["1. 자사", _sec_one_liner(SectionCode.OWN.value, f"{project.brand_name} {project.product_name} 검색·SNS 반응 현황")],
                    ["2. 시장", _sec_one_liner(SectionCode.MARKET.value, f"{market_label(project)} 수요 흐름 및 유통 환경 변화")],
                    ["3. 경쟁", _sec_one_liner(SectionCode.COMPETITOR.value, f"주요 경쟁사({comp_names[:24]}) 대비 차별점 비교")],
                    ["4. 소비자", _sec_one_liner(SectionCode.CONSUMER.value, "실사용자 핵심 구매 기준(KBF) 및 자사 반응 원인 파악")],
                    ["5. 트렌드 동향", _sec_one_liner(SectionCode.TREND_BENCHMARK.value, "유사 타겟·카테고리 타 브랜드 성공 사례 및 적용 방향")],
                ],
            },
            bullets_json=[
                {
                    "claim": f"{project.brand_name} {project.product_name} 중심의 자사·경쟁 핵심 격차 식별 및 차별화 포인트 도출",
                    "evidence_quote": None,
                    "source_name": None,
                    "source_url": None,
                    "fact_id": None,
                },
                {
                    "claim": "검색 데이터·SNS 고반응 포맷·소비자 VOC 교차 검증을 통한 실효성 높은 캠페인 방향 제언",
                    "evidence_quote": None,
                    "source_name": None,
                    "source_url": None,
                    "fact_id": None,
                },
            ],
            footnote=f"조사 범위: {project.brand_name} {project.product_name} | 주요 경쟁사: {comp_names[:42]} | 기간: {project.period_start}~{project.period_end}",
        )
    )
    order += 1

    # ── 1~4. CORE SECTIONS ───────────────────────────────────────────────────
    own_slides, order = build_own_section_slides(
        project=project,
        sources=sources,
        facts_by_sec=facts_by_sec,
        own_dl=own_dl,
        own_sns=own_sns,
        collab_sns=collab_sns,
        profile_sources=profile_sources,
        asset_by_id=asset_by_id,
        start_order=order,
        own_breakout=own_breakout,
    )
    slides.extend(own_slides)

    market_slides, order = build_market_section_slides(
        project=project,
        facts_by_sec=facts_by_sec,
        search_dl=search_dl,
        dl_note=dl_note,
        start_order=order,
    )
    slides.extend(market_slides)

    comp_slides, order = build_competitor_section_slides(
        project=project,
        sources=sources,
        facts=facts,
        facts_by_sec=facts_by_sec,
        search_dl=search_dl,
        sns_posts=sns_posts,
        comp_sns=comp_sns,
        asset_by_id=asset_by_id,
        dl_note=dl_note,
        start_order=order,
        comp_breakout=comp_breakout,
    )
    slides.extend(comp_slides)

    cons_slides, order = build_consumer_section_slides(
        project=project,
        sources=sources,
        facts_by_sec=facts_by_sec,
        start_order=order,
        own_sns=own_sns,
        comp_sns=comp_sns,
    )
    slides.extend(cons_slides)

    trend_slides, order = build_trend_benchmark_section_slides(
        project=project,
        sources=sources,
        facts_by_sec=facts_by_sec,
        start_order=order,
        own_sns=own_sns,
        comp_sns=comp_sns,
        keyword_sns=keyword_sns,
        asset_by_id=asset_by_id,
        all_sns=all_sns_posts,
        creative=creative,
    )
    slides.extend(trend_slides)

    # ── 6. SUMMARY, AS-IS->TO-BE, DATA GAP, APPENDIX ─────────────────────────
    sec5 = build_section5_slides(
        project=project,
        sources=sources,
        facts=facts,
        datalab_series=datalab_series,
        non_summary_slides=slides,
        split_mode=split_mode,
        start_order=order,
    )
    slides.extend(sec5)

    recompute_index_slide(slides)
    attach_verified_source_urls(slides, sources, all_sns_posts, facts)
    refresh_evidence_map(slides, sources, facts)
    return [sanitize_slide_draft(s) for s in slides]
