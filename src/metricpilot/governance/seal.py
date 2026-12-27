"""Tamper evidence: an HMAC over every stored record, with a key the database does not hold.

Whoever can write to the database but does not hold the key cannot change a record without breaking its seal.

* A seal covers the table name and every column of the record.
* Steps of a run and audit events of a tenant are written once and form chains: each seal also covers the seal before
  it. The run keeps the last seal of its steps, and a sealed head row keeps the length and the end of the trail.
* Records name each other. The trail holds the seal that a run or an approval had when it was finished, so deleting
  one, or putting back an earlier version of it with its own valid seal, contradicts the trail.

What this cannot show: a whole database put back to an earlier state, trail and head included. That takes a copy of
the head outside this database; every exported packet carries one.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from typing import Any

from sqlalchemy import Float

from metricpilot.core.jsonutil import canonical_json
from metricpilot.governance.models import SealedRecord

VERSION = 1


def sealed_columns(table: Any, version: int = VERSION) -> list[Any]:
    return [
        column
        for column in table.columns
        if column.name != "seal" and column.info.get("sealed_since", 1) <= version
    ]


class Sealer:
    def __init__(self, key: bytes) -> None:
        self._key = key

    @property
    def key_id(self) -> str:
        """Tells two keys apart without saying anything about either."""
        return hashlib.sha256(b"key-id:" + self._key).hexdigest()[:12]

    def sign(self, table: str, content: Mapping[str, Any], previous: str = "") -> str:
        message = f"{table}/{VERSION}\n{previous}\n{canonical_json(dict(content))}"
        return f"v{VERSION}:{hmac.new(self._key, message.encode(), hashlib.sha256).hexdigest()}"

    def of(self, record: SealedRecord, previous: str = "") -> str:
        return self.sign(record.__tablename__, content_of(record), previous)

    def holds(self, record: SealedRecord, previous: str = "") -> bool:
        # Bytes: `compare_digest` raises on text that is not ASCII, and a stored seal may be anything.
        return hmac.compare_digest(str(record.seal).encode(), self.of(record, previous).encode())


def content_of(record: SealedRecord) -> dict[str, Any]:
    """The record as it reads back from the database: an int in a float column comes back as a float."""
    content: dict[str, Any] = {}
    for column in sealed_columns(record.__table__):
        value = getattr(record, column.name)
        content[column.name] = float(value) if isinstance(column.type, Float) and value is not None else value
    return content
