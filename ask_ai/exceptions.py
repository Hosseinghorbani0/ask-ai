from collections.abc import Mapping
from typing import Optional, Union

from .observability import Usage

_RetryHint = Optional[Union[str, float]]


class AskAIError(Exception):
    """Base exception for all ask-ai errors."""
    pass


class AskAIConfigError(AskAIError):
    """Raised when configuration (like API keys) is missing or invalid."""
    pass


class AskAINetworkError(AskAIError):
    """Raised when a network connection fails (timeout, disconnect)."""
    pass


class AskAIRateLimitError(AskAIError):
    """Raised when the provider rate limits the request (429)."""
    pass


class ProviderError(AskAIError):
    """Raised when the provider API fails (e.g. 500 error or bad request)."""
    retry_after: _RetryHint = None
    retry_after_ms: _RetryHint = None


def safe_provider_error_label(provider: str, error: Exception) -> str:
    """Describe a failed provider attempt without exposing exception content."""
    return f"{provider}: {type(error).__name__}"


class ProviderAuthError(ProviderError):
    """Raised when provider authentication fails."""
    pass


class ProviderRateLimitError(AskAIRateLimitError, ProviderError):
    """Raised when a provider rate-limits a request."""
    pass


class ProviderTimeoutError(AskAINetworkError, ProviderError):
    """Raised when a provider request times out."""
    pass


class ProviderConnectionError(AskAINetworkError, ProviderError):
    """Raised when a provider request fails due to a network connection error."""
    pass


class ProviderInvalidRequestError(ProviderError):
    """Raised when a provider rejects request parameters."""
    pass


class ProviderUnavailableError(ProviderError):
    """Raised when a provider is temporarily unavailable."""
    pass


class MediaTypeNotSupportedError(AskAIError):
    """Raised when a provider can't handle the requested media type."""
    pass


class MediaSecurityError(AskAIError):
    """Raised when media violates URL, MIME, size, or download policy."""
    pass


class AskAIParsingError(AskAIError):
    """Raised when expect_json is True but the response cannot be parsed."""
    pass


class StructuredValidationError(AskAIParsingError):
    """Raised when structured output does not match the requested schema."""

    _usage: Optional[Usage] = None


class StreamNotSupportedError(AskAIError):
    """Raised when streaming is requested but the provider doesn't support it."""
    pass


# Alias for backwards compatibility
APIKeyError = AskAIConfigError


def _classify_provider_exception(error: Exception, provider: str, operation: str = "request") -> ProviderError:
    """Map SDK-specific exceptions to stable ask-ai provider exceptions."""
    status_code = getattr(error, "status_code", None)
    if status_code is None:
        response = getattr(error, "response", None)
        status_code = getattr(response, "status_code", None)
    if status_code is None:
        status_code = getattr(error, "code", None)

    error_text = str(error).lower()
    error_name = error.__class__.__name__.lower()
    prefix = f"{provider} {operation} failed"

    if isinstance(status_code, int):
        if status_code in (401, 403):
            return ProviderAuthError(f"{prefix}: {type(error).__name__}")
        if status_code == 429:
            return ProviderRateLimitError(f"{prefix}: {type(error).__name__}")
        if status_code == 408:
            return ProviderTimeoutError(f"{prefix}: {type(error).__name__}")
        if status_code >= 500:
            return ProviderUnavailableError(f"{prefix}: {type(error).__name__}")
        if 400 <= status_code < 500:
            return ProviderInvalidRequestError(f"{prefix}: {type(error).__name__}")

    if any(
        marker in error_name or marker in error_text
        for marker in ("authentication", "autherror", "invalid api key", "unauthorized", "forbidden")
    ):
        return ProviderAuthError(f"{prefix}: {type(error).__name__}")
    if any(
        marker in error_name or marker in error_text
        for marker in ("ratelimit", "rate_limit", "rate limit", "too many requests")
    ):
        return ProviderRateLimitError(f"{prefix}: {type(error).__name__}")
    if any(marker in error_name or marker in error_text for marker in ("timeout", "timed out")):
        return ProviderTimeoutError(f"{prefix}: {type(error).__name__}")
    if any(
        marker in error_name or marker in error_text
        for marker in (
            "connecterror",
            "connectionerror",
            "connection reset",
            "connection refused",
            "connection error",
        )
    ):
        return ProviderConnectionError(f"{prefix}: {type(error).__name__}")
    if any(
        marker in error_name or marker in error_text
        for marker in ("badrequest", "invalid request", "validationerror", "unprocessable")
    ):
        return ProviderInvalidRequestError(f"{prefix}: {type(error).__name__}")
    return ProviderError(f"{prefix}: {type(error).__name__}")


def _retry_hints(error: Exception) -> tuple[_RetryHint, _RetryHint]:
    """Keep just the two delay fields from SDK responses and custom providers."""
    seconds = getattr(error, "retry_after", None)
    milliseconds = getattr(error, "retry_after_ms", None)
    for source in (getattr(error, "response", None), error):
        headers = getattr(source, "headers", None)
        if isinstance(headers, Mapping):
            for name, value in headers.items():
                key = str(name).lower()
                if seconds is None and key == "retry-after":
                    seconds = value
                if milliseconds is None and key == "retry-after-ms":
                    milliseconds = value
    return seconds, milliseconds


def map_provider_exception(error: Exception, provider: str, operation: str = "request") -> ProviderError:
    """Keep the retry hint without exposing SDK headers, credentials or response bodies."""
    if isinstance(error, ProviderError):
        return error
    mapped = _classify_provider_exception(error, provider, operation)
    mapped.retry_after, mapped.retry_after_ms = _retry_hints(error)
    return mapped
