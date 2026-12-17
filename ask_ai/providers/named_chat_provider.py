"""Named hosted providers using the existing Chat Completions transport."""

import os
from typing import Optional

from ..exceptions import AskAIConfigError
from .openai_compatible_provider import OpenAICompatibleProvider


class _NamedChatProvider(OpenAICompatibleProvider):
    _base_url: str
    _use_openai_token_limit = False
    _request_stream_usage = False

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None, **kwargs):
        key = os.environ.get(self._api_key_env) if api_key is None else api_key
        if not key or not key.strip():
            raise AskAIConfigError(
                f"{self.provider_name} API key is missing. Set {self._api_key_env} or pass api_key=."
            )
        if not model or not model.strip():
            raise AskAIConfigError(f"Choose a {self.provider_name} model with model= or --model in the CLI.")
        super().__init__(base_url=self._base_url, api_key=key, model=model, **kwargs)


class DeepSeek(_NamedChatProvider):
    """Text chat and streaming with the DeepSeek API."""

    provider_name = "DeepSeek"
    _base_url = "https://api.deepseek.com"
    _api_key_env = "DEEPSEEK_API_KEY"


class Together(_NamedChatProvider):
    """Text chat and streaming with Together AI."""

    provider_name = "Together AI"
    _base_url = "https://api.together.ai/v1"
    _api_key_env = "TOGETHER_API_KEY"


class Fireworks(_NamedChatProvider):
    """Text chat and streaming with Fireworks AI."""

    provider_name = "Fireworks AI"
    _base_url = "https://api.fireworks.ai/inference/v1"
    _api_key_env = "FIREWORKS_API_KEY"
    _request_stream_usage = True


class Cerebras(_NamedChatProvider):
    """Text chat and streaming with Cerebras Inference."""

    provider_name = "Cerebras"
    _base_url = "https://api.cerebras.ai/v1"
    _api_key_env = "CEREBRAS_API_KEY"


class NVIDIA(_NamedChatProvider):
    """Text chat and streaming with NVIDIA's hosted NIM endpoint."""

    provider_name = "NVIDIA NIM"
    _base_url = "https://integrate.api.nvidia.com/v1"
    _api_key_env = "NVIDIA_API_KEY"


class SambaNova(_NamedChatProvider):
    """Text chat and streaming with SambaCloud."""

    provider_name = "SambaNova"
    _base_url = "https://api.sambanova.ai/v1"
    _api_key_env = "SAMBANOVA_API_KEY"
