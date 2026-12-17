import logging
from collections.abc import AsyncGenerator, Iterator
from typing import Optional

from .._dispatch import _close_warning
from ..base import BaseProvider, Response
from ..capabilities import Capabilities
from ..config import AdvancedConfig
from ..events import TextDelta, UsageUpdate, _FinishReason
from ..exceptions import APIKeyError, MediaTypeNotSupportedError, StructuredValidationError, map_provider_exception
from ..model_defaults import DEFAULT_ANTHROPIC_MODEL
from ..observability import usage_from_fields
from ..structured import (
    call_with_schema_fallback,
    call_with_schema_fallback_async,
    strict_json_schema,
)
from ._sdk import anthropic_sdk, check_structured_result, finish_reason

logger = logging.getLogger("ask_ai")


class _StreamContext:
    """Delegate the SDK context protocol, isolating only errors raised during exit."""

    def __init__(self, manager):
        self.manager = manager

    def __enter__(self):
        return self.manager.__enter__()

    def __exit__(self, *exc_info):
        try:
            return self.manager.__exit__(*exc_info)
        except Exception as error:
            _close_warning(self.manager, error)
            return False

    async def __aenter__(self):
        return await self.manager.__aenter__()

    async def __aexit__(self, *exc_info):
        try:
            return await self.manager.__aexit__(*exc_info)
        except Exception as error:
            _close_warning(self.manager, error)
            return False


class AnthropicProvider(BaseProvider):
    unsupported_options = frozenset({"frequency_penalty", "presence_penalty"})

    _api_key_env = "ANTHROPIC_API_KEY"
    _sdk_extra = "anthropic"
    declared_capabilities = Capabilities(
        streaming=True,
        async_streaming=True,
        structured_output=True,
        vision=False,
    )

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None, **kwargs):
        super().__init__(api_key, model, **kwargs)
        if not self.api_key:
            raise APIKeyError("Anthropic API Key is missing. Set ANTHROPIC_API_KEY env var or pass api_key=")

        self.client = anthropic_sdk().Anthropic(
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
            self._async_client = anthropic_sdk().AsyncAnthropic(
                api_key=self.api_key,
                timeout=self.config.extra.get("timeout", 30.0),
                max_retries=0,
            )
            self._disable_redirects(self._async_client)
        self._check_async_client_loop()
        return self._async_client

    def _get_default_model(self):
        return DEFAULT_ANTHROPIC_MODEL

    # ─── Helpers ───────────────────────────────────────────

    def _convert_messages(self, messages: list[dict[str, str]]):
        """Convert OpenAI-style messages to Anthropic format."""
        anthropic_messages = []
        system_instruction = None

        for m in messages:
            role = m["role"]
            content = m["content"]
            if role == "system":
                system_instruction = content
            elif role in ("user", "assistant"):
                anthropic_messages.append({"role": role, "content": content})

        return anthropic_messages, system_instruction

    def _build_kwargs(self, messages: list[dict[str, str]], config: AdvancedConfig) -> dict:
        """Build kwargs for Anthropic messages.create."""
        anthropic_messages, system_instruction = self._convert_messages(messages)

        kwargs = {
            "model": self.model,
            "messages": anthropic_messages,
            "max_tokens": config.max_tokens or 4096,
            "temperature": config.temperature,
            "top_p": config.top_p,
            "timeout": config.extra.get("timeout"),
        }
        if system_instruction:
            kwargs["system"] = system_instruction
        if config.stop:
            kwargs["stop_sequences"] = config.stop

        response_model = config.extra.get("response_model")
        schema = strict_json_schema(response_model) if response_model is not None else None
        if schema is not None:
            kwargs["output_config"] = {
                "format": {
                    "type": "json_schema",
                    "schema": schema,
                }
            }

        return {k: v for k, v in kwargs.items() if v is not None}

    # ─── Sync ──────────────────────────────────────────────

    def _send_request(self, messages: list[dict[str, str]], config: AdvancedConfig, output_type: Optional[str] = None) -> Response:
        if output_type in ("image", "audio"):
            raise MediaTypeNotSupportedError(f"Anthropic provider does not support {output_type} generation.")

        try:
            kwargs = self._build_kwargs(messages, config)
            fallback_kwargs = dict(kwargs)
            if "output_config" in kwargs:
                fallback_kwargs.pop("output_config")
                response = call_with_schema_fallback(
                    self.client.messages.create,
                    kwargs,
                    fallback_kwargs,
                    budget=config._budget,
                )
            else:
                response = self.client.messages.create(**kwargs)

            usage = usage_from_fields(getattr(response, "usage", None), "input_tokens", "output_tokens")
            check_structured_result(response, config, usage)
            text_content = "".join(getattr(part, "text", "") for part in response.content or [])

            return Response(
                text=text_content,
                finish_reason=finish_reason(response),
                usage=usage,
            )
        except StructuredValidationError:
            raise
        except Exception as e:
            raise map_provider_exception(e, "Anthropic", "API") from e

    def _send_request_stream(self, messages: list[dict[str, str]], config: AdvancedConfig) -> Iterator[str]:
        """Sync streaming with Anthropic."""
        try:
            kwargs = self._build_kwargs(messages, config)
            with _StreamContext(self.client.messages.stream(**kwargs)) as stream:
                yield from stream.text_stream
        except Exception as e:
            raise map_provider_exception(e, "Anthropic", "streaming") from e

    def _send_request_stream_events(self, messages, config):
        try:
            kwargs = self._build_kwargs(messages, config)
            with _StreamContext(self.client.messages.stream(**kwargs)) as stream:
                for index, text in enumerate(stream.text_stream):
                    yield TextDelta(text=text, index=index)
                message = stream.get_final_message()
                usage = usage_from_fields(
                    getattr(message, "usage", None),
                    "input_tokens",
                    "output_tokens",
                )
                if usage is not None:
                    yield UsageUpdate(**usage.__dict__)
            reason = finish_reason(message)
            if reason is not None:
                yield _FinishReason(reason)
        except Exception as e:
            raise map_provider_exception(e, "Anthropic", "streaming") from e

    # ─── Async ─────────────────────────────────────────────

    async def _send_request_async(self, messages: list[dict[str, str]], config: AdvancedConfig, output_type: Optional[str] = None) -> Response:
        self._check_async_client_loop()
        if output_type in ("image", "audio"):
            raise MediaTypeNotSupportedError(f"Anthropic provider does not support {output_type} generation.")

        try:
            kwargs = self._build_kwargs(messages, config)
            fallback_kwargs = dict(kwargs)
            if "output_config" in kwargs:
                fallback_kwargs.pop("output_config")
                response = await call_with_schema_fallback_async(
                    self.async_client.messages.create,
                    kwargs,
                    fallback_kwargs,
                    budget=config._budget,
                )
            else:
                response = await self.async_client.messages.create(**kwargs)

            usage = usage_from_fields(getattr(response, "usage", None), "input_tokens", "output_tokens")
            check_structured_result(response, config, usage)
            text_content = "".join(getattr(part, "text", "") for part in response.content or [])

            return Response(
                text=text_content,
                finish_reason=finish_reason(response),
                usage=usage,
            )
        except StructuredValidationError:
            raise
        except Exception as e:
            raise map_provider_exception(e, "Anthropic", "API") from e

    async def _send_request_stream_async(self, messages: list[dict[str, str]], config: AdvancedConfig) -> AsyncGenerator[str, None]:
        self._check_async_client_loop()
        """Async streaming with Anthropic."""
        try:
            kwargs = self._build_kwargs(messages, config)
            async with _StreamContext(self.async_client.messages.stream(**kwargs)) as stream:
                async for text in stream.text_stream:
                    yield text
        except Exception as e:
            raise map_provider_exception(e, "Anthropic", "streaming") from e

    async def _send_request_stream_events_async(self, messages, config):
        self._check_async_client_loop()
        try:
            kwargs = self._build_kwargs(messages, config)
            async with _StreamContext(self.async_client.messages.stream(**kwargs)) as stream:
                index = 0
                async for text in stream.text_stream:
                    yield TextDelta(text=text, index=index)
                    index += 1
                message = await stream.get_final_message()
                usage = usage_from_fields(
                    getattr(message, "usage", None), "input_tokens", "output_tokens"
                )
                if usage is not None:
                    yield UsageUpdate(**usage.__dict__)
            reason = finish_reason(message)
            if reason is not None:
                yield _FinishReason(reason)
        except Exception as e:
            raise map_provider_exception(e, "Anthropic", "streaming") from e
