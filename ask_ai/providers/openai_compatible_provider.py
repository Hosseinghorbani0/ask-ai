from typing import Optional
from urllib.parse import urlsplit

from ..base import BaseProvider
from ..capabilities import Capabilities
from ._sdk import openai_sdk
from .openai_provider import OpenAIProvider


class OpenAICompatibleProvider(OpenAIProvider):
    """Provider for servers implementing the OpenAI Chat Completions API."""

    provider_name = "OpenAI-compatible"
    option_names = frozenset()
    _inherit_openai_account = True
    _trust_environment = True

    declared_capabilities = Capabilities(streaming=True, async_streaming=True)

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
        self.base_url = base_url.rstrip("/")
        self.headers = dict(headers or {})
        BaseProvider.__init__(
            self,
            api_key=api_key or "EMPTY",
            model=model,
            strict_options=strict_options,
            **kwargs,
        )
        sdk = openai_sdk()
        transport = {} if self._trust_environment else {"http_client": sdk.DefaultHttpxClient(trust_env=False)}
        self.client = sdk.OpenAI(
            base_url=self.base_url,
            api_key=self.api_key,
            default_headers=self.headers or None,
            timeout=self.config.extra.get("timeout", 30.0),
            max_retries=0,
            **transport,
        )
        self._configure_compatible_client(self.client)
        self._async_client = None

    def _configure_compatible_client(self, client) -> None:
        self._disable_redirects(client)
        if not self._inherit_openai_account:
            # SDK constructors inherit OPENAI_ORG_ID and OPENAI_PROJECT_ID.
            # Those account identifiers are scoped to OpenAI.
            client.organization = None
            client.project = None

    def _get_default_model(self):
        return None

    @property
    def async_client(self):
        if self._async_client is None:
            sdk = openai_sdk()
            transport = {} if self._trust_environment else {"http_client": sdk.DefaultAsyncHttpxClient(trust_env=False)}
            self._async_client = sdk.AsyncOpenAI(
                base_url=self.base_url,
                api_key=self.api_key,
                default_headers=self.headers or None,
                timeout=self.config.extra.get("timeout", 30.0),
                max_retries=0,
                **transport,
            )
            self._configure_compatible_client(self._async_client)
        self._check_async_client_loop()
        return self._async_client
