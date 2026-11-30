from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class UsageScope:
    """외부 API 호출 비용을 어느 팩트북(프로젝트)·작업에 귀속할지 알려주는 실행 문맥."""

    project_id: str
    job_id: str | None = None
    job_type: str | None = None
    # 비용 기록을 쓸 DB 세션 팩토리 (앱·작업과 같은 DB 에 쓰도록; 없으면 기본 DB)
    session_factory: Any = field(default=None, compare=False, repr=False)


# asyncio 태스크는 생성 시점의 문맥을 복사하므로, 작업 시작 전에 설정하면 하위 호출 전체에 전달된다
current_usage_scope: ContextVar[UsageScope | None] = ContextVar("current_usage_scope", default=None)
