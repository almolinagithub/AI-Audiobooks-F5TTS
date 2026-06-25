from __future__ import annotations

import json
import time
from typing import Any


PREFIX = "PROGRESS_JSON "


def emit_progress(
    *,
    phase: str,
    status: str,
    current: int | None = None,
    total: int | None = None,
    item: str = "",
    detail: str = "",
    language: str = "",
    extra: dict[str, Any] | None = None,
) -> None:
    """Emit a progress event that is still readable in normal terminal logs."""

    payload: dict[str, Any] = {
        "time": time.time(),
        "phase": phase,
        "status": status,
        "current": current,
        "total": total,
        "item": item,
        "detail": detail,
        "language": language,
    }
    if extra:
        payload.update(extra)
    print(PREFIX + json.dumps(payload, ensure_ascii=False), flush=True)


def emit_warning(
    *,
    phase: str,
    item: str = "",
    detail: str = "",
    language: str = "",
    suggested_action: str = "",
) -> None:
    emit_progress(
        phase=phase,
        status="warning",
        item=item,
        detail=detail,
        language=language,
        extra={"suggested_action": suggested_action},
    )


def parse_progress_line(line: str) -> dict[str, Any] | None:
    if not line.startswith(PREFIX):
        return None
    try:
        return json.loads(line[len(PREFIX) :])
    except json.JSONDecodeError:
        return None
