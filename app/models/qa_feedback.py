from __future__ import annotations

from sqlalchemy import ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class QaFeedback(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "qa_feedbacks"

    project_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    project_name: Mapped[str] = mapped_column(String(200), nullable=False)
    scope: Mapped[str] = mapped_column(String(20), nullable=False, default="SLIDE")
    stage: Mapped[str] = mapped_column(String(20), nullable=False, default="REVIEW")
    slide_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    slide_order: Mapped[int | None] = mapped_column(Integer, nullable=True)
    slide_type: Mapped[str | None] = mapped_column(String(60), nullable=True)
    section_code: Mapped[str | None] = mapped_column(String(10), nullable=True)
    category: Mapped[str] = mapped_column(String(30), nullable=False, default="OTHER")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="OPEN", index=True)
