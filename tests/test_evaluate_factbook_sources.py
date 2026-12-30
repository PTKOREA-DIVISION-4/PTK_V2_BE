"""루브릭 평가 스크립트가 원문 자료를 모든 페이지에서 읽는지 확인한다 (#150)."""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

pytest.importorskip("pptx")

_SPEC = importlib.util.spec_from_file_location(
    "evaluate_factbook", Path(__file__).resolve().parents[1] / "scripts" / "evaluate_factbook.py"
)
ev = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ev)


def _fake_api(total: int, calls: list[int]):
    rows = [{"id": f"s{i}", "channel": "news_press" if i >= 200 else "naver_blog"} for i in range(total)]

    def get_json(path: str):
        page = int(re.search(r"page=(\d+)", path).group(1))
        size = int(re.search(r"page_size=(\d+)", path).group(1))
        calls.append(page)
        return {"items": rows[(page - 1) * size : page * size], "total": total}

    return get_json


def test_reads_every_page(monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(ev, "get_json", _fake_api(450, calls))
    items = ev.fetch_all_sources("p1")
    assert len(items) == 450
    assert calls == [1, 2, 3]
    # 200건 밖에 있던 보도 기사도 집계에 들어간다
    assert sum(1 for s in items if s["channel"] == "news_press") == 250


def test_stops_on_exact_multiple(monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(ev, "get_json", _fake_api(400, calls))
    assert len(ev.fetch_all_sources("p1")) == 400
    assert calls == [1, 2]


def test_empty_project(monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(ev, "get_json", _fake_api(0, calls))
    assert ev.fetch_all_sources("p1") == []
    assert calls == [1]
