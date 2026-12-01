"""#39 장표별 표·그래프 형태 정리 — 중복 표·KPI 제거, 고정 문구 제거, 새 시각화 검증 (가명 브랜드 사용)."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from pptx import Presentation

from app.models.collection import DataLabSeries, RawSourceItem, SnsTopPost
from app.models.factbook import SlideDraft
from app.models.project import CompetitorTarget, Project
from app.schemas.common import SectionCode, SummarySplitMode
from app.services.deck_blueprint import build_deterministic_deck
from app.services.deck_sections import sanitize_slide_draft
from app.services.deck_synthesizer import DeckSynthesizer, _sanitize_year_series
from app.services.ppt_renderer.chart_builder import (
    build_consumer_sentiment_chart,
    build_market_size_series_chart,
    build_press_brand_topic_chart,
    build_price_discount_chart,
)
from app.services.ppt_renderer.renderer import PPTXRenderer


def _project() -> Project:
    proj = Project(
        id="proj-layout-39",
        name="알파브랜드 러닝화 팩트북",
        brand_name="알파브랜드",
        product_name="쿠션 러닝화",
        industry_category="스포츠/러닝화",
        analysis_track="MARKET_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 25),
    )
    proj.competitors = [
        CompetitorTarget(project_id=proj.id, brand_name="베타브랜드", product_name="레이싱화", display_order=0),
        CompetitorTarget(project_id=proj.id, brand_name="감마브랜드", product_name="트레일화", display_order=1),
    ]
    return proj


def _news(brand: str, title: str, topic: str, day: int) -> RawSourceItem:
    return RawSourceItem(
        project_id="proj-layout-39",
        section_code=SectionCode.COMPETITOR.value,
        provider="APIFY",
        channel="news_press",
        title=title,
        content=f"{brand} 관계자는 밝혔다.",
        source_url=f"https://news.example.com/{brand}/{day}",
        metadata_json={"brand_name": brand, "published_date_raw": f"2026-10-{day:02d}", "topic_tag": topic},
    )


def _voc(brand: str, sentiment: str, channel: str, idx: int) -> RawSourceItem:
    return RawSourceItem(
        project_id="proj-layout-39",
        section_code=SectionCode.CONSUMER.value,
        provider="APIFY",
        channel=channel,
        title=f"{brand} 러닝화 후기 {idx}",
        content=f"{brand} 쿠션감 후기 {idx}",
        source_url=f"https://community.example.com/{brand}/{idx}",
        evidence_quote=f"{brand} 착화감 관련 실사용 발화 {idx}",
        sentiment=sentiment,
    )


def _fixture() -> tuple[Project, list[RawSourceItem], list[DataLabSeries], list[SnsTopPost]]:
    project = _project()
    sources: list[RawSourceItem] = [
        _news("알파브랜드", "알파브랜드 쿠션 러닝화 신제품 출시", "신제품 출시", 3),
        _news("알파브랜드", "알파브랜드 러닝 크루 팝업 오픈", "팝업·체험", 9),
        _news("베타브랜드", "베타브랜드 레이싱화 선수 협업", "협업·콜라보", 11),
        _news("베타브랜드", "베타브랜드 3분기 실적 발표", "실적·경영", 15),
        _news("감마브랜드", "감마브랜드 트레일 시리즈 출시", "신제품 출시", 20),
        RawSourceItem(
            project_id=project.id,
            section_code=SectionCode.OWN.value,
            provider="SCRAPECREATORS",
            channel="instagram",
            author="alpha_run",
            title="알파브랜드 공식 인스타그램",
            content="러닝 커뮤니티 운영 공식 계정 소개글",
            source_url="https://instagram.com/alpha_run",
            metadata_json={"is_account_profile": True, "owner_type": "OWN", "platform": "INSTAGRAM", "followers": 128000},
        ),
        RawSourceItem(
            project_id=project.id,
            section_code=SectionCode.COMPETITOR.value,
            provider="SCRAPECREATORS",
            channel="instagram",
            author="beta_run",
            title="베타브랜드 공식 인스타그램",
            content="경쟁사 계정 소개글",
            source_url="https://instagram.com/beta_run",
            metadata_json={"is_account_profile": True, "owner_type": "COMPETITOR", "platform": "INSTAGRAM", "followers": 90000},
        ),
        RawSourceItem(
            project_id=project.id,
            section_code=SectionCode.COMPETITOR.value,
            provider="PERPLEXITY",
            channel="perplexity_research",
            title="베타브랜드 인플루언서 협업 캠페인",
            content="베타브랜드는 크리에이터 협업 캠페인을 전개함",
            source_url="https://research.example.com/beta-collab",
        ),
    ]
    sources += [_voc("알파브랜드", "POSITIVE", "naver_blog", i) for i in range(4)]
    sources += [_voc("알파브랜드", "NEGATIVE", "theqoo", 10 + i) for i in range(2)]
    sources += [_voc("베타브랜드", "POSITIVE", "naver_cafe", 20)]

    dl = [
        DataLabSeries(
            project_id=project.id,
            metric_type="SEARCH_TREND",
            group_label=label,
            owner_type=owner,
            period_start=project.period_start,
            period_end=project.period_end,
            points_json=[{"period": "2026-09-01", "ratio": a}, {"period": "2026-10-01", "ratio": b}, {"period": "2026-11-01", "ratio": c}],
            share_of_search_pct=sos,
            growth_rate_pct=gr,
            peak_date="2026-10-01",
            peak_value=b,
            methodology_note="출처: 네이버 데이터랩 테스트",
        )
        for label, owner, a, b, c, sos, gr in (
            ("알파브랜드", "OWN", 40.0, 100.0, 70.0, 48.0, 12.0),
            ("베타브랜드", "COMPETITOR", 30.0, 45.0, 50.0, 32.0, -4.0),
            ("감마브랜드", "COMPETITOR", 10.0, 20.0, 25.0, 20.0, 8.0),
        )
    ]
    posts = [
        SnsTopPost(
            project_id=project.id,
            owner_type="OWN",
            brand_label="알파브랜드 협업",
            platform="INSTAGRAM",
            post_url="https://instagram.com/p/alpha-collab",
            caption="러닝 크리에이터와 함께한 10km 챌린지 #협찬",
            published_at=datetime(2026, 10, 2),
            views=120_000,
            likes=3_000,
            comments=120,
            engagement_score=10_000.0,
            rank_order=1,
            is_creator_collab=True,
        ),
    ]
    return project, sources, dl, posts


def _deck() -> tuple[Project, list[SlideDraft], list[DataLabSeries]]:
    project, sources, dl, posts = _fixture()
    deck = build_deterministic_deck(
        project=project,
        sources=sources,
        facts=[],
        datalab_series=dl,
        sns_posts=posts,
        media_assets=[],
        split_mode=SummarySplitMode.SPLIT_2,
    )
    return project, deck, dl


def _asset(slide: SlideDraft, asset_type: str) -> dict | None:
    return next((a for a in slide.visual_assets_json or [] if a.get("asset_type") == asset_type), None)


def test_duplicate_tables_and_internal_kpis_are_removed() -> None:
    _, deck, _ = _deck()
    by = {s.slide_type: s for s in deck}

    # 1-1: KPI 만 남기고 표 제거, 내부 집계 KPI(검증 팩트 n건) 없음
    assert by["OWN_PROFILE"].table_json is None
    assert not any("검증 팩트" in str(k.get("label")) for k in by["OWN_PROFILE"].kpi_cards_json or [])

    # 1-4: 자사 계정만, 'TOP n건'·소유 구분 열 없음
    ch = by["OWN_CHANNELS"].table_json or {}
    assert ch["headers"][:3] == ["플랫폼", "계정 핸들", "팔로워/구독자"]
    assert [r[1] for r in ch["rows"]] == ["@alpha_run"]

    # 1-8: 자사 장표에는 '브랜드' 열이 없다
    assert "브랜드" not in ((by["OWN_PRESS_ANALYSIS"].table_json or {}).get("headers") or [])
    assert len(by["OWN_PRESS_ANALYSIS"].kpi_cards_json or []) <= 2

    # 2-2 / 3-1 / 3-6 / 4-2 / 4-5: 차트·비주얼과 중복되는 표 제거
    for st in ("MARKET_DEMAND_TREND", "COMPETITOR_MATRIX", "COMPETITOR_MARKETING_6", "CONSUMER_VOC", "CONSUMER_TRENDS_SOCIAL"):
        assert by[st].table_json is None, st
    assert by["COMPETITOR_MATRIX"].kpi_cards_json == []
    assert by["CONSUMER_VOC"].kpi_cards_json == []

    # 2-2: 피크는 차트 주석으로
    trend = _asset(by["MARKET_DEMAND_TREND"], "DATALAB_TREND_CHART")
    assert trend and trend["metadata"]["peaks"]

    # 2-4: 가격대 열·고정 채널값 없음
    players = by["MARKET_PLAYERS"].table_json or {}
    assert "주요 가격대" not in players.get("headers", [])
    assert not any("자사몰·온라인" in str(c) for r in players.get("rows", []) for c in r)

    # 3-3: 수집 건수 KPI 와 플레이스홀더 행 없음
    detail = by["COMPETITOR_DETAIL"]
    assert not any("SNS TOP" in str(k.get("label")) for k in detail.kpi_cards_json or [])
    assert not any("수집 원문 기반" in str(c) for r in (detail.table_json or {}).get("rows", []) for c in r)


def test_misfit_charts_and_fixed_text_are_replaced() -> None:
    _, deck, _ = _deck()
    by = {s.slide_type: s for s in deck}

    # 2-1: 단위가 섞일 수 있는 시장 규모 막대 차트를 기본으로 두지 않는다
    assert not _asset(by["MARKET_OVERVIEW"], "HORIZONTAL_BAR_CHART")

    # 3-2: 가격 데이터 없이 '가격 격차' 를 말하지 않는다
    price = by["COMPETITOR_PRICE_TREND"]
    assert price.table_json is None
    assert "가격" not in price.title
    assert _asset(price, "POSITIONING_MAP_2X2")  # 3개 브랜드 → 2x2 맵

    # 3-5: 브랜드×주제 누적 막대 + 브랜드별 대표 헤드라인 1건씩
    press = by["COMPETITOR_PRESS"]
    stacked = _asset(press, "PRESS_BRAND_TOPIC_STACKED")
    assert stacked and stacked["metadata"]["topics"]
    rows = (press.table_json or {}).get("rows") or []
    brands_in_table = [r[0] for r in rows]
    assert len(brands_in_table) == len(set(brands_in_table)) == 3

    # 3-6: 칸별 근거 원문을 히트맵 메타데이터에 담는다
    heat = _asset(by["COMPETITOR_MARKETING_6"], "MARKETING_HEATMAP")
    beta_collab = next(
        sc for row in heat["metadata"]["rows"] if row["axis"] == "인플루언서 협업" for sc in row["scores"] if sc["brand"] == "베타브랜드"
    )
    assert beta_collab["evidence"][0]["source_url"]

    # 4-2: 채널 비중은 표 대신 막대
    kbf = _asset(by["CONSUMER_VOC"], "CONSUMER_KBF_CHART")
    assert "네이버 블로그" in {c["label"] for c in kbf["metadata"]["channels"]}

    # 4-3: '확인 필요' 같은 임시 문구 금지
    voices = by["CONSUMER_VOC_VOICES"].table_json or {}
    assert not any("확인 필요" in c or "보완 수집" in c for r in voices.get("rows", []) for c in r)

    # 4-4: '자사 시사점' 열에 VOC 건수가 들어가지 않고, 표본 수는 차트에 표시
    cmp_slide = by["CONSUMER_BRAND_COMPARE"]
    assert not any(str(r[-1]).startswith("VOC ") for r in (cmp_slide.table_json or {}).get("rows", []))
    sent = _asset(cmp_slide, "SENTIMENT_STACKED_BAR")
    beta = next(b for b in sent["metadata"]["brands"] if b["brand"] == "베타브랜드")
    assert beta["sample_size"] == 1 and beta["low_sample"] is True

    # 4-6·4-7 통합 (CONSUMER_BENCHMARK_DETAIL 이 없는지는 phase3 테스트가 본다)
    titles = [s.title for s in deck]
    assert not any(t.startswith("4-7.") for t in titles)


def test_synthesis_respects_layout_policy(tmp_path: Path) -> None:
    project, deck, dl = _deck()
    by = {s.slide_type: s for s in deck}
    DeckSynthesizer._apply_synthesis(
        deck,
        {
            "market_overview": {
                "headcopy": "국내 러닝화 시장 3년 연속 성장",
                "kpi_cards": [{"label": "국내 시장 규모", "value": "1.2조 원", "delta": "+8.0%", "basis": "가상기관·2025"}],
                "table": {"headers": ["구분", "수치", "기준"], "rows": [["국내", "1.2조 원", "2025"]]},
                "chart_items": [{"label": "2023", "value": 1.0}, {"label": "2024", "value": 1.1}, {"label": "2025", "value": 1.2}],
                "chart_unit": "조 원",
                "chart_title": "국내 러닝화 시장 규모",
            },
            "competitor_matrix": {
                "headcopy": "자사 검색 점유 우위",
                "kpi_cards": [{"label": "SoS", "value": "48%"}],
                "table": {"headers": ["구분", "자사"], "rows": [["SoS", "48%"]]},
            },
            "competitor_price_trend": {
                "headcopy": "경쟁사 대비 가격 프리미엄",
                "table": {
                    "headers": ["브랜드/모델", "규격·기준 가격", "포지션 특징"],
                    "rows": [["알파브랜드 쿠션 러닝화", "159,000원", "프리미엄"], ["베타브랜드 레이싱화", "189,000원", "선수용"]],
                },
            },
            "own_products_price": {
                "headcopy": "주력 라인 상시 할인",
                "table": {
                    "headers": ["라인업", "포지션", "정가 → 실판매가", "할인율"],
                    "rows": [["쿠션 러닝화", "주력", "15.9만원 → 12.9만원", "19%"]],
                },
                "price_discount_items": [{"label": "쿠션 러닝화", "list_price": 15.9, "sale_price": 12.9, "discount_pct": 19}],
            },
            "competitor_marketing_6": {
                "headcopy": "경쟁사 인플루언서 집중",
                "heatmap_scores": [
                    {"axis": axis, "scores": [{"brand": b, "score": 3, "note": "선수 협업 시리즈" if axis == "인플루언서 협업" else ""} for b in ("알파브랜드", "베타브랜드", "감마브랜드")]}
                    for axis in ("디지털 캠페인", "온라인 이벤트", "소셜 콘텐츠", "인플루언서 협업", "바이럴·커뮤니티", "미디어·PR")
                ],
            },
        },
        SummarySplitMode.SPLIT_2,
        project,
    )
    for s in deck:
        sanitize_slide_draft(s)

    mkt = by["MARKET_OVERVIEW"]
    series = _asset(mkt, "MARKET_SIZE_SERIES")
    assert series and [it["label"] for it in series["metadata"]["items"]] == ["2023", "2024", "2025"]
    assert mkt.table_json is None  # KPI 카드가 있으면 같은 수치의 표는 뺀다

    assert by["COMPETITOR_MATRIX"].table_json is None
    assert by["COMPETITOR_MATRIX"].kpi_cards_json == []

    price = by["COMPETITOR_PRICE_TREND"]
    assert price.table_json and "가격" in price.title  # 가격 데이터가 있을 때만 제목에서 가격을 말한다

    own_price = by["OWN_PRODUCTS_PRICE"]
    assert _asset(own_price, "PRICE_DISCOUNT_BAR")
    assert len((own_price.table_json or {}).get("headers") or []) == 2

    heat = _asset(by["COMPETITOR_MARKETING_6"], "MARKETING_HEATMAP")
    beta_collab = next(
        sc for row in heat["metadata"]["rows"] if row["axis"] == "인플루언서 협업" for sc in row["scores"] if sc["brand"] == "베타브랜드"
    )
    assert beta_collab["note"] == "선수 협업 시리즈"
    assert beta_collab["evidence"]  # 수집 근거는 LLM 재채점 후에도 유지

    out = tmp_path / "layout39.pptx"
    PPTXRenderer().render(project=project, slides=deck, datalab_series=dl, output_path=out)
    prs = Presentation(str(out))
    sub_9pt_runs = 0
    for slide in prs.slides:
        for sh in slide.shapes:
            frames = (
                [c.text_frame for r in sh.table.rows for c in r.cells]
                if getattr(sh, "has_table", False)
                else ([sh.text_frame] if getattr(sh, "has_text_frame", False) else [])
            )
            for tf in frames:
                for p in tf.paragraphs:
                    for r in p.runs:
                        size = (r.font.size or p.font.size)
                        if size is not None and size.pt < 8.95:
                            sub_9pt_runs += 1
    assert sub_9pt_runs == 0


def test_year_series_rejects_mixed_metrics() -> None:
    assert _sanitize_year_series([{"label": "글로벌", "value": 120}, {"label": "국내", "value": 1.2}]) == []
    assert _sanitize_year_series([{"label": "2024", "value": 1}]) == []
    assert len(_sanitize_year_series([{"label": "2025", "value": 2}, {"label": "2024", "value": 1}])) == 2


def test_new_chart_builders_render(tmp_path: Path) -> None:
    assert build_price_discount_chart(
        items=[{"label": "쿠션 러닝화", "list_price": 15.9, "sale_price": 12.9}],
        output_path=tmp_path / "dumbbell.png",
    )
    assert build_press_brand_topic_chart(
        rows=[{"brand": "알파브랜드", "counts": [2, 1]}, {"brand": "베타브랜드", "counts": [0, 3]}],
        topics=["신제품 출시", "협업·콜라보"],
        output_path=tmp_path / "stacked.png",
    )
    assert build_market_size_series_chart(
        items=[{"label": "2024", "value": 1.1}, {"label": "2025", "value": 1.2}],
        unit="조 원",
        output_path=tmp_path / "series.png",
    )
    assert build_consumer_sentiment_chart(
        positive=4,
        negative=2,
        neutral=1,
        channels=[{"label": "naver_blog", "value": 4, "share_pct": 57.1}],
        output_path=tmp_path / "voc.png",
    )
    assert all((tmp_path / f).exists() for f in ("dumbbell.png", "stacked.png", "series.png", "voc.png"))


def test_product_rows_use_spec_points_and_no_fixed_rows(tmp_path: Path) -> None:
    """#41 신제품 카드: 고정 일반론 행 없음, 스펙은 ' / ' 로 나눠 목록으로, 늘어난 빈 박스 없이 행 레이아웃."""
    from app.services.ppt_renderer.slide_builders import split_spec_points

    assert split_spec_points("자체 소재 락스킨 / 2.9kg 경량 / 평생 보증 / 추가") == ["자체 소재 락스킨", "2.9kg 경량", "평생 보증"]
    assert split_spec_points("내구·경량 단일 문장") == ["내구·경량 단일 문장"]

    project, deck, dl = _deck()
    by = {s.slide_type: s for s in deck}
    assert by["OWN_NEW_PRODUCTS"].table_json is None  # 근거 없는 고정 행 금지

    DeckSynthesizer._apply_synthesis(
        deck,
        {
            "own_new_products": {
                "headcopy": "쿠션·경량 투트랙",
                "table": {
                    "headers": ["라인업·신제품 (규격/용도)", "핵심 스펙·차별점(USP)", "타깃 고객·포지션", "출시 시기·가격대"],
                    "rows": [
                        ["쿠션 러닝화", "질소 주입 폼 / 248g 경량 / 6mm 드롭", "하프 마라톤 입문자", "2026-09 · 15.9만원"],
                        ["레이싱 플레이트", "카본 플레이트 / 198g", "기록 단축 러너", "-"],
                    ],
                },
            }
        },
        SummarySplitMode.SPLIT_2,
        project,
    )
    slide = sanitize_slide_draft(by["OWN_NEW_PRODUCTS"])
    assert slide.table_json and len(slide.table_json["headers"]) == 4

    out = tmp_path / "products41.pptx"
    PPTXRenderer().render(project=project, slides=[slide], datalab_series=dl, output_path=out)
    texts = [sh.text_frame.text for sh in Presentation(str(out)).slides[-1].shapes if getattr(sh, "has_text_frame", False)]
    joined = "\n".join(texts)
    assert "• 질소 주입 폼" in joined and "• 248g 경량" in joined and "• 6mm 드롭" in joined
    assert "2026-09 · 15.9만원" in joined
    assert "출시 시기·가격대" in joined  # 두 번째 제품은 '-' 라 라벨이 한 번만 나와야 함
    assert joined.count("출시 시기·가격대") == 1


def test_own_channel_cards_show_views_against_followers(tmp_path: Path) -> None:
    """#43 1-4 카드: 팔로워만이 아니라 인기 게시물 평균 조회·팔로워 대비 배수를 함께 보여준다."""
    from app.services.deck_sections import OWN_CHANNEL_HEADERS, own_channel_view_cells
    from app.services.ppt_renderer.channel_icons import normalize_channel_key

    def _post(v: int) -> SnsTopPost:
        return SnsTopPost(project_id="p", owner_type="OWN", brand_label="알파브랜드", platform="YOUTUBE", views=v)

    assert own_channel_view_cells([_post(31_000_000), _post(900_000), _post(0)], 9_500) == [
        "1,595만회", "1,679배", "인기 게시물 2건 · 최고 3,100만회",
    ]
    assert own_channel_view_cells([_post(5_000)], 128_000)[1] == "0.04배"
    assert own_channel_view_cells([], 100) == ["-", "-", "-"]
    assert normalize_channel_key("유튜브") == "youtube"
    assert normalize_channel_key("인스타그램") == "instagram"

    project = _project()
    draft = SlideDraft(
        project_id=project.id,
        section_code=SectionCode.OWN.value,
        slide_order=1,
        slide_type="OWN_CHANNELS",
        title="1-4. 자사 분석 — Owned SNS 채널 현황",
        headcopy="팔로워 대비 조회 편중",
        table_json={
            "headers": OWN_CHANNEL_HEADERS,
            "rows": [
                ["유튜브", "@alpha_tv", "9,500명", *own_channel_view_cells([_post(31_000_000), _post(900_000)], 9_500)],
                ["인스타그램", "@alpha_run", "128,000명", "확인 못 함", "-", "-"],
            ],
        },
        bullets_json=[],
        footnote="출처: 테스트",
    )
    out = tmp_path / "channels.pptx"
    PPTXRenderer().render(project=project, slides=[draft], datalab_series=[], output_path=out)
    slide = Presentation(str(out)).slides[-1]
    texts = [sh.text_frame.text for sh in slide.shapes if getattr(sh, "has_text_frame", False)]
    joined = "\n".join(texts)
    # 라벨 문구는 바뀔 수 있으니, 계산한 배수·평균 조회가 카드에 나오는지만 본다.
    assert "1,679배" in joined
    assert "1,595만회" in joined
    for sh in slide.shapes:
        if getattr(sh, "has_text_frame", False):
            for p in sh.text_frame.paragraphs:
                for r in p.runs:
                    size = r.font.size or p.font.size
                    assert size is None or size.pt >= 8.95


def test_key_takeaway_strip_is_larger_than_body_and_table(rendered_sanitized_deck) -> None:
    """장표 결론('핵심 발견')은 본문·표보다 크고 헤드카피보다는 작아야 한다 (정보 위계)."""
    from app.services.ppt_renderer.theme import (
        TYPO_ACTION_TITLE_LONG,
        TYPO_BODY,
        TYPO_INSIGHT,
        TYPO_TABLE_CELL,
    )

    assert TYPO_ACTION_TITLE_LONG.pt > TYPO_INSIGHT.pt > TYPO_BODY.pt > TYPO_TABLE_CELL.pt

    prs = Presentation(str(rendered_sanitized_deck))

    strips = 0
    for slide in prs.slides:
        shapes = list(slide.shapes)
        if not any(getattr(sh, "has_text_frame", False) and sh.text_frame.text.replace("\v", "\n") == "핵심\n발견" for sh in shapes):
            continue
        strips += 1
        strip_top = next(sh.top for sh in shapes if getattr(sh, "has_text_frame", False) and sh.text_frame.text.replace("\v", "\n") == "핵심\n발견")
        claim_boxes = [
            sh for sh in shapes
            if getattr(sh, "has_text_frame", False)
            and sh.top >= strip_top - 10000
            and sh.text_frame.text[:1] in "①②③"
        ]
        assert claim_boxes
        for box in claim_boxes:
            runs = box.text_frame.paragraphs[0].runs
            assert all(r.font.size and r.font.size.pt >= TYPO_INSIGHT.pt for r in runs)
            # 한글 한 글자 ≈ 1em 로 보고 줄 수를 어림해 칸 높이를 넘지 않는지 확인
            width_in = box.width / 914400
            height_in = box.height / 914400
            chars_per_line = max(1, int(width_in / (TYPO_INSIGHT.pt / 72)))
            lines = -(-len(box.text_frame.text) // chars_per_line)
            assert lines * TYPO_INSIGHT.pt * 1.1 / 72 <= height_in + 0.02
    assert strips > 0


def test_bullet_only_body_has_no_duplicate_takeaway_strip(rendered_sanitized_deck) -> None:
    """표·시각 자료가 없어 본문이 곧 핵심 발견 목록이면, 같은 문장을 하단 띠에 또 쓰지 않는다."""
    prs = Presentation(str(rendered_sanitized_deck))
    for idx, slide in enumerate(prs.slides, 1):
        texts = [
            sh.text_frame.text.replace("\v", "\n")
            for sh in slide.shapes
            if getattr(sh, "has_text_frame", False)
        ]
        assert not ("핵심 발견" in texts and "핵심\n발견" in texts), f"slide {idx}: 본문과 하단 띠가 중복"

def test_footnote_drops_datalab_basis_when_slide_has_no_search_metric() -> None:
    """실적 지표만 남은 장에 '검색량 상대지수' 산출 기준 각주가 남지 않는다 (검색 지표가 있으면 유지)."""
    from app.models.factbook import SlideDraft
    from app.services.deck_sections import sanitize_slide_draft

    dl_note = (
        "출처: Perplexity 리서치 및 네이버 데이터랩 | 기간: 2026-06-01~2026-11-30 (주 단위) | "
        "기준: 검색량 상대지수(최댓값=100) 구간 합산 점유율"
    )

    def make(kpis, bullets):
        return SlideDraft(
            project_id="p", section_code="OWN", slide_order=5, slide_type="OWN_PROFILE",
            title="1-1. 자사 분석", headcopy="알파브랜드 1위 지위 속 해외 성장 견인",
            kpi_cards_json=kpis, table_json=None, visual_assets_json=[],
            bullets_json=bullets, footnote=dl_note,
        )

    revenue = make(
        [{"label": "2025년 연결 매출", "value": "3조 5,143억 원", "basis": "공시"}],
        [{"claim": "국내 시장 1위, 2위와 2배 격차", "quote": "오프라인 POS 기준 16.4%"}],
    )
    out = sanitize_slide_draft(revenue).footnote or ""
    assert "데이터랩" not in out and "상대지수" not in out
    assert out.startswith("출처:") and "리서치" in out

    search = make(
        [{"label": "경쟁군 검색 점유율(SoS)", "value": "12.0%", "basis": "네이버 데이터랩 합산"}],
        [{"claim": "검색 관심은 경쟁 4개 중 최하위", "quote": ""}],
    )
    assert "상대지수" in (sanitize_slide_draft(search).footnote or "")
