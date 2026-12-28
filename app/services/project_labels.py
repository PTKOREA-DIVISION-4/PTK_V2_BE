from __future__ import annotations

from typing import Any


def market_label(project: Any) -> str:
    """시장·카테고리를 가리킬 때 쓸 이름 ('국내 ○○ 시장', '○○ 카테고리').

    제품 카테고리(product_category, 예: '비빔 라면')가 있으면 그것을 쓴다.
    카테고리를 입력받기 전에 만든 프로젝트는 값이 없으므로 제품명으로 대신한다.
    자사 제품 자체를 가리키는 문구에는 쓰지 않는다 (그 자리는 product_name).
    """
    category = " ".join(str(getattr(project, "product_category", None) or "").split())
    if category:
        return category
    return " ".join(str(getattr(project, "product_name", None) or "").split())
