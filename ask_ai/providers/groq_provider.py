import logging
from collections.abc import AsyncGenerator, Iterator
from typing import Optional

from ..base import BaseProvider, Response, close_async_resource
from ..capabilities import Capabilities
from ..config import AdvancedConfig
from ..events import TextDelta, UsageUpdate, _FinishReason
from ..exceptions import APIKeyError, MediaTypeNotSupportedError, StructuredValidationError, map_provider_exception
from ..model_defaults import DEFAULT_GROQ_MODEL
from ..observability import usage_from_fields
from ..structured import (
    call_with_schema_fallback,
    call_with_schema_fallback_async,
    strict_json_schema,
    structured_output_name,
)
from ._sdk import check_structured_result, finish_reason, groq_sdk

logger = logging.getLogger("ask_ai")


class GroqProvider(BaseProvider):
    _api_key_env = "GROQ_API_KEY"
    _sdk_extra = "groq"
    declared_capabilities = Capabilities(streaming=True, async_streaming=True, structured_output=True)

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None, **kwargs):
        super().__init__(api_key, model, **kwargs)
        if not self.api_key:
            raise APIKeyError("Groq API Key is missing. Set GROQ_API_KEY env var or pass api_key=")

        self.client = groq_sdk().Groq(
            api_key=self.api_key,
            timeout=self.config.extra.get("timeout", 30.0),
            max_retries=0,
        )
        self._disable_redirects(self.client)
        self._async_client = None

    @property
    def async_client(self):
        """Lazy-load the async client only when needed."""
        if self._async_client is None:
            self._async_client = groq_sdk().AsyncGroq(
                api_key=self.api_key,
                timeout=self.config.extra.get("timeout", 30.0),
                max_retries=0,
            )
            self._disable_redirects(self._async_client)
        self._check_async_client_loop()
        return self._async_client

    def _get_default_model(self):
        return DEFAULT_GROQ_MODEL

    # ─── Helpers ───────────────────────────────────────────

    def _build_chat_kwargs(self, messages: list[dict[str, str]], config: AdvancedConfig) -> dict:
        """Build kwargs for chat.completions.create."""
        kwargs = {
            "model": self.model,
            "messages": messages,
            "temperature": config.temperature,
            "max_completion_tokens": config.max_tokens,
            "top_p": config.top_p,
            "frequency_penalty": config.frequency_penalty,
            "presence_penalty": config.presence_penalty,
            "timeout": config.extra.get("timeout"),
        }
        if config.stop:
            kwargs["stop"] = config.stop

        response_model = config.extra.get("response_model")
        schema = strict_json_schema(response_model) if response_model is not None else None
        if schema is not None:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": structured_output_name(response_model),
                    "strict": True,
                    "schema": schema,
                },
            }

        return {k: v for k, v in kwargs.items() if v is not None}

    # ─── Sync ──────────────────────────────────────────────

    def _send_request(self, messages: list[dict[str, str]], config: AdvancedConfig, output_type: Optional[str] = None) -> Response:
        if output_type in ("image", "audio"):
            raise MediaTypeNotSupportedError(f"Groq provider does not support {output_type} generation.")

        try:
            kwargs = self._build_chat_kwargs(messages, config)
            fallback_kwargs = dict(kwargs)
            if "response_format" in kwargs:
                fallback_kwargs.pop("response_format")
                response = call_with_schema_fallback(
                    self.client.chat.completions.create,
                    kwargs,
                    fallback_kwargs,
                    budget=config._budget,
                )
            else:
                response = self.client.chat.completions.create(**kwargs)
            check_structured_result(response, config)
            return Response(
                text=response.choices[0].message.content or "",
                finish_reason=finish_reason(response),
                usage=usage_from_fields(
                    getattr(response, "usage", None),
                    "prompt_tokens",
                    "completion_tokens",
                    "total_tokens",
                ),
            )
        except StructuredValidationError:
            raise
        except Exception as e:
            raise map_provider_exception(e, "Groq", "API") from e

    def _send_request_stream(self, messages: list[dict[str, str]], config: AdvancedConfig) -> Iterator[str]:
        """Sync streaming with Groq."""
        try:
            kwargs = self._build_chat_kwargs(messages, config)
            kwargs["stream"] = True
            stream = self.client.chat.completions.create(**kwargs)
            try:
                for chunk in stream:
                    if chunk.choices and chunk.choices[0].delta.content:
                        yield chunk.choices[0].delta.content
            finally:
                close = getattr(stream, "close", None)
                if callable(close):
                    close()
        except Exception as e:
            raise map_provider_exception(e, "Groq", "streaming") from e

    def _send_request_stream_events(self, messages, config):
        try:
            kwargs = self._build_chat_kwargs(messages, config)
            kwargs["stream"] = True
            stream = self.client.chat.completions.create(**kwargs)
            index = 0
            reason = None
            try:
                for chunk in stream:
                    reason = finish_reason(chunk) or reason
                    if chunk.choices and chunk.choices[0].delta.content:
                        yield TextDelta(text=chunk.choices[0].delta.content, index=index)
                        index += 1
                    usage = usage_from_fields(
                        getattr(chunk, "usage", None) or getattr(getattr(chunk, "x_groq", None), "usage", None),
                        "prompt_tokens",
                        "completion_tokens",
                        "total_tokens",
                    )
                    if usage is not None:
                        yield UsageUpdate(**usage.__dict__)
            finally:
                close = getattr(stream, "close", None)
                if callable(close):
                    close()
            if reason is not None:
                yield _FinishReason(reason)
        except Exception as e:
            raise map_provider_exception(e, "Groq", "streaming") from e

    # ─── Async ─────────────────────────────────────────────

    async def _send_request_async(self, messages: list[dict[str, str]], config: AdvancedConfig, output_type: Optional[str] = None) -> Response:
        self._check_async_client_loop()
        if output_type in ("image", "audio"):
            raise MediaTypeNotSupportedError(f"Groq provider does not support {output_type} generation.")

        try:
            kwargs = self._build_chat_kwargs(messages, config)
            fallback_kwargs = dict(kwargs)
            if "response_format" in kwargs:
                fallback_kwargs.pop("response_format")
                response = await call_with_schema_fallback_async(
                    self.async_client.chat.completions.create,
                    kwargs,
                    fallback_kwargs,
                    budget=config._budget,
                )
            else:
                response = await self.async_client.chat.completions.create(**kwargs)
            check_structured_result(response, config)
            return Response(
                text=response.choices[0].message.content or "",
                finish_reason=finish_reason(response),
                usage=usage_from_fields(
                    getattr(response, "usage", None),
                    "prompt_tokens",
                    "completion_tokens",
                    "total_tokens",
                ),
            )
        except StructuredValidationError:
            raise
        except Exception as e:
            raise map_provider_exception(e, "Groq", "API") from e

    async def _send_request_stream_async(self, messages: list[dict[str, str]], config: AdvancedConfig) -> AsyncGenerator[str, None]:
        self._check_async_client_loop()
        """Async streaming with Groq."""
        try:
            kwargs = self._build_chat_kwargs(messages, config)
            kwargs["stream"] = True
            stream = await self.async_client.chat.completions.create(**kwargs)
            try:
                async for chunk in stream:
                    if chunk.choices and chunk.choices[0].delta.content:
                        yield chunk.choices[0].delta.content
            finally:
                await close_async_resource(stream)
        except Exception as e:
            raise map_provider_exception(e, "Groq", "streaming") from e

    async def _send_request_stream_events_async(self, messages, config):
        self._check_async_client_loop()
        try:
            kwargs = self._build_chat_kwargs(messages, config)
            kwargs["stream"] = True
            stream = await self.async_client.chat.completions.create(**kwargs)
            index = 0
            reason = None
            try:
                async for chunk in stream:
                    reason = finish_reason(chunk) or reason
                    if chunk.choices and chunk.choices[0].delta.content:
                        yield TextDelta(text=chunk.choices[0].delta.content, index=index)
                        index += 1
                    usage = usage_from_fields(
                        getattr(chunk, "usage", None) or getattr(getattr(chunk, "x_groq", None), "usage", None),
                        "prompt_tokens",
                        "completion_tokens",
                        "total_tokens",
                    )
                    if usage is not None:
                        yield UsageUpdate(**usage.__dict__)
            finally:
                await close_async_resource(stream)
            if reason is not None:
                yield _FinishReason(reason)
        except Exception as e:
            raise map_provider_exception(e, "Groq", "streaming") from e
