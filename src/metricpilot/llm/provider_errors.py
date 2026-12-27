"""One reading of SDK exceptions for every adapter: by type and HTTP status, never by the wording of a message."""

from __future__ import annotations

import re
from typing import NoReturn

from metricpilot.core.errors import LLMProviderError

# Providers echo part of a rejected key ("Incorrect API key provided: sk-proj-...abcd"), and messages reach traces.
_CREDENTIAL = re.compile(
    r"\b(?:sk-[A-Za-z0-9_*.\-]{4,}|AIza[A-Za-z0-9_*\-]{4,})|(?i:\bbearer\s+)[A-Za-z0-9_.\-]{8,}"
)
_UNREACHED = {"APIConnectionError", "TransportError", "ConnectionError", "TimeoutError"}
_MAX_MESSAGE = 400


def scrub(text: str) -> str:
    return _CREDENTIAL.sub("[credential removed]", text)


def raise_provider_error(provider: str, exc: Exception) -> NoReturn:
    status = getattr(exc, "status_code", None)
    if status is None:  # google.genai keeps the HTTP status in `code`
        code = getattr(exc, "code", None)
        status = code if isinstance(code, int) else None
    if status is None:
        # No answer. Worth another try if the network failed, not if the SDK gave up for a reason of its own.
        retryable = any(base.__name__ in _UNREACHED for base in type(exc).__mro__)
    else:
        retryable = status in (408, 409, 429) or status >= 500
    error = LLMProviderError(
        scrub(f"{provider}: {type(exc).__name__}: {exc}")[:_MAX_MESSAGE],
        details={
            "status": status,
            "retry_after_s": _retry_after(exc),
            "unreached": status is None and retryable,
        },
    )
    error.retryable = retryable
    raise error from exc


def _retry_after(exc: Exception) -> float | None:
    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
    try:
        return max(0.0, float(headers["retry-after"]))
    except (KeyError, TypeError, ValueError):  # absent, or a date: our own backoff decides
        return None
