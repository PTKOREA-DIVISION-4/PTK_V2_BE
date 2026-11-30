from __future__ import annotations

from app.services.collection_orchestrator import extract_best_evidence_quote
from app.services.text_cleanup import clean_evidence_quote


def test_search_snippet_date_and_dash_are_removed_from_quote() -> None:
    content = "2023. 5. 30. — 알파브랜드 캐리어가 오염되지 않아서 좋아요. ​. ​. 캐리어 내부 모습. "
    quote = extract_best_evidence_quote(content, ["알파브랜드"])
    assert quote == "알파브랜드 캐리어가 오염되지 않아서 좋아요."


def test_clean_evidence_quote_handles_stored_prefixes() -> None:
    assert clean_evidence_quote("— 바퀴 소음이 적어서 만족해요.") == "바퀴 소음이 적어서 만족해요."
    assert clean_evidence_quote("2024-03-02 · 손잡이가 단단해요") == "손잡이가 단단해요"
    assert clean_evidence_quote("3일 전 — 무게가 가벼워요") == "무게가 가벼워요"
    assert clean_evidence_quote("• ​베타브랜드보다 수납이 넉넉해요") == "베타브랜드보다 수납이 넉넉해요"
    assert clean_evidence_quote("... 감마브랜드 신제품 후기") == "감마브랜드 신제품 후기"


def test_clean_evidence_quote_keeps_meaningful_leading_characters() -> None:
    assert clean_evidence_quote("-10% 할인 행사로 구매했어요") == "-10% 할인 행사로 구매했어요"
    assert clean_evidence_quote("2024년 신제품이 더 가벼워요") == "2024년 신제품이 더 가벼워요"
    assert clean_evidence_quote(None) is None
    assert clean_evidence_quote("") == ""
