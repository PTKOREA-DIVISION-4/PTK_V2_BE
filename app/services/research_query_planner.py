from __future__ import annotations

from dataclasses import dataclass

from app.models.project import Project
from app.schemas.common import SectionCode
from app.services.project_labels import market_label


@dataclass(frozen=True)
class ResearchQuerySpec:
    section_code: str
    title: str
    prompt: str


def build_perplexity_queries(project: Project) -> list[ResearchQuerySpec]:
    """Constructs focused research queries: market/own/competitor 1:1 deep dives, per-brand consumer reactions, trends and benchmarks."""
    brand = project.brand_name
    product = project.product_name
    # 시장·카테고리 축 (예: '비빔 라면'). 자사 제품 자체를 묻는 질의에는 product 를 쓴다
    market = market_label(project)
    industry = project.industry_category
    period = f"{project.period_start.isoformat()} ~ {project.period_end.isoformat()}"
    competitors = list(project.competitors[:4])
    comp_list = [f"{c.brand_name} {c.product_name}".strip() for c in competitors]
    comp_brands = [c.brand_name for c in competitors]
    comp_str = ", ".join(comp_list) or "주요 직접 경쟁 브랜드"
    comp_brands_str = ", ".join(comp_brands) or "주요 경쟁 브랜드"

    target_audience = (getattr(project, "target_audience", None) or "").strip()
    benchmark_brands = [b.strip() for b in (getattr(project, "benchmark_brands", None) or []) if b and b.strip()]
    audience_desc = f"핵심 타겟({target_audience})" if target_audience else f"{market} 핵심 타겟 연령대"
    bench_hint = f"({', '.join(benchmark_brands)} 포함)" if benchmark_brands else ""

    queries: list[ResearchQuerySpec] = [
        ResearchQuerySpec(
            section_code=SectionCode.MARKET.value,
            title=f"{industry}({market}) 글로벌·국내 시장 규모 및 거시 수요 추이",
            prompt=(
                f"조사 기준일({period}) 기준으로 '{industry}' 산업의 '{market}' 카테고리 관련 "
                "글로벌 시장 규모(리서치 기관명·연도·성장률 CAGR 포함), 한국 국내 수요·소비·출국/유통 통계, "
                "최근 1~2년 시장 성장/정체 요인을 확인 가능한 수치와 출처 URL 중심으로 정리해줘. "
                "확인되지 않는 수치는 추측하지 말고 미확인으로 표기해줘."
            ),
        ),
        ResearchQuerySpec(
            section_code=SectionCode.MARKET.value,
            title=f"국내 {market} 카테고리 신호·가격 양극화·유통 변화 및 플레이어 지형",
            prompt=(
                f"한국 '{industry}' 내 '{market}' 시장의 최근 카테고리 신호(객단가·주문 증가 구간·온라인/홈쇼핑/자사몰 유통 변화), "
                f"가격 양극화 양상, 그리고 국내 주요 플레이어 유형({brand}, {comp_brands_str} 각각의 운영사·포지셔닝·매출/성장 지표·주력 유통채널)과 "
                "관련 법규·표시광고·규제 포인트를 출처 URL과 함께 정리해줘."
            ),
        ),
        ResearchQuerySpec(
            section_code=SectionCode.OWN.value,
            title=f"{brand}({product}) 기업 실적·주력/신제품 라인업 및 공식몰 가격·할인 구조",
            prompt=(
                f"'{brand}'(한국 법인/글로벌 그룹 포함)의 최근 실적(매출·영업이익·성장률), "
                f"'{product}' 주력/신제품 라인업(출시일·핵심 소재/기능 USP), 그리고 공식몰 정가 vs 행사가(할인율·주력 가격대)를 "
                "구체적 수치·모델명·출처 URL과 함께 정리해줘."
            ),
        ),
        ResearchQuerySpec(
            section_code=SectionCode.OWN.value,
            title=f"{brand} {product} 최근 언론 보도 동향 및 마케팅 활동 6분류 심층 조사",
            prompt=(
                f"{period} 기간 중심으로 자사 브랜드 '{brand}'('{product}' 포함)의 마케팅 활동 6분류를 심층 조사해줘. "
                "1) 디지털 캠페인·모델 기용·브랜드 필름 2) 온라인 이벤트·프로모션·라이브커머스 3) 공식 소셜 콘텐츠(인스타·유튜브·릴스) "
                "4) 인플루언서·크리에이터·브랜드 협업 5) 바이럴·커뮤니티 입소문·체험 팝업 6) 언론·미디어 PR 및 매출·판매 성과. "
                "각 항목별 실제 사례명, 진행 내용, 확인 가능한 성과와 출처 URL을 정리하고 확인되지 않는 항목은 '-'로 표시해줘."
            ),
        ),
        ResearchQuerySpec(
            section_code=SectionCode.COMPETITOR.value,
            title=f"{brand} vs 경쟁 {comp_brands_str} 대표 {market} 라인업·가격 포지션·유통 채널 비교",
            prompt=(
                f"한국 '{market}' 시장에서 '{brand}'와 경쟁 브랜드 각각({comp_str})의 "
                "운영사, 브랜드 포지셔닝, 대표/인기 제품 모델별 공식 판매가·할인가(규격·인치/용량 기준 가격대), 주력 유통 채널(자사몰·백화점·홈쇼핑·창고형 할인점·온라인몰 등)을 "
                "특정 단일 SKU 가격만 없을 경우 해당 브랜드의 주력 동급 제품 가격 범위까지 포함해 출처 URL과 함께 정확히 정리해줘."
            ),
        ),
    ]

    # Dedicated 1:1 deep-research query per competitor so minor competitors don't get diluted
    for idx, comp in enumerate(competitors, start=1):
        c_full = f"{comp.brand_name} {comp.product_name}".strip()
        queries.append(
            ResearchQuerySpec(
                section_code=SectionCode.COMPETITOR.value,
                title=f"[경쟁 {idx}] {c_full} 제품 라인업·가격·유통 및 마케팅 활동 6분류 심층 조사",
                prompt=(
                    f"한국 시장에서 경쟁 브랜드 '{comp.brand_name}'('{comp.product_name}' 포함 {market} 라인업)만 단독으로 심층 조사해줘. "
                    "1) 운영사, 대표 모델명, 정가/할인가/가격대, 주요 유통 채널(자사몰·무신사·홈쇼핑·종합몰·백화점 등) "
                    "2) 마케팅 활동 6분류(디지털 캠페인·모델 기용 / 온라인 프로모션·이벤트·라이브커머스 / 공식 소셜 콘텐츠 / "
                    "인플루언서·크리에이터·브랜드 협업 / 바이럴·커뮤니티 화제 / 언론·미디어 PR 및 매출·판매 성과)를 "
                    "확인 가능한 실제 사례와 출처 URL 중심으로 정리해줘. 확인되지 않는 항목은 추측하지 말고 '-'로 표시해줘."
                ),
            )
        )

    # 자사 단독 긍정·부정 반응의 구체적 원인(Why) 심층 조사
    queries.append(
        ResearchQuerySpec(
            section_code=SectionCode.CONSUMER.value,
            title=f"[자사 반응 원인 심층] {brand} {product} 긍정·부정 반응의 구체적 이유와 구매·이탈 트리거",
            prompt=(
                f"한국 소비자가 자사 브랜드 '{brand}' '{product}'에 대해 긍정적으로 평가하는 이유와 부정적·아쉬움으로 평가하는 이유를 "
                "단순 키워드 나열이 아니라 구체적 원인(Why) 중심으로 심층 조사해줘. "
                "1) 긍정 평가 원인 4~5가지(제품력·소재/내구성·디자인·AS·브랜드 신뢰·사용 경험 등 — 왜 만족하는지 구체적 맥락과 실제 후기 인용) "
                "2) 부정·이탈 원인 4~5가지(가격·무게/규격·AS 불만·할인 피로감·대체재 이동 등 — 왜 불만/이탈하는지 구체적 맥락과 실제 후기 인용). "
                "출처 URL이 확인된 내용만 적고 확인되지 않는 항목은 '-'로 표시해줘."
            ),
        )
    )

    # 브랜드마다 소비자 반응(좋다는 점·불만)을 따로 조사 — 브랜드별 소비자 인식 비교 장표의 빈칸을 줄인다
    for b_name, b_product in [(brand, product), *[(c.brand_name, c.product_name or product) for c in competitors]]:
        queries.append(
            ResearchQuerySpec(
                section_code=SectionCode.CONSUMER.value,
                title=f"[소비자 반응] {b_name} {b_product} 좋다는 점·불만 요인",
                prompt=(
                    f"한국 소비자가 '{b_name}' '{b_product}'에 대해 실제로 남긴 후기·커뮤니티·리뷰 반응을 조사해줘. "
                    "1) 자주 나오는 좋다는 점(키워드 3~5개) 2) 자주 나오는 불만·우려(키워드 3~5개) 3) 구매를 망설이는 이유를 "
                    "실제 후기 문장 인용과 출처 URL 중심으로 정리해줘. 출처가 없는 내용은 쓰지 말고 '-'로 표시해줘."
                ),
            )
        )

    queries.extend(
        [
            ResearchQuerySpec(
                section_code=SectionCode.CONSUMER.value,
                title=f"{brand} {product} 핵심 타깃·사용 장면별 제약 및 선택/이탈 요인",
                prompt=(
                    f"한국 '{market}' 시장의 핵심 타깃을 단순 인구통계가 아니라 구체적 '사용 장면(Usage Scenario)'별로 나누고, "
                    "각 장면에서 요구되는 물리적·규정 제약 조건(규격·무게·용량·성분·사용 시간/보관 기준 등)과 "
                    "특정 기능 선택 시 발생하는 득과 실(Trade-off: 얻는 효익 vs 포기해야 하는 단점), "
                    f"그리고 소비자가 '{brand}'를 선택하는 KBF vs 경쟁사 이탈·허들 요인을 출처 URL과 함께 정리해줘."
                ),
            ),
            ResearchQuerySpec(
                section_code=SectionCode.TREND_BENCHMARK.value,
                title=f"{industry}({market}) 해시태그 3갈래 비교·소셜 트렌드 및 고성과 콘텐츠 포맷",
                prompt=(
                    f"{period} 기준 한국 '{industry}'·'{market}' 시장의 해시태그를 3갈래(자사 브랜드 태그 vs 경쟁사 태그 vs 소비자 행동·상황 태그)로 구분해 비교하고, "
                    "단순 제품 추천형 대비 실사용 장면형 숏폼(언박싱·사용 노하우·내구성 테스트 등)의 콘텐츠 포맷 이동 추이와 "
                    "가성비·프리미엄 소비 양극화 신호를 출처 URL과 함께 정리해줘."
                ),
            ),
            ResearchQuerySpec(
                section_code=SectionCode.TREND_BENCHMARK.value,
                title=f"{industry} 유사 카테고리·핵심 타겟 연령대 선도 브랜드 마케팅 성공 사례 벤치마크 (캠페인·이벤트·SNS·인플루언서)",
                prompt=(
                    f"한국 '{industry}' 및 동일·인접 라이프스타일/패션/소비재 카테고리에서 "
                    f"{audience_desc}을 대상으로 실제 성과를 낸 타 브랜드{bench_hint}의 "
                    "마케팅 성공 사례 4~6건을 영역별로 조사해줘. "
                    "1) 디지털 캠페인 성공 사례 2) 온라인 이벤트·프로모션 성공 사례 3) 소셜 콘텐츠 성공 사례 4) 인플루언서·크리에이터 협업 사업 성공 사례. "
                    "각 사례마다 실제 브랜드명, 타겟 공략 포인트, 구체적 실행 내용(인플루언서·콘텐츠 포맷), 확인 가능한 정량/정성 성과, "
                    f"그리고 자사('{brand}') 적용 시사점을 출처 URL과 함께 정리해줘. 가상의 사례나 미확인 수치는 추측하지 말고 '-'로 표기해줘."
                ),
            ),
        ]
    )
    return queries
