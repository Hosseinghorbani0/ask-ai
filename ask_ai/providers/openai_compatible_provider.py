from types import ModuleType
from typing import Optional
from urllib.parse import urlsplit

from ..base import BaseProvider
from ..capabilities import Capabilities
from ..exceptions import ProviderError
from .openai_provider import OpenAIProvider

openai: Optional[ModuleType]
try:
    import openai as openai_module
except ImportError:
    openai = None
else:
    openai = openai_module

class OpenAICompatibleProvider(OpenAIProvider):
    """Provider for servers implementing the OpenAI Chat Completions API."""

    provider_name = "OpenAI-compatible"
    option_names = frozenset()

    def __init__(
        self,
        base_url: str,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        headers: Optional[dict[str, str]] = None,
        strict_options: bool = False,
        **kwargs,
    ):
        parsed_url = urlsplit(base_url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.hostname:
            raise ValueError("base_url must be an absolute HTTP or HTTPS URL.")
        if parsed_url.username is not None or parsed_url.password is not None:
            raise ValueError("base_url must not contain embedded credentials.")
        if not model:
            raise ValueError("model is required for an OpenAI-compatible provider.")
        if headers is not None and any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in headers.items()
        ):
            raise TypeError("headers must map strings to strings.")
        if openai is None:
            raise ProviderError("OpenAI client library not installed. Run: pip install askai-python[openai]")

        self.base_url = base_url.rstrip("/")
        self.headers = dict(headers or {})
        BaseProvider.__init__(
            self,
            api_key=api_key or "EMPTY",
            model=model,
            strict_options=strict_options,
            **kwargs,
        )
        self.client = openai.OpenAI(
            base_url=self.base_url,
            api_key=self.api_key,
            default_headers=self.headers or None,
            timeout=self.config.extra.get("timeout", 30.0),
            max_retries=0,
        )
        self._disable_redirects(self.client)
        self._async_client = None

    def capabilities(self) -> Capabilities:
        return Capabilities(streaming=True, async_streaming=True)

    def _get_api_key_env_var(self):
        return "OPENAI_API_KEY"

    def _get_default_model(self):
        return None

    @property
    def async_client(self):
        if self._async_client is None:
            self._async_client = openai.AsyncOpenAI(
                base_url=self.base_url,
                api_key=self.api_key,
                default_headers=self.headers or None,
                timeout=self.config.extra.get("timeout", 30.0),
                max_retries=0,
            )
            self._disable_redirects(self._async_client)
        self._check_async_client_loop()
        return self._async_client
