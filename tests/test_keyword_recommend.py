from app.schemas.project import KeywordRecommendRequest
from app.services.project_service import ProjectService


def _groups(**kw):
    req = KeywordRecommendRequest(
        brand_name=kw.get("brand", "알파브랜드"),
        product_name=kw.get("product", "캐리어"),
        industry_category=kw.get("industry", "패션/어패럴"),
        competitor_brands=kw.get("comps", ["베타브랜드", "감마브랜드"]),
    )
    return {g.group_type.value: g for g in ProjectService.recommend_keywords(req).recommended_groups}


def test_keywords_center_on_product_not_broad_industry_label() -> None:
    g = _groups()
    all_terms = [t for grp in g.values() for t in grp.keywords + grp.hashtags]
    # 업종 라벨('패션/어패럴')과 '/' 가 든 검색어는 나오지 않는다
    assert not any("패션" in t or "어패럴" in t or "/" in t for t in all_terms)
    # 추천 목록·순서는 사용자가 위저드에서 고치는 값이라 고정하지 않는다. 묶는 방식만 본다.
    assert "캐리어" in g["INDUSTRY"].keywords
    assert any("캐리어" in h for h in g["INDUSTRY"].hashtags)
    # 제품 일반어는 시장 그룹에만 둬서 자사 추이가 카테고리 검색량에 섞이지 않는다
    assert "캐리어" not in g["OWN"].keywords
    assert "알파브랜드 캐리어" in g["OWN"].keywords
    # 경쟁사도 브랜드마다 같은 제품으로 묶고, 의미 없는 'X 비교' 는 만들지 않는다
    for comp in ("베타브랜드", "감마브랜드"):
        assert f"{comp} 캐리어" in g["COMPETITOR"].keywords
    assert "캐리어" not in g["COMPETITOR"].keywords
    assert not any(k.endswith(" 비교") for k in g["COMPETITOR"].keywords)

def test_product_name_with_brand_prefix_is_not_doubled() -> None:
    g = _groups(product="알파브랜드  캐리어", comps=[" 베타브랜드 ", "베타브랜드"])
    assert g["OWN"].keywords[1] == "알파브랜드 캐리어"
    assert g["INDUSTRY"].keywords[0] == "캐리어"
    assert g["COMPETITOR"].keywords == ["베타브랜드", "베타브랜드 캐리어"]
