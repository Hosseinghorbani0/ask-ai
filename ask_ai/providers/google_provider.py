import inspect
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import AsyncExitStack, ExitStack, aclosing, closing
from contextvars import ContextVar
from typing import TYPE_CHECKING, Optional, Union

from .._dispatch import safe_aclose, safe_close
from ..base import BaseProvider, Response
from ..capabilities import Capabilities
from ..config import AdvancedConfig
from ..events import TextDelta, UsageUpdate, _FinishReason
from ..exceptions import APIKeyError, MediaTypeNotSupportedError, StructuredValidationError, map_provider_exception
from ..model_defaults import DEFAULT_GOOGLE_MODEL
from ..observability import usage_from_fields
from ..structured import (
    call_with_schema_fallback,
    call_with_schema_fallback_async,
    strict_json_schema,
)
from ._sdk import check_structured_result, finish_reason, google_sdk

if TYPE_CHECKING:
    import httpx
    import httpx2

    _ClientType = Union[type[httpx.AsyncClient], type[httpx2.AsyncClient]]


logger = logging.getLogger("ask_ai")


# Closing the outer GenAI iterator alone can leave its nested SSE response open.
# Capture only the response opened during this stream's first read.
_pending_stream: ContextVar[Optional[AsyncExitStack]] = ContextVar("google_stream", default=None)
_sync_pending_stream: ContextVar[Optional[ExitStack]] = ContextVar("google_sync_stream", default=None)


def _register_sync_response(response) -> None:
    stack = _sync_pending_stream.get()
    if stack is not None:
        stack.callback(safe_close, response)


async def _register_response(response) -> None:
    stack = _pending_stream.get()
    if stack is not None:
        stack.push_async_callback(safe_aclose, response)


class GoogleProvider(BaseProvider):
    _api_key_env = "GOOGLE_API_KEY"
    _sdk_extra = "google"
    declared_capabilities = Capabilities(
        streaming=True,
        async_streaming=True,
        structured_output=True,
        vision=False,
    )

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None, **kwargs):
        super().__init__(api_key, model, **kwargs)
        if not self.api_key:
            raise APIKeyError("Google API Key is missing. Set GOOGLE_API_KEY env var or pass api_key=")

        self.client = self._create_client(self._timeout_ms(self.config))
        self.model_name = self.model

    def _get_default_model(self):
        return DEFAULT_GOOGLE_MODEL

    @staticmethod
    def _timeout_ms(config: AdvancedConfig) -> int:
        timeout = config.extra.get("timeout")
        if timeout is None:
            timeout = 30
        return max(1, round(float(timeout) * 1000))

    def _create_client(self, timeout_ms: int):
        genai = google_sdk()
        # Pin the public HTTPX client so installing aiohttp cannot bypass our
        # response-close hook or change the SDK's retry and redirect behavior.
        async_client: _ClientType
        if getattr(genai, "__version__", "").startswith("3."):
            import httpx2
            async_client = httpx2.AsyncClient
        else:
            import httpx
            async_client = httpx.AsyncClient
        self._stream_client = async_client(
            event_hooks={"response": [_register_response]}, follow_redirects=False,
            timeout=timeout_ms / 1000,
        )
        return genai.Client(
            api_key=self.api_key,
            http_options=genai.types.HttpOptions(
                timeout=timeout_ms,
                client_args={"event_hooks": {"response": [_register_sync_response]}},
                httpx_async_client=self._stream_client,
                retry_options=genai.types.HttpRetryOptions(attempts=1),
            ),
        )

    def close(self) -> None:
        """Close the synchronous Google SDK client."""
        if hasattr(self, "client"):
            self.client.close()

    async def aclose(self) -> None:
        """Close the asynchronous Google SDK client."""
        async with AsyncExitStack() as stack:
            stack.callback(self.close)
            if hasattr(self, "_stream_client"):
                stack.push_async_callback(self._stream_client.aclose)
            if hasattr(self, "client"):
                await self.client.aio.aclose()

    # ─── Message and request helpers ───────────────────────

    def _convert_messages(self, messages: list[dict[str, str]]):
        """Convert OpenAI-style messages to Gemini content dictionaries."""
        gemini_messages = []
        system_instruction = None

        for message in messages:
            role = message["role"]
            content = message["content"]
            if role == "system":
                system_instruction = content
            elif role == "user":
                gemini_messages.append({"role": "user", "parts": [{"text": content}]})
            elif role == "assistant":
                gemini_messages.append({"role": "model", "parts": [{"text": content}]})

        return gemini_messages, system_instruction

    def _build_generation_config(self, config: AdvancedConfig, system_instruction=None):
        values = {
            "candidate_count": 1,
            "max_output_tokens": config.max_tokens,
            "temperature": config.temperature,
            "top_p": config.top_p,
            "frequency_penalty": config.frequency_penalty,
            "presence_penalty": config.presence_penalty,
            "stop_sequences": config.stop,
            "system_instruction": system_instruction,
            "http_options": {
                "timeout": self._timeout_ms(config),
                "retry_options": {"attempts": 1},
            },
        }
        # Newer SDKs can silently request a continuation for truncated text.
        fields = getattr(getattr(getattr(google_sdk(), "types", None), "GenerateContentConfig", None), "model_fields", {})
        if "automatic_continuation" in fields:
            values["automatic_continuation"] = False
        response_model = config.extra.get("response_model")
        schema = strict_json_schema(response_model) if response_model is not None else None
        if schema is not None:
            values["response_mime_type"] = "application/json"
            values["response_json_schema"] = schema
        return {
            key: value
            for key, value in values.items()
            if value is not None or key == "http_options"
        }

    def _request_args(self, messages, config):
        contents, system_instruction = self._convert_messages(messages)
        return contents, {
            "model": getattr(self, "model_name", self.model),
            "contents": contents,
            "config": self._build_generation_config(config, system_instruction),
        }

    @staticmethod
    def _usage(response):
        return usage_from_fields(
            getattr(response, "usage_metadata", None),
            "prompt_token_count",
            "candidates_token_count",
            "total_token_count",
        )

    # ─── Sync ──────────────────────────────────────────────

    def _send_request(self, messages: list[dict[str, str]], config: AdvancedConfig, output_type: Optional[str] = None) -> Response:
        if output_type in ("image", "audio"):
            raise MediaTypeNotSupportedError("Google provider currently supports text generation primarily.")

        try:
            contents, request = self._request_args(messages, config)
            if not contents:
                return Response(text="")

            response_model = config.extra.get("response_model")
            schema = strict_json_schema(response_model) if response_model is not None else None
            if schema is not None:
                fallback_request = dict(request)
                fallback_config = dict(request["config"])
                fallback_config.pop("response_mime_type", None)
                fallback_config.pop("response_json_schema", None)
                fallback_request["config"] = fallback_config
                response = call_with_schema_fallback(
                    self.client.models.generate_content,
                    request,
                    fallback_request,
                    budget=config._budget,
                )
            else:
                response = self.client.models.generate_content(**request)
            usage = self._usage(response)
            check_structured_result(response, config, usage)
            return Response(text=response.text or "", usage=usage, finish_reason=finish_reason(response))
        except StructuredValidationError:
            raise
        except Exception as e:
            raise map_provider_exception(e, "Google", "API") from e

    def _sync_chunks(self, request):
        with ExitStack() as stack:
            token = _sync_pending_stream.set(stack)
            try:
                chunks = self.client.models.generate_content_stream(**request)
                owns_close = callable(getattr(chunks, "close", None))
                if owns_close:
                    stack.callback(safe_close, chunks)
                iterator = iter(chunks)
                if not owns_close:
                    stack.callback(safe_close, iterator)
                first = next(iterator, None)
            finally:
                _sync_pending_stream.reset(token)
            if first is None:
                return
            yield first
            # Continue the acquired cursor without calling iter() or delegating close.
            while True:
                try:
                    chunk = next(iterator)
                except StopIteration:
                    return
                yield chunk

    def _send_request_stream(self, messages: list[dict[str, str]], config: AdvancedConfig) -> Iterator[str]:
        try:
            contents, request = self._request_args(messages, config)
            if not contents:
                return

            with closing(self._sync_chunks(request)) as chunks:
                for chunk in chunks:
                    if chunk.text:
                        yield chunk.text
        except Exception as e:
            raise map_provider_exception(e, "Google", "streaming") from e

    def _send_request_stream_events(self, messages, config):
        try:
            contents, request = self._request_args(messages, config)
            if not contents:
                return

            index = 0
            reason = None
            with closing(self._sync_chunks(request)) as chunks:
                for chunk in chunks:
                    reason = finish_reason(chunk) or reason
                    if chunk.text:
                        yield TextDelta(text=chunk.text, index=index)
                        index += 1
                    usage = self._usage(chunk)
                    if usage is not None:
                        yield UsageUpdate(**usage.__dict__)
            if reason is not None:
                yield _FinishReason(reason)
        except Exception as e:
            raise map_provider_exception(e, "Google", "streaming") from e

    # ─── Async ─────────────────────────────────────────────

    async def _send_request_async(
        self,
        messages: list[dict[str, str]],
        config: AdvancedConfig,
        output_type: Optional[str] = None,
    ) -> Response:
        self._check_async_client_loop()
        if output_type in ("image", "audio"):
            raise MediaTypeNotSupportedError("Google provider currently supports text generation primarily.")

        try:
            contents, request = self._request_args(messages, config)
            if not contents:
                return Response(text="")

            response_model = config.extra.get("response_model")
            schema = strict_json_schema(response_model) if response_model is not None else None
            if schema is not None:
                fallback_request = dict(request)
                fallback_config = dict(request["config"])
                fallback_config.pop("response_mime_type", None)
                fallback_config.pop("response_json_schema", None)
                fallback_request["config"] = fallback_config
                response = await call_with_schema_fallback_async(
                    self.client.aio.models.generate_content,
                    request,
                    fallback_request,
                    budget=config._budget,
                )
            else:
                response = await self.client.aio.models.generate_content(**request)
            usage = self._usage(response)
            check_structured_result(response, config, usage)
            return Response(text=response.text or "", usage=usage, finish_reason=finish_reason(response))
        except StructuredValidationError:
            raise
        except Exception as e:
            raise map_provider_exception(e, "Google", "API") from e

    async def _async_chunks(self, request):
        async with AsyncExitStack() as stack:
            token = _pending_stream.set(stack)
            try:
                chunks = self.client.aio.models.generate_content_stream(**request)
                if inspect.isawaitable(chunks):
                    chunks = await chunks
                owns_close = callable(getattr(chunks, "aclose", None))
                iterator = None
                try:
                    iterator = aiter(chunks)
                finally:
                    # The SDK response belongs to this request even if aiter fails.
                    if owns_close or iterator is None:
                        stack.push_async_callback(safe_aclose, chunks)
                    else:
                        stack.push_async_callback(safe_aclose, iterator, fallback=chunks)
                first = await anext(iterator, None)
            finally:
                _pending_stream.reset(token)
            if first is None:
                return
            yield first
            while True:
                try:
                    chunk = await anext(iterator)
                except StopAsyncIteration:
                    return
                yield chunk

    async def _send_request_stream_async(self, messages, config) -> AsyncGenerator[str, None]:
        self._check_async_client_loop()
        try:
            contents, request = self._request_args(messages, config)
            if not contents:
                return

            async with aclosing(self._async_chunks(request)) as chunks:
                async for chunk in chunks:
                    if chunk.text:
                        yield chunk.text
        except Exception as e:
            raise map_provider_exception(e, "Google", "streaming") from e

    async def _send_request_stream_events_async(self, messages, config) -> AsyncIterator:
        self._check_async_client_loop()
        try:
            contents, request = self._request_args(messages, config)
            if not contents:
                return

            index = 0
            reason = None
            async with aclosing(self._async_chunks(request)) as chunks:
                async for chunk in chunks:
                    reason = finish_reason(chunk) or reason
                    if chunk.text:
                        yield TextDelta(text=chunk.text, index=index)
                        index += 1
                    usage = self._usage(chunk)
                    if usage is not None:
                        yield UsageUpdate(**usage.__dict__)
            if reason is not None:
                yield _FinishReason(reason)
        except Exception as e:
            raise map_provider_exception(e, "Google", "streaming") from e
