"""Connect to a local Ollama server through its Chat Completions endpoint."""

from typing import Optional

from ..exceptions import AskAIConfigError
from .openai_compatible_provider import OpenAICompatibleProvider


class Ollama(OpenAICompatibleProvider):
    """Text chat and streaming on the local Ollama endpoint."""

    provider_name = "Ollama"
    _api_key_env = ""
    _inherit_openai_account = False
    _request_stream_usage = True
    _trust_environment = False
    _use_openai_token_limit = False

    def __init__(self, model: Optional[str] = None, **kwargs):
        if not model or not model.strip():
            raise AskAIConfigError("Choose a local Ollama model with model= or --model in the CLI.")
        super().__init__(base_url="http://127.0.0.1:11434/v1", api_key="ollama", model=model, **kwargs)
