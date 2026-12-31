from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4


def new_id(prefix: str) -> str:
    """Return a short, sortable-enough, opaque identifier."""
    return f"{prefix}_{uuid4().hex[:24]}"


def utc_now() -> str:
    """UTC timestamp with millisecond precision, sortable as ISO text."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
