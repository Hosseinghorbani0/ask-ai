"""Named hosted providers using the existing Chat Completions transport."""

import os
import re
from typing import Optional

from ..exceptions import AskAIConfigError
from .openai_compatible_provider import OpenAICompatibleProvider


class _NamedChatProvider(OpenAICompatibleProvider):
    _base_url: str
    _inherit_openai_account = False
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


class Cloudflare(_NamedChatProvider):
    """Text chat and streaming with Cloudflare Workers AI."""

    provider_name = "Cloudflare Workers AI"
    _api_key_env = "CLOUDFLARE_API_KEY"

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        *,
        account_id: Optional[str] = None,
        **kwargs,
    ):
        account = os.environ.get("CLOUDFLARE_ACCOUNT_ID") if account_id is None else account_id
        if not account or re.fullmatch(r"[0-9a-fA-F]{32}", account) is None:
            raise AskAIConfigError("Set CLOUDFLARE_ACCOUNT_ID or account_id= to a 32-digit hexadecimal account ID.")
        self._base_url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1"
        super().__init__(api_key=api_key, model=model, **kwargs)


class HuggingFace(_NamedChatProvider):
    """Text chat and streaming through the Hugging Face Inference gateway."""

    provider_name = "Hugging Face Inference"
    _base_url = "https://router.huggingface.co/v1"
    _api_key_env = "HF_TOKEN"


class Cohere(_NamedChatProvider):
    """Text chat and streaming through Cohere's compatibility API."""

    provider_name = "Cohere"
    _base_url = "https://api.cohere.ai/compatibility/v1"
    _api_key_env = "COHERE_API_KEY"


class Bedrock(_NamedChatProvider):
    """Text chat and streaming with the regional Amazon Bedrock Mantle API."""

    provider_name = "Amazon Bedrock"
    _api_key_env = "AWS_BEARER_TOKEN_BEDROCK"

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        *,
        region: Optional[str] = None,
        **kwargs,
    ):
        if region is None:
            region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
        if not region or len(region) > 63 or re.fullmatch(r"[a-z]{2}(?:-[a-z]+)+-[0-9]+", region) is None:
            raise AskAIConfigError("Set AWS_REGION, AWS_DEFAULT_REGION, or region= to a valid AWS region.")
        self._base_url = f"https://bedrock-mantle.{region}.api.aws/v1"
        super().__init__(api_key=api_key, model=model, **kwargs)


class DeepInfra(_NamedChatProvider):
    """Text chat and streaming with DeepInfra's inference API."""

    provider_name = "DeepInfra"
    _base_url = "https://api.deepinfra.com/v1/openai"
    _api_key_env = "DEEPINFRA_API_TOKEN"


class XAI(_NamedChatProvider):
    """Stateless text chat and streaming with xAI's Chat Completions API."""

    provider_name = "xAI"
    _base_url = "https://api.x.ai/v1"
    _api_key_env = "XAI_API_KEY"
    _token_limit_parameter = "max_completion_tokens"


class Mistral(_NamedChatProvider):
    """Text chat and streaming through Mistral's compatibility preview."""

    provider_name = "Mistral AI"
    _base_url = "https://api.mistral.ai/openai/v1"
    _api_key_env = "MISTRAL_API_KEY"
