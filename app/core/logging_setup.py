"""Persistent rotating file logging for API, 4xx/422 validation errors, and 5xx tracebacks."""
from __future__ import annotations

from collections import deque
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
_MAX_BYTES = 10 * 1024 * 1024  # 10 MB per file
_BACKUP_COUNT = 5  # Up to ~60 MB total on storage_data volume


def configure_persistent_logging(logs_dir: Path) -> Path:
    """Attach a RotatingFileHandler under `logs_dir/api.log` to app and uvicorn loggers."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / "api.log"
    resolved = str(log_file.resolve())

    formatter = logging.Formatter(_LOG_FORMAT)
    target_loggers = ("app", "uvicorn.error", "uvicorn.access")

    for name in target_loggers:
        lgr = logging.getLogger(name)
        if name == "app" and lgr.level == logging.NOTSET:
            lgr.setLevel(logging.INFO)
        already = any(
            isinstance(h, RotatingFileHandler) and str(Path(h.baseFilename).resolve()) == resolved
            for h in lgr.handlers
        )
        if already:
            continue
        handler = RotatingFileHandler(
            log_file,
            maxBytes=_MAX_BYTES,
            backupCount=_BACKUP_COUNT,
            encoding="utf-8",
        )
        handler.setLevel(logging.INFO)
        handler.setFormatter(formatter)
        lgr.addHandler(handler)

    return log_file


def read_recent_logs(
    logs_dir: Path,
    *,
    lines: int = 200,
    query: str | None = None,
) -> list[str]:
    """Read the last `lines` lines from `logs_dir/api.log` (optionally case-insensitive filtered)."""
    log_file = logs_dir / "api.log"
    if not log_file.exists():
        return []
    q = (query or "").strip().lower()
    buf: deque[str] = deque(maxlen=max(1, min(lines, 2000)))
    with log_file.open("r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            line = raw.rstrip("\r\n")
            if q and q not in line.lower():
                continue
            buf.append(line)
    return list(buf)
