import os
from typing import Any

try:
    import openai
except ImportError:
    openai = None

from ..base import Response
from ..capabilities import Capabilities
from ..config import CONFIG_OPTION_NAMES, AdvancedConfig, validate_option_names
from ..exceptions import APIKeyError, ProviderError, map_provider_exception
from ..model_defaults import DEFAULT_OPENROUTER_MODEL
from .openai_provider import OpenAIProvider


class OpenRouterProvider(OpenAIProvider):
    provider_name = "OpenRouter"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            streaming=True,
            async_streaming=True,
            structured_output=True,
            image_generation=True,
        )
    """OpenRouter provider â€” routes to multiple models via OpenAI-compatible API."""

    def __init__(self, api_key: str = None, model: str = None, strict_options: bool = False, **kwargs):
        self.strict_options = strict_options
        validate_option_names(kwargs, CONFIG_OPTION_NAMES | self.option_names, strict_options)
        if openai is None:
            raise ProviderError("OpenAI client library not installed. Run: pip install openai")

        self.api_key = api_key or os.environ.get("OPENROUTER_API_KEY")
        if not self.api_key:
            raise APIKeyError("OpenRouter API Key is missing. Set OPENROUTER_API_KEY env var or pass api_key=")

        # Sync client with OpenRouter base URL
        self.client = openai.OpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=self.api_key,
            timeout=kwargs.get("timeout", 30.0),
            max_retries=0,
        )
        self._async_client = None

        self.model = model or DEFAULT_OPENROUTER_MODEL
        self.persona = None
        self.config = AdvancedConfig(**kwargs)

    @property
    def async_client(self):
        """Lazy-load async client for OpenRouter."""
        if self._async_client is None:
            self._async_client = openai.AsyncOpenAI(
                base_url="https://openrouter.ai/api/v1",
                api_key=self.api_key,
                timeout=self.config.extra.get("timeout", 30.0),
                max_retries=0,
            )
        self._check_async_client_loop()
        return self._async_client

    def _get_api_key_env_var(self):
        return "OPENROUTER_API_KEY"

    def _get_default_model(self):
        return DEFAULT_OPENROUTER_MODEL

    def _get_media_tools(self) -> list[dict[str, Any]]:
        # OpenRouter does not support media endpoints
        return []

    def _generate_image(self, messages, config):
        prompt = messages[-1]["content"]
        try:
            import httpx
        except ImportError:
            raise ProviderError("httpx client library is required for OpenRouter Image Generation. Run: pip install httpx")

        from ..media import ImageObject
        from .openai_provider import _download_bytes

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        payload = {
            "model": self.model,
            "prompt": prompt
        }
        try:
            response = httpx.post(
                "https://openrouter.ai/api/v1/images",
                json=payload,
                headers=headers,
                timeout=config.extra.get("timeout", 60.0),
            )
            response.raise_for_status()
            data = response.json()
            image_url = data["data"][0]["url"]
            img_data = _download_bytes(image_url, config.extra.get("timeout", 30.0))
            return Response(
                text=f"Generated image via OpenRouter ({self.model}) for: {prompt}",
                media=ImageObject(img_data)
            )
        except Exception as e:
            raise map_provider_exception(e, "OpenRouter", "image generation") from e

    async def _generate_image_async(self, messages, config):
        prompt = messages[-1]["content"]
        try:
            import httpx
        except ImportError:
            raise ProviderError("httpx client library is required for OpenRouter Image Generation. Run: pip install httpx")

        from ..media import ImageObject
        from .openai_provider import _download_bytes_async

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        payload = {
            "model": self.model,
            "prompt": prompt
        }
        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    "https://openrouter.ai/api/v1/images",
                    json=payload,
                    headers=headers,
                    timeout=config.extra.get("timeout", 60.0),
                )
                response.raise_for_status()
                data = response.json()
            image_url = data["data"][0]["url"]
            img_data = await _download_bytes_async(image_url, config.extra.get("timeout", 30.0))
            return Response(
                text=f"Generated image via OpenRouter ({self.model}) for: {prompt}",
                media=ImageObject(img_data)
            )
        except Exception as e:
            raise map_provider_exception(e, "OpenRouter", "image generation") from e

    def _generate_audio(self, messages, config):
        raise ProviderError("OpenRouter does not support Audio Generation via this library.")

    async def _generate_audio_async(self, messages, config):
        raise ProviderError("OpenRouter does not support Audio Generation via this library.")
