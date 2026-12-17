from collections.abc import AsyncGenerator, Iterator
from threading import Event
from typing import Optional

from .._dispatch import before_redispatch, safe_aclose, safe_close
from ..base import BaseProvider, Response
from ..capabilities import Capabilities
from ..config import AdvancedConfig
from ..events import TextDelta, UsageUpdate, _FinishReason
from ..exceptions import (
    APIKeyError,
    MediaSecurityError,
    ProviderError,
    StructuredValidationError,
    map_provider_exception,
)
from ..media import AudioObject, ImageObject
from ..model_defaults import DEFAULT_OPENAI_MODEL
from ..observability import usage_from_fields
from ..structured import (
    call_with_schema_fallback,
    call_with_schema_fallback_async,
    strict_json_schema,
    structured_output_name,
)
from ._sdk import check_structured_result, finish_reason, openai_sdk


def _stream_text(chunk) -> Optional[str]:
    if not chunk.choices:
        return None
    choice = chunk.choices[0]
    delta = getattr(choice, "delta", None)
    if delta is not None:
        return delta.content
    # Azure can send filtering annotations separately, even after the final text.
    if getattr(choice, "content_filter_results", None) is not None or finish_reason(chunk) == "content_filter":
        return None
    raise ValueError("Missing delta on a chat stream choice.")


class OpenAIProvider(BaseProvider):
    provider_name = "OpenAI"
    option_names = frozenset({"media_model"})

    _api_key_env = "OPENAI_API_KEY"
    _sdk_extra = "openai"
    _use_openai_token_limit = True
    _token_limit_parameter = "max_tokens"
    _request_stream_usage = True
    declared_capabilities = Capabilities(
        streaming=True,
        async_streaming=True,
        structured_output=True,
        tool_calls=False,
        image_generation=True,
        audio_generation=True,
        vision=False,
    )

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None, **kwargs):
        super().__init__(api_key, model, **kwargs)
        if not self.api_key:
            raise APIKeyError("OpenAI API Key is missing. Set OPENAI_API_KEY env var or pass api_key=")

        self.client = openai_sdk().OpenAI(
            api_key=self.api_key,
            timeout=self.config.extra.get("timeout", 30.0),
            max_retries=0,
        )
        self._disable_redirects(self.client)
        self._async_client = None  # Lazy-loaded

    @property
    def async_client(self):
        """Lazy-load the async client only when needed."""
        if self._async_client is None:
            self._async_client = openai_sdk().AsyncOpenAI(
                api_key=self.api_key,
                timeout=self.config.extra.get("timeout", 30.0),
                max_retries=0,
            )
            self._disable_redirects(self._async_client)
        self._check_async_client_loop()
        return self._async_client

    def _get_default_model(self):
        return DEFAULT_OPENAI_MODEL

    # ─── Sync ──────────────────────────────────────────────

    def _send_request(self, messages: list[dict[str, str]], config: AdvancedConfig, output_type: Optional[str] = None) -> Response:
        # Explicit media
        if output_type == "image":
            return self._generate_image(messages, config)
        if output_type == "audio":
            return self._generate_audio(messages, config)

        try:
            native_kwargs = self._build_chat_kwargs(messages, config)
            fallback_kwargs = dict(native_kwargs)
            if "response_format" in native_kwargs:
                fallback_kwargs.pop("response_format")
                response = call_with_schema_fallback(
                    self.client.chat.completions.create,
                    native_kwargs,
                    fallback_kwargs,
                    budget=config._budget,
                )
            else:
                response = self.client.chat.completions.create(**native_kwargs)
            usage = usage_from_fields(
                getattr(response, "usage", None), "prompt_tokens", "completion_tokens", "total_tokens"
            )
            check_structured_result(response, config, usage)
            result = self._process_chat_response(response, messages, config)
            result.usage = usage
            return result
        except StructuredValidationError:
            raise
        except Exception as e:
            raise map_provider_exception(e, self.provider_name, "API") from e

    def _send_request_stream(self, messages: list[dict[str, str]], config: AdvancedConfig) -> Iterator[str]:
        """Sync streaming — yields text chunks."""
        try:
            kwargs = self._build_chat_kwargs(messages, config, include_tools=False)
            kwargs["stream"] = True
            stream = self.client.chat.completions.create(**kwargs)
            try:
                for chunk in stream:
                    if text := _stream_text(chunk):
                        yield text
            finally:
                safe_close(stream)

        except Exception as e:
            raise map_provider_exception(e, self.provider_name, "streaming") from e

    def _send_request_stream_events(self, messages, config):
        try:
            kwargs = self._build_chat_kwargs(messages, config, include_tools=False)
            kwargs["stream"] = True
            if self._request_stream_usage:
                kwargs["stream_options"] = {"include_usage": True}
            stream = self.client.chat.completions.create(**kwargs)
            index = 0
            reason = None
            try:
                for chunk in stream:
                    reason = finish_reason(chunk) or reason
                    if text := _stream_text(chunk):
                        yield TextDelta(text=text, index=index)
                        index += 1
                    usage = usage_from_fields(
                        getattr(chunk, "usage", None),
                        "prompt_tokens",
                        "completion_tokens",
                        "total_tokens",
                    )
                    if usage is not None:
                        yield UsageUpdate(**usage.__dict__)
            finally:
                safe_close(stream)
            if reason is not None:
                yield _FinishReason(reason)
        except Exception as e:
            raise map_provider_exception(e, self.provider_name, "streaming") from e

    # ─── Async ─────────────────────────────────────────────

    async def _send_request_async(self, messages: list[dict[str, str]], config: AdvancedConfig, output_type: Optional[str] = None) -> Response:
        self._check_async_client_loop()
        if output_type == "image":
            return await self._generate_image_async(messages, config)
        if output_type == "audio":
            return await self._generate_audio_async(messages, config)

        try:
            native_kwargs = self._build_chat_kwargs(messages, config)
            fallback_kwargs = dict(native_kwargs)
            if "response_format" in native_kwargs:
                fallback_kwargs.pop("response_format")
                response = await call_with_schema_fallback_async(
                    self.async_client.chat.completions.create,
                    native_kwargs,
                    fallback_kwargs,
                    budget=config._budget,
                )
            else:
                response = await self.async_client.chat.completions.create(**native_kwargs)
            usage = usage_from_fields(
                getattr(response, "usage", None), "prompt_tokens", "completion_tokens", "total_tokens"
            )
            check_structured_result(response, config, usage)
            result = self._process_chat_response(response, messages, config)
            result.usage = usage
            return result
        except StructuredValidationError:
            raise
        except Exception as e:
            raise map_provider_exception(e, self.provider_name, "API") from e

    async def _send_request_stream_async(self, messages: list[dict[str, str]], config: AdvancedConfig) -> AsyncGenerator[str, None]:
        """Async streaming — yields text chunks."""
        self._check_async_client_loop()
        try:
            kwargs = self._build_chat_kwargs(messages, config, include_tools=False)
            kwargs["stream"] = True
            stream = await self.async_client.chat.completions.create(**kwargs)
            try:
                async for chunk in stream:
                    if text := _stream_text(chunk):
                        yield text
            finally:
                await safe_aclose(stream)

        except Exception as e:
            raise map_provider_exception(e, self.provider_name, "streaming") from e

    async def _send_request_stream_events_async(self, messages, config):
        self._check_async_client_loop()
        try:
            kwargs = self._build_chat_kwargs(messages, config, include_tools=False)
            kwargs["stream"] = True
            if self._request_stream_usage:
                kwargs["stream_options"] = {"include_usage": True}
            stream = await self.async_client.chat.completions.create(**kwargs)
            index = 0
            reason = None
            try:
                async for chunk in stream:
                    reason = finish_reason(chunk) or reason
                    if text := _stream_text(chunk):
                        yield TextDelta(text=text, index=index)
                        index += 1
                    usage = usage_from_fields(
                        getattr(chunk, "usage", None),
                        "prompt_tokens",
                        "completion_tokens",
                        "total_tokens",
                    )
                    if usage is not None:
                        yield UsageUpdate(**usage.__dict__)
            finally:
                await safe_aclose(stream)
            if reason is not None:
                yield _FinishReason(reason)
        except Exception as e:
            raise map_provider_exception(e, self.provider_name, "streaming") from e

    # ─── Helpers ───────────────────────────────────────────

    def _build_chat_kwargs(self, messages: list[dict[str, str]], config: AdvancedConfig, include_tools: bool = False) -> dict:
        """Build kwargs for chat.completions.create, filtering None values."""
        limit_parameter = self._token_limit_parameter
        if self._use_openai_token_limit and self.model.rsplit("/", 1)[-1].startswith(("gpt-5", "o1", "o3", "o4")):
            limit_parameter = "max_completion_tokens"
        kwargs = {
            "model": self.model,
            "messages": messages,
            "temperature": config.temperature,
            limit_parameter: config.max_tokens,
            "top_p": config.top_p,
            "frequency_penalty": config.frequency_penalty,
            "presence_penalty": config.presence_penalty,
            "timeout": config.extra.get("timeout"),
        }
        if config.stop:
            kwargs["stop"] = config.stop

        if include_tools:
            raise ValueError("Tool execution is not supported for text requests.")
        response_model = config.extra.get("response_model")
        schema = strict_json_schema(response_model) if response_model is not None else None
        if schema is not None and self.capabilities().structured_output:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": structured_output_name(response_model),
                    "strict": True,
                    "schema": schema,
                },
            }

        # Filter None values
        return {k: v for k, v in kwargs.items() if v is not None}

    def _process_chat_response(self, response, messages, config) -> Response:
        # Never run unsolicited tool calls, even if a gateway returns them.
        return Response(text=response.choices[0].message.content or "", finish_reason=finish_reason(response))

    def _validate_media_config(self, config: AdvancedConfig) -> None:
        model = config.extra.get("media_model")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("Explicit media generation requires media_model (or an Azure deployment).")

    # ─── Image Generation ──────────────────────────────────

    def _generate_image(self, messages: list[dict[str, str]], config: AdvancedConfig) -> Response:
        prompt = messages[-1]["content"]
        try:
            response = self.client.images.generate(
                model=config.extra["media_model"],
                prompt=prompt,
                size="1024x1024",
                timeout=config.extra.get("timeout"),
                n=1,
            )
            image = _image(response.data[0], config)
            return Response(
                text=f"Generated image for: {prompt}", media=image, media_model=config.extra["media_model"],
            )
        except (MediaSecurityError, ProviderError):
            # The provider already generated the image. Never buy it again on a download failure.
            raise
        except Exception as e:
            raise map_provider_exception(e, self.provider_name, "image generation") from e

    async def _generate_image_async(self, messages: list[dict[str, str]], config: AdvancedConfig) -> Response:
        prompt = messages[-1]["content"]
        try:
            response = await self.async_client.images.generate(
                model=config.extra["media_model"],
                prompt=prompt,
                size="1024x1024",
                timeout=config.extra.get("timeout"),
                n=1,
            )
            image = await _image_async(response.data[0], config)
            return Response(
                text=f"Generated image for: {prompt}", media=image, media_model=config.extra["media_model"],
            )
        except (MediaSecurityError, ProviderError):
            # The provider already generated the image. Never buy it again on a download failure.
            raise
        except Exception as e:
            raise map_provider_exception(e, self.provider_name, "image generation") from e

    # ─── Audio Generation ──────────────────────────────────

    def _generate_audio(self, messages: list[dict[str, str]], config: AdvancedConfig) -> Response:
        text = messages[-1]["content"]
        try:
            response = self.client.audio.speech.create(
                model=config.extra["media_model"],
                voice="alloy",
                input=text,
                timeout=config.extra.get("timeout"),
            )
            return Response(
                text=f"Generated audio for: {text}",
                media=AudioObject(response.content), media_model=config.extra["media_model"],
            )
        except Exception as e:
            raise map_provider_exception(e, self.provider_name, "audio generation") from e

    async def _generate_audio_async(self, messages: list[dict[str, str]], config: AdvancedConfig) -> Response:
        text = messages[-1]["content"]
        try:
            response = await self.async_client.audio.speech.create(
                model=config.extra["media_model"],
                voice="alloy",
                input=text,
                timeout=config.extra.get("timeout"),
            )
            return Response(
                text=f"Generated audio for: {text}",
                media=AudioObject(response.content), media_model=config.extra["media_model"],
            )
        except Exception as e:
            raise map_provider_exception(e, self.provider_name, "audio generation") from e


# ─── Download Helpers ──────────────────────────────────────

def _image_source(item):
    fields = item if isinstance(item, dict) else vars(item)
    encoded = fields.get("b64_json")
    if encoded:
        from ..media import HeaderInspector
        image = ImageObject.from_base64(encoded)
        if HeaderInspector.detect_type(image.bytes)[0] != "image":
            raise ProviderError("Invalid image data.")
        return image
    url = fields.get("url")
    if not isinstance(url, str) or not url:
        raise ProviderError("The image endpoint returned neither b64_json nor a URL.")
    return url


def _image(item, config: AdvancedConfig) -> ImageObject:
    source = _image_source(item)
    return source if isinstance(source, ImageObject) else ImageObject(_download_bytes(source, config))


async def _image_async(item, config: AdvancedConfig) -> ImageObject:
    source = _image_source(item)
    if isinstance(source, ImageObject):
        return source
    await before_redispatch()
    return ImageObject(await _download_bytes_async(source, config))


def _download_bytes(url: str, config: AdvancedConfig, cancelled: Optional[Event] = None) -> bytes:
    from ..media_security import MediaPolicy, _download_media

    budget = getattr(config, "_budget", None)
    policy = MediaPolicy(
        timeout=config.extra.get("timeout", 30.0),
        allowed_mime_types={"image/png", "image/jpeg", "image/webp", "image/gif"},
    )
    return _download_media(url, policy, deadline=budget.deadline if budget is not None else None, cancelled=cancelled)


async def _download_bytes_async(url: str, config: AdvancedConfig) -> bytes:
    import asyncio

    cancelled = Event()
    try:
        return await asyncio.to_thread(_download_bytes, url, config, cancelled)
    except asyncio.CancelledError:
        # A blocking read can finish, but the worker should not request another chunk.
        cancelled.set()
        raise
