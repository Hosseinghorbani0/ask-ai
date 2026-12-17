import asyncio
import logging
import math
import os
import random
import threading
import time
import weakref
from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator, Generator, Iterator
from concurrent.futures import CancelledError as FutureCancelledError
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextlib import aclosing, closing
from dataclasses import replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any, Optional, TypeVar, Union

from ._budget import RequestBudget, RetryDiagnostic, count
from ._dispatch import (
    aiter_before,
    async_fallback_client,
    await_before,
    before_redispatch,
    check_deadline,
    close_async_resource,
    deadline_from,
    fallback_client,
    iter_before,
    open_async_stream,
    remaining,
    safe_aclose,
    safe_close,
)
from ._json import JSONValue as JSONValue
from .capabilities import Capabilities
from .config import CONFIG_OPTION_NAMES, AdvancedConfig, expand_options, validate_option_names
from .events import Completed, Error, TextDelta, ToolCall, UsageUpdate, _FinishReason
from .exceptions import (
    MediaTypeNotSupportedError,
    ProviderError,
    ProviderTimeoutError,
    StreamNotSupportedError,
    StructuredValidationError,
    _retry_hints,
    safe_provider_error_label,
)
from .media import AudioObject, ImageObject
from .observability import Observability, ResponseMetadata, Usage, usage_from_fields

if TYPE_CHECKING:
    from .session import ConversationSession

logger = logging.getLogger("ask_ai")
DEFAULT_RETRY_COUNT = 2
MAX_RETRY_DELAY = 30.0


def _validate_stream_output(options: dict[str, Any], validation_retries: int) -> None:
    if (
        options.get("response_model") is not None
        or validation_retries
        or options.get("output_type") in ("image", "audio")
    ):
        raise NotImplementedError("Structured or media output is not supported for streaming.")


def _retry_seconds(value: Any, *, milliseconds: bool = False) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        seconds = float(value)
        if milliseconds:
            seconds /= 1000
    except (TypeError, ValueError, OverflowError):
        if milliseconds:
            return None
        try:
            retry_at = parsedate_to_datetime(str(value))
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            seconds = (retry_at - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return None
    return max(0.0, seconds) if math.isfinite(seconds) else None


def _retry_after_seconds(error: Exception) -> Optional[float]:
    seconds, milliseconds = _retry_hints(error)
    hints = (_retry_seconds(seconds), _retry_seconds(milliseconds, milliseconds=True))
    return max((delay for delay in hints if delay is not None), default=None)


def _retry_delay(error: Exception, attempts: int) -> float:
    exponential = min(2**min(attempts, 5) + random.uniform(0, 1), MAX_RETRY_DELAY)
    retry_after = _retry_after_seconds(error)
    if retry_after is not None and retry_after > threading.TIMEOUT_MAX:
        raise ProviderTimeoutError("Retry-After exceeds the supported wait time.") from error
    return max(exponential, retry_after or 0.0)


class Response:
    """
    Unified response object for all ask-ai requests.
    """
    def __init__(
        self,
        text: str = "",
        media: Union[ImageObject, AudioObject, None] = None,
        response_model: Any = None,
        metadata: Optional[ResponseMetadata] = None,
        usage: Optional[Usage] = None,
        finish_reason: Optional[str] = None,
        **kwargs,
    ):
        self._raw_text = text
        self.media = media
        self.response_model = response_model
        self.metadata = metadata
        self.usage = usage
        self.finish_reason = finish_reason
        self._kwargs = kwargs

    @property
    def text(self) -> str:
        text = self._raw_text
        if self._kwargs.get('strip'):
            from .utils import strip_tags
            text = strip_tags(text)
        if self._kwargs.get('clean'):
            from .utils import clean_markdown
            text = clean_markdown(text)
        if self._kwargs.get('code'):
            from .utils import extract_code
            text = extract_code(text)
        return text

    @property
    def raw(self) -> str:
        """Return the unmodified provider text."""
        return self._raw_text

    @property
    def parsed(self) -> Any:
        """Return the validated structured response, if one was requested."""
        if self.response_model is None:
            raise ValueError("No response_model was specified for this request.")
        from .structured import parse_structured
        if getattr(self, "_parsed_model", None) is not self.response_model:
            self._parsed_value = parse_structured(self._raw_text, self.response_model)
            self._parsed_model = self.response_model
        return self._parsed_value

    @property
    def json(self) -> JSONValue:
        """Returns parsed JSON. If 'json=True' was passed, this is highly reliable."""
        from .utils import parse_json
        return parse_json(self._raw_text)

    @property
    def pydantic(self) -> Any:
        """Returns parsed Pydantic model instance if response_model was provided."""
        if self.response_model is None:
            raise ValueError("No response_model was specified for this request.")
        return self.parsed

    def to_model(self, model_class: Any) -> Any:
        """Parse and validate the response text against a supported model."""
        from .structured import parse_structured
        return parse_structured(self._raw_text, model_class)

    def __str__(self) -> str:
        return self.text

    def __repr__(self) -> str:
        return f"<Response length={len(self._raw_text)}>"

    def save(self, path: str) -> None:
        """Smart save based on content type."""
        if self.media:
            self.media.save(path)
        else:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.text)


StreamEvent = Union[TextDelta, ToolCall, UsageUpdate, Error, Completed[Response]]
_ProviderT = TypeVar("_ProviderT", bound="BaseProvider")


class _StreamSummary:
    """Accumulate text once and retain the last usage snapshot, never tool arguments."""

    def __init__(self) -> None:
        self.text: list[str] = []
        self.usage: Optional[UsageUpdate] = None
        self.terminal: Optional[Union[Completed[Response], Error]] = None
        self.finish_reason: Optional[str] = None

    def record(self, event: Union[StreamEvent, _FinishReason]) -> bool:
        if isinstance(event, _FinishReason):
            self.finish_reason = event.value
            return True
        if isinstance(event, (Completed, Error)):
            self.terminal = event
            return True
        if isinstance(event, TextDelta):
            self.text.append(event.text)
        elif isinstance(event, UsageUpdate):
            self.usage = event
        return False


def _emit(middleware: Observability, event: dict[str, Any]) -> None:
    try:
        middleware.emit(event)
    except Exception as exc:
        # Custom middleware may override emit(). Telemetry cannot authorize replay.
        logger.warning("Observability callback failed: %s", type(exc).__name__)


class BaseProvider:
    """
    Abstract base class for all AI providers.
    Implements the core 'ask' logic and configuration management.
    """
    declared_capabilities = Capabilities()
    _api_key_env = ""
    _sdk_extra = ""
    option_names: frozenset[str] = frozenset()
    unsupported_options: frozenset[str] = frozenset()

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        persona: Optional[str] = None,
        strict_options: bool = False,
        **kwargs,
    ):
        kwargs = expand_options(kwargs)
        self.strict_options = strict_options
        self._validate_option_names(kwargs, CONFIG_OPTION_NAMES | self.option_names, strict_options)
        # Zero-Config: Try env var if key not provided
        self.api_key = api_key or os.environ.get(self._get_api_key_env_var())
        self.model = model or self._get_default_model()
        self.persona = persona
        self.config = AdvancedConfig(**kwargs)
        self._middleware: list[Observability] = []
        self._async_client_loop_ref: Optional[weakref.ReferenceType[asyncio.AbstractEventLoop]] = None

    @staticmethod
    def _disable_redirects(client: Any) -> None:
        # SDK-managed HTTPX clients often replay POST bodies on 307/308 by default.
        transport = getattr(client, "_client", None)
        if transport is not None and hasattr(transport, "follow_redirects"):
            transport.follow_redirects = False

    def _check_async_client_loop(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        owner_ref = getattr(self, "_async_client_loop_ref", None)
        if owner_ref is None:
            self._async_client_loop_ref = weakref.ref(loop)
        elif owner_ref() is not loop:
            raise RuntimeError(
                "This provider's async client is bound to another event loop. "
                "Create a provider per loop or use one long-lived loop."
            )

    def close(self) -> None:
        """Close the provider's synchronous client, if it has one."""
        client = getattr(self, "client", None)
        close = getattr(client, "close", None)
        if callable(close):
            close()

    async def aclose(self) -> None:
        """Close the provider's asynchronous client, if it has one."""
        client = getattr(self, "_async_client", None)
        try:
            await close_async_resource(client)
        finally:
            self.close()

    def __enter__(self: _ProviderT) -> _ProviderT:
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    async def __aenter__(self: _ProviderT) -> _ProviderT:
        return self

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        await self.aclose()

    @property
    def _retry_count(self) -> int:
        diagnostic = getattr(self, "_retry_diagnostic", None)
        return diagnostic.get() if diagnostic is not None else 0

    @_retry_count.setter
    def _retry_count(self, value: int) -> None:
        diagnostic = getattr(self, "_retry_diagnostic", None)
        if diagnostic is None:
            if not value:
                return
            diagnostic = self.__dict__.setdefault("_retry_diagnostic", RetryDiagnostic())
        diagnostic.set(value)

    @staticmethod
    def _validate_option_names(options, allowed, strict=False):
        validate_option_names(options, allowed, strict)

    def use(self: _ProviderT, middleware: Observability) -> _ProviderT:
        """Attach optional observability middleware and return this provider."""
        self._middleware.append(middleware)
        return self

    def session(
        self,
        max_messages: Optional[int] = None,
        strict_options: Optional[bool] = None,
        **kwargs,
    ) -> "ConversationSession":
        kwargs = expand_options(kwargs)
        strict = (
            getattr(self, "strict_options", False)
            if strict_options is None
            else strict_options
        )
        validate_option_names(kwargs, CONFIG_OPTION_NAMES | self.option_names | {"max_messages"}, strict)
        from .session import ConversationSession
        return ConversationSession(
            self,
            max_messages=max_messages,
            strict_options=strict,
            defaults=AdvancedConfig(**kwargs),
        )

    def capabilities(self) -> Capabilities:
        """Subclasses may override this for configuration-specific capabilities."""
        return self.declared_capabilities

    def _attach_metadata(
        self, response: Response, started_at: float, retry_count: int, *, stream: bool = False,
        prior_validation_usage: tuple[Optional[Usage], ...] = (),
    ) -> Response:
        usage = getattr(response, "usage", None)
        if isinstance(usage, dict):
            usage = usage_from_fields(usage, "input_tokens", "output_tokens", "total_tokens")
        model = response._kwargs.get("media_model", self.model) if response.media is not None else self.model
        metadata = ResponseMetadata(
            provider=self.__class__.__name__,
            model=model,
            latency_ms=(time.perf_counter() - started_at) * 1000,
            retry_count=retry_count,
            usage=usage,
            prior_validation_usage=prior_validation_usage,
            estimated_cost=None,
        )
        response.metadata = metadata
        for middleware in getattr(self, "_middleware", []):
            cost = None
            if response.media is None:
                try:
                    cost = middleware.cost(model, usage)
                except Exception as exc:
                    logger.warning("Cost estimation failed: %s", type(exc).__name__)
            current = metadata
            if cost is not None:
                current = replace(metadata, estimated_cost=cost)
                response.metadata = current
            event: dict[str, Any] = {"type": "completed", "metadata": current}
            if not stream:
                event["response"] = response
            _emit(middleware, event)
        return response

    def _attach_failure_metadata(
        self, error: Exception, started_at: float, retry_count: int, *,
        stream_usage: Optional[UsageUpdate] = None,
        prior_validation_usage: tuple[Optional[Usage], ...] = (),
    ) -> None:
        usage = error._usage if isinstance(error, StructuredValidationError) else None
        if stream_usage is not None:
            usage = usage_from_fields(stream_usage, "input_tokens", "output_tokens", "total_tokens")
        metadata = ResponseMetadata(
            provider=self.__class__.__name__,
            model=self.model,
            latency_ms=(time.perf_counter() - started_at) * 1000,
            retry_count=retry_count,
            failure_reason=type(error).__name__,
            usage=usage,
            prior_validation_usage=prior_validation_usage,
        )
        for middleware in getattr(self, "_middleware", []):
            _emit(
                middleware,
                {
                    "type": "failed",
                    "metadata": metadata,
                    "error": {
                        "provider": self.__class__.__name__,
                        "type": type(error).__name__,
                    },
                }
            )

    def _finish_stream(
        self, summary: _StreamSummary, started_at: float, retry_count: int
    ) -> Union[Completed[Response], Error]:
        end = summary.terminal
        if isinstance(end, Error):
            self._attach_failure_metadata(end.error, started_at, retry_count, stream_usage=summary.usage)
            return end
        response = end.response if end is not None else None
        if response is None:
            response = Response(text="".join(summary.text), finish_reason=summary.finish_reason)
        usage = end.usage if end is not None and end.usage is not None else summary.usage
        if usage is not None:
            response.usage = usage_from_fields(usage, "input_tokens", "output_tokens", "total_tokens")
        self._attach_metadata(response, started_at, retry_count, stream=True)
        return Completed(response=response, usage=usage)

    def _validation_retry_messages(
        self, messages: list[dict[str, str]], response: Response, error: StructuredValidationError
    ) -> list[dict[str, str]]:
        return [
            *messages,
            {"role": "assistant", "content": response.raw},
            {
                "role": "user",
                "content": (
                    "Your previous response failed schema validation: "
                    f"{error}. Return a corrected JSON response only."
                ),
            },
        ]

    def _execute_response(
        self,
        messages: list[dict[str, str]],
        config: AdvancedConfig,
        output_type: Optional[str],
        retry: int,
        response_model: Any,
        validation_retries: int,
        started_at: float,
    ) -> Response:
        if validation_retries < 0:
            raise ValueError("validation_retries must be non-negative.")
        request_messages = messages
        prior: list[Optional[Usage]] = []
        deadline = self._create_deadline(config)
        try:
            for attempt in range(validation_retries + 1):
                response = self._execute_with_retry(
                    self._send_request,
                    request_messages,
                    config,
                    output_type,
                    retry,
                    deadline=deadline,
                )
                response._kwargs.update(
                    {
                        option: config.extra[option]
                        for option in ("clean", "strip", "code")
                        if option in config.extra
                    }
                )
                if response_model is None:
                    return self._attach_metadata(response, started_at, config._retry_count)
                response.response_model = response_model
                try:
                    response.parsed
                except StructuredValidationError as error:
                    check_deadline(deadline)
                    usage = usage_from_fields(response.usage, "input_tokens", "output_tokens", "total_tokens")
                    if attempt == validation_retries or not self._can_attempt(config):
                        error._usage = usage
                        raise
                    request_messages = self._validation_retry_messages(messages, response, error)
                    prior.append(usage)
                else:
                    check_deadline(deadline)
                    return self._attach_metadata(
                        response, started_at, config._retry_count, prior_validation_usage=tuple(prior)
                    )
            raise RuntimeError("Structured validation retry loop exited unexpectedly.")
        except Exception as error:
            self._attach_failure_metadata(
                error, started_at, config._retry_count, prior_validation_usage=tuple(prior)
            )
            raise

    async def _execute_response_async(
        self,
        messages: list[dict[str, str]],
        config: AdvancedConfig,
        output_type: Optional[str],
        retry: int,
        response_model: Any,
        validation_retries: int,
        started_at: float,
    ) -> Response:
        if validation_retries < 0:
            raise ValueError("validation_retries must be non-negative.")
        request_messages = messages
        prior: list[Optional[Usage]] = []
        deadline = self._create_deadline(config)
        try:
            for attempt in range(validation_retries + 1):
                if attempt:
                    await before_redispatch()
                response = await self._execute_with_retry_async(
                    self._send_request_async,
                    request_messages,
                    config,
                    output_type,
                    retry,
                    deadline=deadline,
                )
                response._kwargs.update(
                    {
                        option: config.extra[option]
                        for option in ("clean", "strip", "code")
                        if option in config.extra
                    }
                )
                if response_model is None:
                    return self._attach_metadata(response, started_at, config._retry_count)
                response.response_model = response_model
                try:
                    response.parsed
                except StructuredValidationError as error:
                    check_deadline(deadline)
                    usage = usage_from_fields(response.usage, "input_tokens", "output_tokens", "total_tokens")
                    if attempt == validation_retries or not self._can_attempt(config):
                        error._usage = usage
                        raise
                    request_messages = self._validation_retry_messages(messages, response, error)
                    prior.append(usage)
                else:
                    check_deadline(deadline)
                    return self._attach_metadata(
                        response, started_at, config._retry_count, prior_validation_usage=tuple(prior)
                    )
            raise RuntimeError("Structured validation retry loop exited unexpectedly.")
        except Exception as error:
            self._attach_failure_metadata(
                error, started_at, config._retry_count, prior_validation_usage=tuple(prior)
            )
            raise

    def _get_api_key_env_var(self) -> str:
        """Return the credential variable name, preserving the custom provider hook."""
        if not self._api_key_env:
            raise NotImplementedError
        return self._api_key_env

    def _get_default_model(self) -> str:
        """Subclasses should return a default model"""
        raise NotImplementedError

    def advanced(self, **kwargs) -> None:
        """
        Update global advanced settings for this instance.
        Merges new settings with existing ones.
        """
        kwargs = expand_options(kwargs)
        strict = kwargs.pop("strict_options", self.strict_options)
        self._validate_option_names(kwargs, CONFIG_OPTION_NAMES | self.option_names, strict)
        self.strict_options = strict
        self.config = self.config.merge(AdvancedConfig(**kwargs))

    # ─── Sync API ───────────────────────────────────────────

    def ask(self, query: str, **kwargs) -> Response:
        """
        The main entry point. Sync version.
        Detects intent, manages config, and returns a unified Response.
        """
        providers = kwargs.pop("providers", None) or kwargs.pop("fallback", None)
        if providers:
            if not isinstance(providers, (list, tuple)):
                providers = [providers]
            fallback_plan, fallback_options, fallback_deadline = self._fallback_plan(
                providers, kwargs
            )
            errors = []
            last_error = None
            for p, retry in fallback_plan:
                if not fallback_options["_budget"].available:
                    break
                check_deadline(fallback_deadline)
                try:
                    with fallback_client(p) as client:
                        options = self._fallback_options(fallback_options, fallback_deadline, retry, client)
                        response = client.ask(query, **options)
                        check_deadline(fallback_deadline)
                        return response
                except Exception as e:
                    if not self._is_retryable_error(e):
                        raise
                    check_deadline(fallback_deadline)
                    last_error = e
                    provider_name = p.__name__ if isinstance(p, type) else type(p).__name__
                    errors.append(safe_provider_error_label(provider_name, e))
                    logger.warning(
                        "Provider fallback failed for %s: %s",
                        provider_name,
                        type(e).__name__,
                    )
            raise ProviderError(f"All fallback providers failed: {errors}") from last_error

        started_at = time.perf_counter()
        final_config = self._build_final_config(kwargs)
        messages = self._prepare_messages(query, final_config)
        output_type = final_config.extra.get('output_type')
        retry = final_config.extra.get("retry", DEFAULT_RETRY_COUNT)
        response_model = final_config.extra.get('response_model')
        validation_retries = final_config.extra.get("validation_retries", 0)

        return self._execute_response(
            messages, final_config, output_type, retry,
            response_model, validation_retries, started_at,
        )

    def ask_stream(self, query: str, **kwargs) -> Generator[str, None, None]:
        """
        Streaming text generation. Yields text chunks.
        """
        providers = kwargs.pop("providers", None) or kwargs.pop("fallback", None)
        if providers:
            if not isinstance(providers, (list, tuple)):
                providers = [providers]
            fallback_plan, fallback_options, fallback_deadline = self._fallback_plan(
                providers, kwargs
            )
            errors = []
            last_error = None
            for p, retry in fallback_plan:
                if not fallback_options["_budget"].available:
                    break
                check_deadline(fallback_deadline)
                emitted = False
                try:
                    with fallback_client(p) as client:
                        options = self._fallback_options(
                            fallback_options, fallback_deadline, retry, client, streaming=True
                        )
                        source = client.ask_stream(query, **options)
                        with closing(iter_before(source, fallback_deadline, client=client)) as stream:
                            for chunk in stream:
                                emitted = True
                                yield chunk
                        return
                except Exception as e:
                    if emitted or not self._is_retryable_error(e):
                        raise
                    check_deadline(fallback_deadline)
                    last_error = e
                    provider_name = p.__name__ if isinstance(p, type) else type(p).__name__
                    errors.append(safe_provider_error_label(provider_name, e))
                    logger.warning(
                        "Provider fallback failed for %s: %s",
                        provider_name,
                        type(e).__name__,
                    )
            raise ProviderError(f"All fallback providers failed: {errors}") from last_error

        final_config = self._build_final_config(kwargs, streaming=True)
        messages = self._prepare_messages(query, final_config)
        retry = final_config.extra.get("retry", DEFAULT_RETRY_COUNT)
        yield from self._iter_with_retry(
            lambda: self._send_request_stream(messages, final_config),
            retry,
            deadline=self._create_deadline(final_config),
            config=final_config,
        )

    def ask_stream_events(self, query: str, **kwargs) -> Generator[StreamEvent, None, None]:
        """Yield typed events while preserving the legacy text stream API."""
        fallback_providers = kwargs.pop("providers", None) or kwargs.pop("fallback", None)
        if fallback_providers:
            if not isinstance(fallback_providers, (list, tuple)):
                fallback_providers = [fallback_providers]
            fallback_plan, fallback_options, fallback_deadline = self._fallback_plan(
                fallback_providers, kwargs
            )
            last_error = None
            for provider, retry in fallback_plan:
                if not fallback_options["_budget"].available:
                    break
                check_deadline(fallback_deadline)
                emitted = False
                try:
                    with fallback_client(provider) as client:
                        options = self._fallback_options(
                            fallback_options, fallback_deadline, retry, client, streaming=True
                        )
                        stream_events = getattr(client, "ask_stream_events", None)
                        if not callable(stream_events):
                            raise StreamNotSupportedError(
                                "Typed stream fallback requires a provider with ask_stream_events()."
                            )
                        source = stream_events(query, **options)
                        with closing(iter_before(source, fallback_deadline, client=client)) as stream:
                            for event in stream:
                                if isinstance(event, Error):
                                    if not emitted and event.emitted_chunks == 0:
                                        if not self._is_retryable_error(event.error):
                                            yield event
                                            return
                                        last_error = event
                                        break
                                    yield event
                                    return
                                emitted = True
                                yield event
                            else:
                                return
                except Exception as error:
                    if emitted:
                        raise
                    if not self._is_retryable_error(error):
                        yield Error(error=error, emitted_chunks=0)
                        return
                    check_deadline(fallback_deadline)
                    last_error = Error(error=error, emitted_chunks=0)
            if last_error is not None:
                yield last_error
            return

        started_at = time.perf_counter()
        summary = _StreamSummary()
        final_config = self._build_final_config(kwargs, streaming=True)
        messages = self._prepare_messages(query, final_config)
        retry = final_config.extra.get("retry", DEFAULT_RETRY_COUNT)
        try:
            with closing(self._iter_with_retry(
                lambda: self._send_request_stream_events(messages, final_config),
                retry,
                deadline=self._create_deadline(final_config),
                config=final_config,
            )) as stream:
                for event in stream:
                    if summary.record(event):
                        break
                    yield event
        except Exception as error:
            summary.terminal = Error(error=error, emitted_chunks=len(summary.text))
        yield self._finish_stream(summary, started_at, final_config._retry_count)

    # ─── Async API ──────────────────────────────────────────

    async def ask_async(self, query: str, **kwargs) -> Response:
        """
        Native async version of ask().
        Uses provider's async client directly — no thread pool wrapping.
        """
        providers = kwargs.pop("providers", None) or kwargs.pop("fallback", None)
        if providers:
            if not isinstance(providers, (list, tuple)):
                providers = [providers]
            fallback_plan, fallback_options, fallback_deadline = self._fallback_plan(
                providers, kwargs
            )
            errors = []
            last_error = None
            for p, retry in fallback_plan:
                if not fallback_options["_budget"].available:
                    break
                if last_error is not None:
                    await before_redispatch()
                check_deadline(fallback_deadline)
                try:
                    async with async_fallback_client(p) as client:
                        options = self._fallback_options(fallback_options, fallback_deadline, retry, client)
                        return await await_before(lambda: client.ask_async(query, **options), fallback_deadline)
                except Exception as e:
                    if not self._is_retryable_error(e):
                        raise
                    check_deadline(fallback_deadline)
                    last_error = e
                    provider_name = p.__name__ if isinstance(p, type) else type(p).__name__
                    errors.append(safe_provider_error_label(provider_name, e))
                    logger.warning(
                        "Provider fallback failed for %s: %s",
                        provider_name,
                        type(e).__name__,
                    )
            raise ProviderError(f"All fallback providers failed: {errors}") from last_error

        started_at = time.perf_counter()
        final_config = self._build_final_config(kwargs)
        messages = self._prepare_messages(query, final_config)
        output_type = final_config.extra.get('output_type')
        retry = final_config.extra.get("retry", DEFAULT_RETRY_COUNT)
        response_model = final_config.extra.get('response_model')
        validation_retries = final_config.extra.get("validation_retries", 0)

        return await self._execute_response_async(
            messages, final_config, output_type, retry,
            response_model, validation_retries, started_at,
        )

    async def ask_stream_async(self, query: str, **kwargs) -> AsyncGenerator[str, None]:
        """
        Async streaming text generation. Yields text chunks.
        """
        providers = kwargs.pop("providers", None) or kwargs.pop("fallback", None)
        if providers:
            if not isinstance(providers, (list, tuple)):
                providers = [providers]
            fallback_plan, fallback_options, fallback_deadline = self._fallback_plan(
                providers, kwargs
            )
            errors = []
            last_error = None
            for p, retry in fallback_plan:
                if not fallback_options["_budget"].available:
                    break
                if last_error is not None:
                    await before_redispatch()
                check_deadline(fallback_deadline)
                emitted = False
                try:
                    async with async_fallback_client(p) as client:
                        options = self._fallback_options(
                            fallback_options, fallback_deadline, retry, client, streaming=True
                        )
                        source = open_async_stream(client.ask_stream_async, query, **options)
                        async with aclosing(aiter_before(source, fallback_deadline, client=client)) as stream:
                            async for chunk in stream:
                                emitted = True
                                yield chunk
                        return
                except Exception as e:
                    if emitted or not self._is_retryable_error(e):
                        raise
                    check_deadline(fallback_deadline)
                    last_error = e
                    provider_name = p.__name__ if isinstance(p, type) else type(p).__name__
                    errors.append(safe_provider_error_label(provider_name, e))
                    logger.warning(
                        "Provider fallback failed for %s: %s",
                        provider_name,
                        type(e).__name__,
                    )
            raise ProviderError(f"All fallback providers failed: {errors}") from last_error

        final_config = self._build_final_config(kwargs, streaming=True)
        messages = self._prepare_messages(query, final_config)
        retry = final_config.extra.get("retry", DEFAULT_RETRY_COUNT)
        async with aclosing(self._aiter_with_retry(
            lambda: open_async_stream(self._send_request_stream_async, messages, final_config),
            retry,
            deadline=self._create_deadline(final_config),
            config=final_config,
        )) as stream:
            async for chunk in stream:
                yield chunk

    async def ask_stream_events_async(self, query: str, **kwargs) -> AsyncGenerator[StreamEvent, None]:
        """Yield typed events while preserving the legacy async text stream API."""
        fallback_providers = kwargs.pop("providers", None) or kwargs.pop("fallback", None)
        if fallback_providers:
            if not isinstance(fallback_providers, (list, tuple)):
                fallback_providers = [fallback_providers]
            fallback_plan, fallback_options, fallback_deadline = self._fallback_plan(
                fallback_providers, kwargs
            )
            last_error = None
            for provider, retry in fallback_plan:
                if not fallback_options["_budget"].available:
                    break
                if last_error is not None:
                    await before_redispatch()
                check_deadline(fallback_deadline)
                emitted = False
                try:
                    async with async_fallback_client(provider) as client:
                        options = self._fallback_options(
                            fallback_options, fallback_deadline, retry, client, streaming=True
                        )
                        stream_events = getattr(client, "ask_stream_events_async", None)
                        if not callable(stream_events):
                            raise StreamNotSupportedError(
                                "Typed stream fallback requires a provider with ask_stream_events_async()."
                            )
                        source = open_async_stream(stream_events, query, **options)
                        async with aclosing(aiter_before(source, fallback_deadline, client=client)) as stream:
                            async for event in stream:
                                if isinstance(event, Error):
                                    if not emitted and event.emitted_chunks == 0:
                                        if not self._is_retryable_error(event.error):
                                            yield event
                                            return
                                        last_error = event
                                        break
                                    yield event
                                    return
                                emitted = True
                                yield event
                            else:
                                return
                except Exception as error:
                    if emitted:
                        raise
                    if not self._is_retryable_error(error):
                        yield Error(error=error, emitted_chunks=0)
                        return
                    check_deadline(fallback_deadline)
                    last_error = Error(error=error, emitted_chunks=0)
            if last_error is not None:
                yield last_error
            return

        started_at = time.perf_counter()
        summary = _StreamSummary()
        final_config = self._build_final_config(kwargs, streaming=True)
        messages = self._prepare_messages(query, final_config)
        retry = final_config.extra.get("retry", DEFAULT_RETRY_COUNT)
        try:
            async with aclosing(self._aiter_with_retry(
                lambda: open_async_stream(self._send_request_stream_events_async, messages, final_config),
                retry,
                deadline=self._create_deadline(final_config),
                config=final_config,
            )) as stream:
                async for event in stream:
                    if summary.record(event):
                        break
                    yield event
        except Exception as error:
            summary.terminal = Error(error=error, emitted_chunks=len(summary.text))
        yield self._finish_stream(summary, started_at, final_config._retry_count)

    # ─── Config Helpers ─────────────────────────────────────

    def _validate_media_config(self, config: AdvancedConfig) -> None:
        """Provider hook for validating explicit generation before a paid request."""

    def _build_final_config(
        self, kwargs: dict[str, Any], *, streaming: bool = False,
        defaults: Optional[AdvancedConfig] = None,
    ) -> AdvancedConfig:
        """Build final config by merging global config with per-request kwargs."""
        options = expand_options(kwargs)
        parent = options.pop("_budget", None)
        strict = options.pop("strict_options", getattr(self, "strict_options", False))
        validate_option_names(
            options,
            CONFIG_OPTION_NAMES
            | self.option_names
            | {"strict_options", "providers", "fallback"},
            strict,
        )
        base = self.config if defaults is None else self.config.merge(defaults)
        final_config = base.merge(AdvancedConfig(**options))
        options = final_config.extra
        if final_config.max_tokens is not None:
            count(final_config.max_tokens, "max_tokens", 1)
        for name in self.unsupported_options:
            if getattr(final_config, name, None) is not None:
                raise ValueError(f"{self.__class__.__name__} does not support {name}.")
        if options.get("image") is not None:
            raise MediaTypeNotSupportedError(
                "Image input is not supported by the public ask() API yet."
            )
        output_type = options.get("output_type")
        if output_type not in (None, "text", "image", "audio"):
            raise ValueError(f"Unsupported output_type: {output_type!r}.")
        if output_type == "image" and not self.capabilities().image_generation:
            raise MediaTypeNotSupportedError(
                f"{self.__class__.__name__} does not support image generation."
            )
        if output_type == "audio" and not self.capabilities().audio_generation:
            raise MediaTypeNotSupportedError(
                f"{self.__class__.__name__} does not support audio generation."
            )
        if output_type in ("image", "audio"):
            if options.get("json"):
                raise ValueError("json requires text output.")
            self._validate_media_config(final_config)
        structured = options.get("response_model") is not None
        retry = count(options.get("retry", DEFAULT_RETRY_COUNT), "retry")
        validation = count(options.get("validation_retries", 0), "validation_retries")
        if streaming:
            _validate_stream_output(options, validation)
        if validation and not structured:
            raise ValueError("validation_retries requires response_model.")
        if structured and output_type in ("image", "audio"):
            raise ValueError("response_model requires text output.")
        limit = options.get("max_attempts")
        if limit is None:
            limit = 1 + retry + validation + int(structured)
        final_config._budget = RequestBudget(limit, parent)

        timeout = options.get("timeout")
        timeout = float(timeout) if timeout is not None else 30.0
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a finite positive number.")
        options["timeout"] = timeout
        total_timeout = options.get("total_timeout")
        if total_timeout is not None:
            total_timeout = float(total_timeout)
            if not math.isfinite(total_timeout) or total_timeout <= 0:
                raise ValueError("total_timeout must be a finite positive number.")
            final_config.extra["total_timeout"] = total_timeout
            # Start once per call before waiting for a session or preparing a schema.
            final_config._budget.deadline = deadline_from(time.monotonic(), total_timeout)

        return final_config

    @staticmethod
    def _create_deadline(config: AdvancedConfig) -> Optional[float]:
        if config._budget is not None and config._budget.deadline is not None:
            return config._budget.deadline
        total_timeout = config.extra.get("total_timeout")
        if total_timeout is None:
            return None
        return deadline_from(time.monotonic(), float(total_timeout))

    def _fallback_plan(
        self, providers: list[Any], options: dict[str, Any]
    ) -> tuple[list[tuple[Any, int]], dict[str, Any], Optional[float]]:
        settings = getattr(self, "config", None)
        if settings is not None:
            # Forward request settings only. Credentials, endpoints and persona are provider-local.
            common = settings.to_dict()
            extra = common.pop("extra", {})
            common.update({key: value for key, value in extra.items() if key in CONFIG_OPTION_NAMES | self.option_names})
            supplied = expand_options(options)
            if {"prompt", "system", "system_message"} & supplied.keys():
                common.pop("system_message", None)
            fallback_options = {**common, **supplied}
        else:
            fallback_options = expand_options(options)
        configured = getattr(getattr(self, "config", None), "extra", {})
        parent = fallback_options.pop("_budget", None)
        limit = fallback_options.pop("max_attempts", configured.get("max_attempts"))
        retry = count(fallback_options.get("retry", configured.get("retry", DEFAULT_RETRY_COUNT)), "retry")
        validation = count(fallback_options.get("validation_retries", 0), "validation_retries")
        total_budget = len(providers) + retry
        if limit is None:
            limit = total_budget + validation + int(fallback_options.get("response_model") is not None)
        fallback_options["_budget"] = RequestBudget(limit, parent)
        total_budget = min(total_budget, limit)

        provider_slots = min(len(providers), total_budget)
        retry_slots = total_budget - provider_slots
        retries_by_provider = []
        remaining_budget = total_budget
        remaining_retries = retry_slots
        for index, provider in enumerate(providers[:provider_slots]):
            remaining_providers = provider_slots - index - 1
            provider_retries = min(
                remaining_retries,
                max(0, remaining_budget - remaining_providers - 1),
            )
            retries_by_provider.append((provider, provider_retries))
            remaining_budget -= provider_retries + 1
            remaining_retries -= provider_retries

        deadline = self._create_fallback_deadline(fallback_options)
        return retries_by_provider, fallback_options, deadline

    def _create_fallback_deadline(self, options: dict[str, Any]) -> Optional[float]:
        configured_options = getattr(getattr(self, "config", None), "extra", {})
        total_timeout = options.get(
            "total_timeout", configured_options.get("total_timeout")
        )
        if total_timeout is None:
            return None
        total_timeout = float(total_timeout)
        if not math.isfinite(total_timeout) or total_timeout <= 0:
            raise ValueError("total_timeout must be a finite positive number.")
        return deadline_from(time.monotonic(), total_timeout)

    def _fallback_options(
        self,
        options: dict[str, Any],
        deadline: Optional[float],
        retry: int,
        provider: Any,
        *,
        streaming: bool = False,
    ) -> dict[str, Any]:
        attempt_options = self._options_for_provider(provider, {**options, "retry": retry}, streaming=streaming)
        if deadline is not None:
            attempt_options["total_timeout"] = remaining(deadline)
        return attempt_options

    @staticmethod
    def _options_for_provider(
        provider: Any, options: dict[str, Any], *, streaming: bool = False,
    ) -> dict[str, Any]:
        from .router import Router

        if not isinstance(provider, (BaseProvider, Router)):
            if streaming:
                _validate_stream_output(options, count(options.get("validation_retries", 0), "validation_retries"))
            # An external adapter is opaque. Count its dispatch and do not leak internals.
            options = dict(options)
            options.pop("_budget").charge()
        return options

    @staticmethod
    def _can_attempt(config: Optional[AdvancedConfig]) -> bool:
        return config is None or config._budget is None or config._budget.available

    @staticmethod
    def _charge_attempt(config: AdvancedConfig, deadline: Optional[float], attempts: int) -> None:
        if config._budget is not None:
            config._budget.deadline = deadline
            config._budget.charge()
            if attempts:
                config._budget.retry_count += 1

    @staticmethod
    def _apply_deadline(config: AdvancedConfig, deadline: Optional[float]) -> float:
        if deadline is None:
            return float("inf")
        seconds = remaining(deadline)
        configured_timeout = config.extra.get("timeout")
        config.extra["timeout"] = seconds if configured_timeout is None else min(float(configured_timeout), seconds)
        return seconds

    def _prepare_messages(self, query: str, config: AdvancedConfig) -> list[dict[str, str]]:
        """Build the messages list from query, persona, and config."""
        messages = []

        system_msg = config.system_message if config.system_message is not None else (self.persona or "")

        # Smart capability: if json=True or response_model is specified
        response_model = config.extra.get('response_model')
        if response_model is not None:
            from .structured import preflight_schema

            schema = preflight_schema(response_model)
            if schema:
                import json
                schema_str = json.dumps(schema)
                json_instruction = (
                    f"You must respond with valid JSON matching the following JSON schema:\n"
                    f"{schema_str}\n"
                    f"Do not include any markdown markup, explanation, or HTML tags."
                )
            else:
                json_instruction = "You must respond with valid JSON only."

            system_msg = f"{system_msg}\n{json_instruction}".strip()
            config.extra['json'] = True

        elif config.extra.get('json'):
            json_instruction = "You must respond with valid JSON only, without any markdown formatting or tags."
            system_msg = f"{system_msg}\n{json_instruction}".strip()

        if system_msg:
            messages.append({"role": "system", "content": system_msg})

        messages.append({"role": "user", "content": query})
        return messages

    # ─── Retry Logic ────────────────────────────────────────

    def _iter_with_retry(
        self,
        iterator_factory,
        retry: int,
        deadline: Optional[float] = None,
        config: Optional[AdvancedConfig] = None,
    ):
        if retry < 0:
            raise ValueError("retry must be non-negative.")
        if deadline is None and config is not None:
            deadline = self._create_deadline(config)
        attempts = 0
        self._retry_count = 0
        while True:
            emitted = False
            try:
                if config is not None:
                    self._apply_deadline(config, deadline)
                    self._charge_attempt(config, deadline, attempts)
                with closing(iter_before(iterator_factory(), deadline, client=self)) as stream:
                    for item in stream:
                        emitted = True
                        yield item
                self._retry_count = attempts
                return
            except Exception as error:
                if deadline is not None and time.monotonic() >= deadline:
                    raise ProviderTimeoutError("Total request deadline exceeded.") from error
                if emitted or attempts >= retry or not self._can_attempt(config) or not self._is_retryable_error(error):
                    raise
                attempts += 1
                delay = _retry_delay(error, attempts)
                logger.warning(
                    "Transient streaming error (%s). Retrying in %.1fs... (%d/%d)",
                    error.__class__.__name__,
                    delay,
                    attempts,
                    retry,
                )
                if config is not None:
                    remaining = self._apply_deadline(config, deadline)
                    if delay >= remaining:
                        time.sleep(remaining)
                        raise ProviderTimeoutError("Total request deadline exceeded.") from error
                time.sleep(delay)

    async def _aiter_with_retry(
        self,
        iterator_factory,
        retry: int,
        deadline: Optional[float] = None,
        config: Optional[AdvancedConfig] = None,
    ):
        if retry < 0:
            raise ValueError("retry must be non-negative.")
        if deadline is None and config is not None:
            deadline = self._create_deadline(config)
        attempts = 0
        self._retry_count = 0
        while True:
            emitted = False
            try:
                if config is not None:
                    self._apply_deadline(config, deadline)
                    self._charge_attempt(config, deadline, attempts)
                async with aclosing(aiter_before(iterator_factory(), deadline, client=self)) as stream:
                    async for item in stream:
                        emitted = True
                        yield item
                self._retry_count = attempts
                return
            except Exception as error:
                if deadline is not None and time.monotonic() >= deadline:
                    raise ProviderTimeoutError("Total request deadline exceeded.") from error
                if emitted or attempts >= retry or not self._can_attempt(config) or not self._is_retryable_error(error):
                    raise
                attempts += 1
                delay = _retry_delay(error, attempts)
                logger.warning(
                    "Transient async streaming error (%s). Retrying in %.1fs... (%d/%d)",
                    error.__class__.__name__,
                    delay,
                    attempts,
                    retry,
                )
                if config is not None:
                    remaining = self._apply_deadline(config, deadline)
                    if delay >= remaining:
                        await asyncio.sleep(remaining)
                        raise ProviderTimeoutError("Total request deadline exceeded.") from error
                await asyncio.sleep(delay)

    def _execute_with_retry(
        self,
        func,
        messages,
        config,
        output_type,
        retry,
        deadline: Optional[float] = None,
    ):
        """Execute a sync function with exponential backoff + jitter."""
        if retry < 0:
            raise ValueError("retry must be non-negative.")
        if deadline is None:
            deadline = self._create_deadline(config)
        attempts = 0
        last_error = None
        self._retry_count = 0

        while attempts <= retry:
            try:
                self._apply_deadline(config, deadline)
                self._charge_attempt(config, deadline, attempts)
                response = func(messages, config, output_type)
                self._apply_deadline(config, deadline)
                self._retry_count = attempts
                return response
            except Exception as e:
                last_error = e
                if self._is_retryable_error(e) and attempts < retry and self._can_attempt(config):
                    attempts += 1
                    delay = _retry_delay(e, attempts)
                    logger.warning(
                        "Transient error (%s). Retrying in %.1fs... (%d/%d)",
                        e.__class__.__name__, delay, attempts, retry
                    )
                    try:
                        remaining = self._apply_deadline(config, deadline)
                    except ProviderTimeoutError as timeout_error:
                        raise timeout_error from e
                    if delay >= remaining:
                        time.sleep(remaining)
                        raise ProviderTimeoutError("Total request deadline exceeded.") from e
                    time.sleep(delay)
                else:
                    raise

        from .exceptions import AskAINetworkError
        raise AskAINetworkError(f"Request failed after {retry} retries. Last error: {last_error}")

    async def _execute_with_retry_async(
        self,
        func,
        messages,
        config,
        output_type,
        retry,
        deadline: Optional[float] = None,
    ):
        """Execute an async function with exponential backoff + jitter."""
        if retry < 0:
            raise ValueError("retry must be non-negative.")
        if deadline is None:
            deadline = self._create_deadline(config)
        attempts = 0
        last_error = None
        self._retry_count = 0

        while attempts <= retry:
            try:
                self._apply_deadline(config, deadline)
                self._charge_attempt(config, deadline, attempts)
                response = await await_before(lambda: func(messages, config, output_type), deadline)
                self._retry_count = attempts
                return response
            except Exception as e:
                check_deadline(deadline)
                last_error = e
                if self._is_retryable_error(e) and attempts < retry and self._can_attempt(config):
                    attempts += 1
                    delay = _retry_delay(e, attempts)
                    logger.warning(
                        "Transient error (%s). Retrying in %.1fs... (%d/%d)",
                        e.__class__.__name__, delay, attempts, retry
                    )
                    try:
                        remaining = self._apply_deadline(config, deadline)
                    except ProviderTimeoutError as timeout_error:
                        raise timeout_error from e
                    if delay >= remaining:
                        await asyncio.sleep(remaining)
                        raise ProviderTimeoutError("Total request deadline exceeded.") from e
                    await asyncio.sleep(delay)
                else:
                    raise

        from .exceptions import AskAINetworkError
        raise AskAINetworkError(f"Request failed after {retry} retries. Last error: {last_error}")

    @staticmethod
    def _is_retryable_error(e: Exception) -> bool:
        """Dynamically detect rate limits and network timeouts across different provider SDKs."""
        from .exceptions import (
            AskAINetworkError,
            AskAIRateLimitError,
            ProviderRateLimitError,
            ProviderTimeoutError,
            ProviderUnavailableError,
        )
        if isinstance(e, (AskAINetworkError, AskAIRateLimitError, ProviderRateLimitError,
                          ProviderTimeoutError, ProviderUnavailableError)):
            return True
        return False

    # ─── Abstract Methods (Subclasses Must Implement) ──────

    def _send_request(self, messages: list[dict[str, str]], config: AdvancedConfig, output_type: Optional[str] = None) -> Response:
        """Sync request — subclasses must implement."""
        raise NotImplementedError

    async def _send_request_async(self, messages: list[dict[str, str]], config: AdvancedConfig, output_type: Optional[str] = None) -> Response:
        """Async request — subclasses should override for native async."""
        # Default fallback: run sync in thread pool
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._send_request, messages, config, output_type)

    def _send_request_stream(self, messages: list[dict[str, str]], config: AdvancedConfig) -> Iterator[str]:
        """Sync streaming — subclasses should override."""
        raise StreamNotSupportedError(f"{self.__class__.__name__} does not support streaming.")

    def _send_request_stream_events(self, messages: list[dict[str, str]], config: AdvancedConfig) -> Iterator[Any]:
        source = self._send_request_stream(messages, config)
        # The outer retry loop owns the deadline. Acquire and close this source once.
        with closing(iter_before(source, None, client=self)) as stream:
            for index, chunk in enumerate(stream):
                yield TextDelta(text=chunk, index=index)

    async def _send_request_stream_async(self, messages: list[dict[str, str]], config: AdvancedConfig) -> AsyncGenerator[str, None]:
        """Async streaming — subclasses should override for native async."""
        loop = asyncio.get_running_loop()
        items: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=1)
        stop = threading.Event()
        sentinel = object()

        def publish(item: tuple[str, Any]) -> bool:
            coroutine = items.put(item)
            try:
                future = asyncio.run_coroutine_threadsafe(coroutine, loop)
            except RuntimeError:
                coroutine.close()
                return False
            while not stop.is_set():
                try:
                    future.result(timeout=0.05)
                    return True
                except FutureTimeoutError:
                    continue
                except FutureCancelledError:
                    return False
            future.cancel()
            return False

        def produce() -> None:
            iterator = None
            failure = None
            try:
                iterator = iter(self._send_request_stream(messages, config))
                while not stop.is_set():
                    try:
                        chunk = next(iterator)
                    except StopIteration:
                        break
                    if not publish(("item", chunk)):
                        break
            except (Exception, asyncio.CancelledError) as error:
                failure = error
            finally:
                # Ordinary close failures cannot authorize a retry. Forward
                # cancellation across the thread boundary so the reader wakes.
                try:
                    if iterator is not self:
                        safe_close(iterator)
                except asyncio.CancelledError as cancelled:
                    failure = cancelled
                if not stop.is_set():
                    if failure is not None:
                        publish(("error", failure))
                    else:
                        publish(("done", sentinel))

        worker = threading.Thread(target=produce, name="ask-ai-sync-stream", daemon=True)
        worker.start()
        try:
            while True:
                kind, value = await items.get()
                if kind == "done":
                    return
                if kind == "error":
                    raise value
                yield value
        finally:
            stop.set()
            await asyncio.to_thread(worker.join, 0.1)

    async def _send_request_stream_events_async(
        self, messages: list[dict[str, str]], config: AdvancedConfig
    ) -> AsyncIterator[Any]:
        index = 0
        source = open_async_stream(self._send_request_stream_async, messages, config)
        iterator = None
        try:
            iterator = aiter(source)
            while True:
                try:
                    chunk = await anext(iterator)
                except StopAsyncIteration:
                    return
                yield TextDelta(text=chunk, index=index)
                index += 1
        finally:
            # A wrapper may delegate close. Only use its iterator if it lacks cleanup.
            if isinstance(source, AsyncIterable):
                await safe_aclose(
                    None if source is self else source,
                    fallback=None if iterator is self else iterator,
                )
