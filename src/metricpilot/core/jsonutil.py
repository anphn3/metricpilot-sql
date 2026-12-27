"""Canonical JSON (what seals and hashes are computed over) and identifiers."""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from metricpilot.core.clock import as_utc


def _default(value: Any) -> Any:
    if isinstance(value, datetime):
        return as_utc(value).isoformat(timespec="microseconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, set | frozenset):
        return sorted(value)
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


def storable(text: str) -> str:
    """Postgres refuses NUL and half of a surrogate pair. A record has to be stored exactly as it was sealed."""
    return text.replace("\x00", "\u2400").encode("utf-8", "replace").decode("utf-8")


def _clean(value: Any) -> Any:
    """NaN and infinity have no JSON form; a stored result must read back as the value it was hashed as."""
    if isinstance(value, str):
        return storable(value)
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {storable(str(key)): _clean(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_clean(item) for item in value]
    return value


def canonical_json(value: Any) -> str:
    """Byte-identical for equal content: sorted keys, no spaces, UTC timestamps."""
    return json.dumps(
        _clean(value), default=_default, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def jsonable(value: Any) -> Any:
    """What the value looks like after a trip through a JSON column."""
    return json.loads(canonical_json(value))


def sha256_hex(value: Any) -> str:
    text = storable(value) if isinstance(value, str) else canonical_json(value)
    return hashlib.sha256(text.encode()).hexdigest()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"
