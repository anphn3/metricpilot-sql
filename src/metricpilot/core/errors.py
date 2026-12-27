"""Typed error hierarchy. The API maps these to HTTP status codes in one place."""

from __future__ import annotations


class MetricPilotError(Exception):
    http_status: int = 500
    code: str = "internal_error"

    def __init__(self, message: str, *, details: dict[str, object] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class ConfigError(MetricPilotError):
    code = "config_error"


class NotFoundError(MetricPilotError):
    """Also raised for records of another tenant or another person, so an id guess learns nothing (uniform 404)."""

    http_status = 404
    code = "not_found"


class AuthenticationError(MetricPilotError):
    http_status = 401
    code = "unauthenticated"


class AuthorizationError(MetricPilotError):
    http_status = 403
    code = "forbidden"


class ValidationFailure(MetricPilotError):
    http_status = 422
    code = "validation_failed"


class ConflictError(MetricPilotError):
    http_status = 409
    code = "conflict"


class RecordUnreadableError(MetricPilotError):
    """A stored record holds something its column cannot: it was not written by this service."""

    code = "record_unreadable"


class WarehouseError(MetricPilotError):
    """The warehouse refused or failed a statement. `repairable` errors go back to the model once or twice."""

    code = "warehouse_error"
    repairable = True


class WarehouseTimeoutError(WarehouseError):
    code = "statement_timeout"
    repairable = False


class WarehouseUnavailableError(WarehouseError):
    http_status = 503
    code = "warehouse_unavailable"
    repairable = False


class LLMError(MetricPilotError):
    code = "llm_error"
    retryable: bool = True


class LLMProviderError(LLMError):
    """Provider outage, rate limit, timeout or refusal."""

    code = "llm_provider_error"


class LLMBudgetExceededError(LLMError):
    """The next request could pass a configured spend ceiling, so it was not sent."""

    http_status = 503
    code = "llm_budget_exceeded"
    retryable = False


class LLMOutputError(LLMError):
    """The model answered with something that is not the JSON object the prompt asks for."""

    code = "llm_output_invalid"
    retryable = False
