from __future__ import annotations

from datetime import date
from pathlib import Path

from pptx import Presentation

from app.models.collection import DataLabSeries
from app.models.factbook import SlideDraft
from app.models.project import CompetitorTarget, Project
from app.schemas.common import SectionCode
from app.services.ppt_renderer.renderer import PPTXRenderer


def _make_project() -> Project:
    proj = Project(
        id="proj-phase2-01",
        name="알파브랜드 스킨케어 팩트북",
        brand_name="알파브랜드",
        product_name="수분 크림",
        industry_category="뷰티/스킨케어",
        analysis_track="REVIEW_CENTRIC",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 25),
    )
    proj.competitors = [
        CompetitorTarget(
            project_id="proj-phase2-01",
            brand_name="베타브랜드",
            product_name="보습 로션",
            display_order=0,
        ),
        CompetitorTarget(
            project_id="proj-phase2-01",
            brand_name="감마브랜드",
            product_name="진정 젤",
            display_order=1,
        ),
    ]
    return proj


def test_phase2_pptx_layouts_and_zero_sub_9pt_runs(tmp_path: Path) -> None:
    project = _make_project()
    dl_series = [
        DataLabSeries(
            project_id=project.id,
            metric_type="SEARCH_TREND",
            group_label="알파브랜드",
            owner_type="OWN",
            period_start=date(2026, 9, 1),
            period_end=date(2026, 11, 25),
            points_json=[{"period": "2026-09-01", "ratio": 55.0}, {"period": "2026-11-01", "ratio": 42.0}],
            share_of_search_pct=44.0,
            growth_rate_pct=-12.5,
            peak_date="2026-09-01",
            peak_value=55.0,
            methodology_note="출처: 네이버 데이터랩 테스트",
        ),
        DataLabSeries(
            project_id=project.id,
            metric_type="SEARCH_TREND",
            group_label="스킨케어 수요",
            owner_type="INDUSTRY",
            period_start=date(2026, 9, 1),
            period_end=date(2026, 11, 25),
            points_json=[{"period": "2026-09-01", "ratio": 38.0}, {"period": "2026-11-01", "ratio": 56.0}],
            share_of_search_pct=56.0,
            growth_rate_pct=18.2,
            peak_date="2026-11-01",
            peak_value=56.0,
            methodology_note="출처: 네이버 데이터랩 테스트",
        ),
    ]

    slides = [
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.MARKET.value,
            slide_order=1,
            slide_type="MARKET_DEMAND_TREND",
            title="2-2. 시장 분석 — 거시 수요 vs 자사 디커플링",
            headcopy="카테고리 수요는 +18.2% 성장했으나 자사는 -12.5% 역행 디커플링 발생",
            visual_assets_json=[
                {
                    "asset_type": "DATALAB_TREND_CHART",
                    "title": "거시 수요 vs 자사 추이",
                    "caption": "상대지수 비교",
                    "metadata": {
                        "reading_guide": "상대지수(최댓값=100) 구간 평균 비교 기준",
                        "decoupling": {
                            "is_decoupled": True,
                            "macro_label": "스킨케어 수요",
                            "macro_growth_pct": 18.2,
                            "own_label": "알파브랜드",
                            "own_growth_pct": -12.5,
                            "gap_pct": -30.7,
                            "macro_points": [
                                {"period": "2026-09-01", "ratio": 38.0},
                                {"period": "2026-10-01", "ratio": 45.0},
                                {"period": "2026-11-01", "ratio": 56.0},
                            ],
                            "own_points": [
                                {"period": "2026-09-01", "ratio": 55.0},
                                {"period": "2026-10-01", "ratio": 48.0},
                                {"period": "2026-11-01", "ratio": 42.0},
                            ],
                        },
                    },
                }
            ],
            bullets_json=[
                {"claim": "카테고리 수요 증가 구간에서 자사 검색 모멘텀 하락 확인"},
                {"claim": "신제품·프로모션 노출 약화가 검색 유입 감소로 연결"},
                {"claim": "경쟁 브랜드별 격차는 PART 3에서 상세 진단", "source_name": "파트 연결 안내"},
            ],
        ),
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.CONSUMER.value,
            slide_order=2,
            slide_type="CONSUMER_VOC_VOICES",
            title="4-3. 소비자 분석 — 실발화 원문 대조",
            headcopy="수분감 긍정 발화와 정가 부담·용기 불편 부정 발화 공존",
            table_json={
                "headers": ["믿고 사는 이유 (긍정 KBF 발화)", "이탈·고민 요인 (부정/허들 발화)"],
                "rows": [
                    ["[네이버 쇼핑] 보습 지속력이 우수해 재구매 중", "[네이버 카페] 정가가 높아 할인가 아니면 부담됨"],
                    ["[유튜브] 민감성 피부에도 자극 없이 흡수됨", "[블로그] 펌프 용기 잔량 사용이 불편함"],
                ],
            },
            bullets_json=[
                {"claim": "효능 만족도가 높아 재구매 의사 강함"},
                {"claim": "정가 저항 완화용 번들·리필 제안 필요"},
            ],
        ),
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.CONSUMER.value,
            slide_order=3,
            slide_type="CONSUMER_BRAND_COMPARE",
            title="4-4. 소비자 분석 — 브랜드별 인식 비교",
            headcopy="자사·경쟁사별 긍정·부정 감성 비중 및 인식 키워드 차이",
            table_json={
                "headers": ["브랜드", "핵심 호감·연상 키워드", "우려·이탈 키워드", "자사 시사점"],
                "rows": [
                    ["알파브랜드", "보습력·순함", "가격 부담", "VOC 12건"],
                    ["베타브랜드", "가성비·대용량", "끈적임 우려", "VOC 9건"],
                    ["감마브랜드", "진정 효과", "인지도 부족", "VOC 6건"],
                ],
            },
            visual_assets_json=[
                {
                    "asset_type": "SENTIMENT_STACKED_BAR",
                    "title": "브랜드별 VOC 감성 비율 (100% 누적)",
                    "metadata": {
                        "brands": [
                            {"brand": "알파브랜드", "positive": 8, "neutral": 2, "negative": 2, "is_own": True},
                            {"brand": "베타브랜드", "positive": 5, "neutral": 1, "negative": 3, "is_own": False},
                            {"brand": "감마브랜드", "positive": 3, "neutral": 2, "negative": 1, "is_own": False},
                        ]
                    },
                }
            ],
            bullets_json=[
                {"claim": "알파브랜드 긍정 비중 66.7%로 효능 신뢰 우위"},
                {"claim": "베타브랜드 대비 가격 포지션 차별화 필요"},
            ],
        ),
        SlideDraft(
            project_id=project.id,
            section_code=SectionCode.CONSUMER.value,
            slide_order=4,
            slide_type="CONSUMER_TRENDS_SOCIAL",
            title="4-5. 소비자 분석 — 해시태그 3갈래 비교",
            headcopy="자사 채널의 행동·장면 포맷 반영률 개선 필요",
            visual_assets_json=[
                {
                    "asset_type": "HASHTAG_3WAY_COMPARISON",
                    "title": "해시태그 3갈래 비교",
                    "metadata": {
                        "hashtag_3way": {
                            "own_tags": [{"tag": "#알파브랜드", "count": 12, "share_pct": 60.0}],
                            "competitor_tags": [{"tag": "#베타브랜드", "count": 9, "share_pct": 55.0}],
                            "behavior_trend_tags": [
                                {"tag": "#언박싱", "count": 18, "share_pct": 45.0},
                                {"tag": "#사용법", "count": 11, "share_pct": 27.5},
                            ],
                            "owned_format_alignment_pct": 22.5,
                            "format_gap_diagnosis": "행동 트렌드 대비 자사 반영률 22.5%로 숏폼 전환 필요",
                        }
                    },
                }
            ],
            bullets_json=[
                {"claim": "단순 스펙 소개 대비 언박싱·사용법 숏폼 강세"},
                {"claim": "자사 실행 전략은 PART 5에서 정리", "source_name": "파트 연결 안내"},
            ],
        ),
    ]

    out_path = tmp_path / "phase2_layouts.pptx"
    rendered = PPTXRenderer().render(
        project=project,
        slides=slides,
        datalab_series=dl_series,
        output_path=out_path,
    )
    assert rendered == 5  # Auto cover + 4 slides
    assert out_path.exists()

    prs = Presentation(str(out_path))
    texts: list[str] = []
    sub_9pt_runs = 0
    for s in prs.slides:
        for sh in s.shapes:
            if getattr(sh, "has_text_frame", False):
                texts.append(sh.text)
            frames = (
                [c.text_frame for r in sh.table.rows for c in r.cells]
                if getattr(sh, "has_table", False)
                else ([sh.text_frame] if getattr(sh, "has_text_frame", False) else [])
            )
            for tf in frames:
                for p in tf.paragraphs:
                    ps = p.font.size.pt if (p.font and p.font.size) else None
                    if ps is not None and ps < 8.95:
                        sub_9pt_runs += 1
                    for r in p.runs:
                        rs = (r.font.size.pt if (r.font and r.font.size) else None) or ps
                        if rs is not None and rs < 8.95:
                            sub_9pt_runs += 1

    joined = "\n".join(texts)
    assert sub_9pt_runs == 0
    # 고정 라벨 문구는 바뀔 수 있으니, 넣은 데이터(읽는 법 안내·후기·해시태그·수치)가 장표에 나오는지만 본다.
    assert "상대지수(최댓값=100)" in joined
    assert "보습 지속력이 우수해 재구매 중" in joined
    assert "정가가 높아 할인가 아니면 부담됨" in joined
    assert "#알파브랜드" in joined
    assert "#언박싱" in joined
    assert "22.5%" in joined
    assert "보습력, 순함" in joined
