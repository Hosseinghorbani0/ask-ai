
try:
    import openai
except ImportError:
    openai = None

from ..base import BaseProvider, Response
from ..capabilities import Capabilities
from ..exceptions import APIKeyError, MediaSecurityError, ProviderError, map_provider_exception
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

    def __init__(self, api_key: str = None, model: str = None, strict_options: bool = False, **kwargs):
        if openai is None:
            raise ProviderError("OpenAI client library not installed. Run: pip install openai")

        BaseProvider.__init__(self, api_key=api_key, model=model, strict_options=strict_options, **kwargs)
        if not self.api_key:
            raise APIKeyError("OpenRouter API Key is missing. Set OPENROUTER_API_KEY env var or pass api_key=")

        # Sync client with OpenRouter base URL
        self.client = openai.OpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=self.api_key,
            timeout=self.config.extra.get("timeout", 30.0),
            max_retries=0,
        )
        self._disable_redirects(self.client)
        self._async_client = None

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
            self._disable_redirects(self._async_client)
        self._check_async_client_loop()
        return self._async_client

    def _get_api_key_env_var(self):
        return "OPENROUTER_API_KEY"

    def _get_default_model(self):
        return DEFAULT_OPENROUTER_MODEL

    def _validate_media_config(self, config) -> None:
        if self.model != DEFAULT_OPENROUTER_MODEL:
            config.extra.setdefault("media_model", self.model)
        super()._validate_media_config(config)

    def _generate_image(self, messages, config):
        prompt = messages[-1]["content"]
        try:
            import httpx
        except ImportError:
            raise ProviderError("httpx client library is required for OpenRouter Image Generation. Run: pip install httpx")

        from .openai_provider import _image

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        model = config.extra.get("media_model", self.model)
        payload = {
            "model": model,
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
            image = _image(data["data"][0], config.extra.get("timeout", 30.0))
            return Response(
                text=f"Generated image via OpenRouter ({model}) for: {prompt}", media=image, media_model=model,
            )
        except MediaSecurityError:
            # The provider already generated the image. Never buy it again on a download failure.
            raise
        except Exception as e:
            raise map_provider_exception(e, "OpenRouter", "image generation") from e

    async def _generate_image_async(self, messages, config):
        prompt = messages[-1]["content"]
        try:
            import httpx
        except ImportError:
            raise ProviderError("httpx client library is required for OpenRouter Image Generation. Run: pip install httpx")

        from .openai_provider import _image_async

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        model = config.extra.get("media_model", self.model)
        payload = {
            "model": model,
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
            image = await _image_async(data["data"][0], config.extra.get("timeout", 30.0))
            return Response(
                text=f"Generated image via OpenRouter ({model}) for: {prompt}", media=image, media_model=model,
            )
        except MediaSecurityError:
            # The provider already generated the image. Never buy it again on a download failure.
            raise
        except Exception as e:
            raise map_provider_exception(e, "OpenRouter", "image generation") from e

    def _generate_audio(self, messages, config):
        raise ProviderError("OpenRouter does not support Audio Generation via this library.")

    async def _generate_audio_async(self, messages, config):
        raise ProviderError("OpenRouter does not support Audio Generation via this library.")
