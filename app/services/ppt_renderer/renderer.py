from __future__ import annotations

from pathlib import Path
import tempfile
import threading

from pptx import Presentation
from pptx.oxml.ns import qn

from app.models.collection import DataLabSeries
from app.models.factbook import SlideDraft
from app.models.project import Project
from app.services.ppt_renderer.slide_builders import SlideBuilder
from app.services.ppt_renderer.theme import SLIDE_HEIGHT, SLIDE_WIDTH


SECTION_ORDER = {
    "0_OVERVIEW": 0,
    "1_OWN": 1,
    "2_MARKET": 2,
    "3_COMPETITOR": 3,
    "4_CONSUMER": 4,
    "5_TREND_BENCHMARK": 5,
    "5_SUMMARY_CONCLUSION": 6,
}


_RENDER_LOCK = threading.Lock()


class PPTXRenderer:
    """Assembles the full 0~5 standard-outline 16:9 Factbook PPTX deck."""

    def render(
        self,
        *,
        project: Project,
        slides: list[SlideDraft],
        datalab_series: list[DataLabSeries],
        output_path: Path,
    ) -> int:
        ordered = sorted(
            slides,
            key=lambda s: (SECTION_ORDER.get(s.section_code, 99), s.slide_order),
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with _RENDER_LOCK, tempfile.TemporaryDirectory(prefix="charts_", dir=str(output_path.parent)) as tmp_charts:
            prs = Presentation()
            prs.slide_width = SLIDE_WIDTH
            prs.slide_height = SLIDE_HEIGHT

            builder = SlideBuilder(work_dir=Path(tmp_charts))
            has_cover = any(s.slide_type == "COVER" for s in ordered)
            if not has_cover:
                builder.add_cover_slide(prs, project, total_body_slides=len(ordered))

            for idx, draft in enumerate(ordered, start=1):
                builder.build_content_slide(
                    prs,
                    draft,
                    project=project,
                    datalab_series=datalab_series,
                    slide_number=idx,
                    total_slides=len(ordered),
                )

            _remove_default_shadows(prs)
            prs.save(str(output_path))
            return len(prs.slides)


def _remove_default_shadows(prs: Presentation) -> None:
    """도형마다 붙는 기본 테마 그림자를 끈다 (웹 카드처럼 그림자 없이 선 1px 만)."""
    for slide in prs.slides:
        for ref in slide.shapes._spTree.iter(qn("a:effectRef")):
            ref.set("idx", "0")
