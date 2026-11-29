"""#41 1-2 신제품 장표: 제품 이미지·소비자 후기 (가명 브랜드·합성 데이터만 사용)."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from app.models.collection import RawSourceItem
from app.models.factbook import SlideDraft
from app.models.project import Project
from app.schemas.common import SectionCode
from app.services.deck_synthesizer import DeckSynthesizer, attach_product_showcase_asset
from app.services.ppt_renderer.renderer import PPTXRenderer
from app.services.ppt_renderer.slide_builders import showcase_item_for_row
from app.services.product_showcase_service import (
    ProductShowcaseService,
    heuristic_image_choice,
    parse_image_choices,
    match_collected_reviews,
    parse_review_summaries,
    pick_product_image_urls,
    product_match_tokens,
)
from datetime import date


def _voc(content: str, sentiment: str) -> RawSourceItem:
    return RawSourceItem(
        project_id="p-showcase",
        section_code=SectionCode.CONSUMER.value,
        provider="APIFY",
        channel="naver_blog",
        title="러닝화 후기",
        content=content,
        source_url="https://blog.example.com/review",
        sentiment=sentiment,
        metadata_json={},
    )


def test_match_tokens_and_collected_reviews() -> None:
    assert product_match_tokens("알파브랜드 클라우드런 (2026 한정 에디션)", ["알파브랜드"]) == ["클라우드런"]
    assert product_match_tokens("한정 컬렉션", ["알파브랜드"]) == []

    sources = [
        _voc("어제 클라우드런 신어봤는데 쿠션이 정말 푹신하고 발이 편해요. 색도 예뻐요.", "POSITIVE"),
        _voc("다른 브랜드 얘기만 있는 글입니다. 클라우드 날씨가 좋네요.", "NEUTRAL"),
    ]
    reviews = match_collected_reviews("클라우드런 (2026)", sources, ["알파브랜드"])
    assert len(reviews) == 1
    assert reviews[0]["kind"] == "QUOTE" and reviews[0]["tone"] == "POSITIVE"
    assert "쿠션이 정말 푹신" in reviews[0]["text"]


def test_parse_review_summaries_keeps_only_cited_lines() -> None:
    content = (
        "- **장점:** 소비자 후기에 따르면 가볍고 쿠션 복원력이 좋다.[1][3]\n"
        "- **아쉬운 점:** 장시간 착용 시 발등이 조인다는 의견이 있었다.[2]\n"
        "- 근거 없는 주장 문장입니다\n"
    )
    citations = ["https://www.blog.example.com/a", "https://shop.example.com/b", "https://video.example.com/c"]
    out = parse_review_summaries(content, citations)
    assert [r["tone"] for r in out] == ["POSITIVE", "NEGATIVE"]
    assert all(r["kind"] == "SUMMARY" and r["source_url"] for r in out)
    assert out[0]["source_name"] == "blog.example.com"
    assert "[1]" not in out[0]["text"] and "장점" not in out[0]["text"]
    assert not out[0]["text"].endswith("다.")  # PPT 명사형 종결
    assert parse_review_summaries("관련 후기를 찾지 못했습니다.[1]", citations) == []


def test_pick_product_image_urls_filters_small_and_extreme() -> None:
    images = [
        {"image_url": "https://img.example.com/logo.png", "width": 120, "height": 60},
        {"image_url": "https://img.example.com/banner.jpg", "width": 1920, "height": 300},
        {"image_url": "https://img.example.com/shoe.jpg", "width": 900, "height": 900, "origin_url": "https://shop.example.com/p/1"},
    ]
    assert pick_product_image_urls(images) == [
        {"image_url": "https://img.example.com/shoe.jpg", "origin_url": "https://shop.example.com/p/1", "title": ""}
    ]


class _FakePerplexity:
    api_key = "test"

    def __init__(self) -> None:
        self.calls: list[tuple[str, bool]] = []

    async def research_topic(self, *, topic_title: str, query_prompt: str, return_images: bool = False, **_: Any) -> dict[str, Any]:
        self.calls.append((topic_title, return_images))
        if topic_title.startswith("product_image:"):
            return {
                "content": "",
                "citations": [],
                "images": [
                    {"image_url": "https://img.example.com/guide.jpg", "width": 900, "height": 700, "title": "리뷰 작성 방법 안내", "origin_url": "https://shop.example.com/event"},
                    {"image_url": "https://img.example.com/a.jpg", "width": 900, "height": 900, "title": "알파브랜드 클라우드런 러닝화", "origin_url": "https://shop.example.com/cloudrun"},
                ],
            }
        if "클라우드런" in topic_title:
            return {"content": "- 장점: 소비자 후기에 따르면 가볍고 반발력이 좋다는 평가가 많음.[1]", "citations": ["https://blog.example.com/x"], "images": []}
        return {"content": "관련 후기를 찾지 못했습니다.", "citations": [], "images": []}


class _FakeDownloader:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp

    async def download_image(self, *, project_id: str, image_url: str, prefix: str = "ref") -> dict[str, Any] | None:
        path = self.tmp / f"{prefix}.png"
        Image.new("RGB", (600, 600), (200, 200, 200)).save(path)
        return {"local_path": str(path), "original_url": image_url, "width": 600, "height": 600, "is_valid": True}


class _FakeClaude:
    def __init__(self, response: Any) -> None:
        self.response = response
        self.prompts: list[str] = []

    def is_configured(self) -> bool:
        return True

    async def complete_json(self, *, system_prompt: str, user_prompt: str, max_tokens: int = 0) -> Any:
        self.prompts.append(user_prompt)
        return self.response


def _build(tmp_path: Path, claude: Any = None) -> tuple[list[dict[str, Any]], _FakePerplexity]:
    fake = _FakePerplexity()
    svc = ProductShowcaseService(perplexity=fake, downloader=_FakeDownloader(tmp_path), claude=claude)  # type: ignore[arg-type]
    items = asyncio.run(
        svc.build_items(
            project_id="p",
            brand_name="알파브랜드",
            brand_names=["알파브랜드", "베타브랜드"],
            product_names=["클라우드런 (2026)", "트레일 플러스"],
            voc_sources=[],
        )
    )
    return items, fake


def test_showcase_images_come_only_from_dedicated_image_search(tmp_path: Path) -> None:
    items, fake = _build(tmp_path)
    # 후기 검색은 이미지를 요청하지 않는다 (리뷰 안내 배너 등이 섞이는 원인)
    assert all(not imgs for topic, imgs in fake.calls if topic.startswith("product_review:"))
    assert all(imgs for topic, imgs in fake.calls if topic.startswith("product_image:"))
    # Claude 없이: 제목·URL 에 제품명이 있는 후보만 → 리뷰 안내 배너는 건너뛰고 제품 사진 선택
    assert items[0]["local_path"] and items[0]["image_source_url"] == "https://shop.example.com/cloudrun"
    assert items[0]["reviews"][0]["tone"] == "POSITIVE"
    assert items[0]["reviews"][0]["text"].startswith("가볍고")  # '소비자 후기에 따르면' 머리말 제거
    # 두 번째 제품: 이름이 맞는 후보가 없으면 이미지를 비운다 (엉뚱한 사진 금지)
    assert items[1]["local_path"] is None and items[1]["reviews"] == []


def test_showcase_uses_claude_choice_and_drops_invalid(tmp_path: Path) -> None:
    claude = _FakeClaude({"choices": [{"product": 0, "image": 1}, {"product": 1, "image": 7}]})
    items, _ = _build(tmp_path, claude)
    assert items[0]["image_source_url"] == "https://shop.example.com/cloudrun"
    assert items[1]["local_path"] is None  # 범위 밖 번호는 무시
    assert "리뷰 작성 방법 안내" in claude.prompts[0]  # 후보 제목을 근거로 판단

    assert parse_image_choices({"choices": [{"product": 0, "image": None}, {"product": "1", "image": "0"}]}, [2, 1]) == [None, 0]
    assert parse_image_choices("bad", [1]) == [None]
    assert heuristic_image_choice("민트 컬렉션", [{"title": "브랜드 기획전", "origin_url": "https://x.example.com"}], []) is None


def test_synthesizer_without_showcase_skips_web_search() -> None:
    synth = DeckSynthesizer(claude=None)  # type: ignore[arg-type]
    slide = SlideDraft(project_id="p", section_code=SectionCode.OWN.value, slide_order=1, slide_type="OWN_NEW_PRODUCTS",
                       title="1-2", table_json={"headers": ["a", "b"], "rows": [["클라우드런", "경량"]]})
    project = Project(id="p", name="t", brand_name="알파브랜드", product_name="러닝화", industry_category="x",
                      analysis_track="MARKET_CENTRIC", period_start=date(2026, 1, 1), period_end=date(2026, 2, 1))
    project.competitors = []
    asyncio.run(synth._attach_product_showcase([slide], project, []))
    assert not any(a.get("asset_type") == "PRODUCT_SHOWCASE" for a in slide.visual_assets_json or [])


def test_product_rows_render_image_and_reviews(tmp_path: Path) -> None:
    img = tmp_path / "prod.png"
    Image.new("RGB", (800, 800), (120, 120, 120)).save(img)
    slide = SlideDraft(
        project_id="p",
        section_code=SectionCode.OWN.value,
        slide_order=1,
        slide_type="OWN_NEW_PRODUCTS",
        title="1-2. 자사 분석 — 신제품",
        headcopy="경량·쿠션 투트랙",
        table_json={
            "headers": ["라인업·신제품 (규격/용도)", "핵심 스펙·차별점(USP)", "타깃 고객·포지션", "출시 시기·가격대"],
            "rows": [
                ["클라우드런", "질소 폼 / 248g 경량", "하프 입문자", "2026-09 / -"],
                ["트레일 플러스", "접지 아웃솔", "트레일 러너", "-"],
            ],
        },
        bullets_json=[],
        footnote="출처: 테스트",
    )
    attach_product_showcase_asset(
        slide,
        [
            {"name": "클라우드런", "local_path": str(img), "image_source_url": "https://shop.example.com/a",
             "reviews": [{"text": "가볍고 반발력 좋음", "tone": "POSITIVE", "kind": "SUMMARY", "source_name": "blog.example.com"},
                         {"text": "발등이 조이는 편", "tone": "NEGATIVE", "kind": "SUMMARY", "source_name": "shop.example.com"}]},
            {"name": "트레일 플러스", "local_path": None, "reviews": []},  # 아무것도 없으면 에셋에서 빠짐
        ],
    )
    showcase = next(a for a in slide.visual_assets_json if a["asset_type"] == "PRODUCT_SHOWCASE")
    assert [it["name"] for it in showcase["metadata"]["items"]] == ["클라우드런"]
    assert "제품 이미지·후기" in (slide.footnote or "")
    # 이름은 공백을 무시하고 찾고, 이름이 편집돼 못 찾으면 원래 행 번호로 찾는다
    items = showcase["metadata"]["items"]
    assert showcase_item_for_row(items, "클라우드 런", 1)["name"] == "클라우드런"
    assert showcase_item_for_row(items, "편집된 이름", 0)["name"] == "클라우드런"
    assert showcase_item_for_row(items, "편집된 이름", 1) == {}

    project = Project(id="p", name="t", brand_name="알파브랜드", product_name="러닝화", industry_category="x",
                      analysis_track="MARKET_CENTRIC", period_start=date(2026, 1, 1), period_end=date(2026, 2, 1))
    project.competitors = []
    out = tmp_path / "showcase.pptx"
    PPTXRenderer().render(project=project, slides=[slide], datalab_series=[], output_path=out)
    pslide = Presentation(str(out)).slides[-1]
    pictures = [sh for sh in pslide.shapes if sh.shape_type == MSO_SHAPE_TYPE.PICTURE]
    assert len(pictures) >= 1
    joined = "\n".join(sh.text_frame.text for sh in pslide.shapes if getattr(sh, "has_text_frame", False))
    assert "소비자 후기 요약" in joined and "가볍고 반발력 좋음" in joined and "발등이 조이는 편" in joined
    assert "• 질소 폼" in joined
    assert "2026-09" in joined and "2026-09 / -" not in joined  # 일부만 빈 칸은 빈 조각 제거
    spec_box = next(sh for sh in pslide.shapes if getattr(sh, "has_text_frame", False) and sh.text_frame.text.startswith("핵심 스펙"))
    assert spec_box.width / 914400 >= 2.5  # 이미지·후기 열이 생겨도 스펙 칸이 좁아지지 않음
    for sh in pslide.shapes:
        if getattr(sh, "has_text_frame", False):
            for p in sh.text_frame.paragraphs:
                for r in p.runs:
                    size = r.font.size or p.font.size
                    assert size is None or size.pt >= 8.95
