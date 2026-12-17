"""
ask-ai: A minimal Python SDK to switch between LLM providers in one line.
"""

__version__ = "0.7.0"

from .base import Response, StreamEvent
from .capabilities import Capabilities
from .config import AdvancedConfig
from .events import Completed, Error, TextDelta, ToolCall, UsageUpdate
from .exceptions import (
    AskAIConfigError,
    AskAIError,
    AskAINetworkError,
    AskAIParsingError,
    AskAIRateLimitError,
    MediaSecurityError,
    MediaTypeNotSupportedError,
    ProviderAuthError,
    ProviderConnectionError,
    ProviderError,
    ProviderInvalidRequestError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    StreamNotSupportedError,
    StructuredValidationError,
)
from .media import AudioObject, ImageObject
from .media_security import MediaPolicy, download_media
from .observability import Observability, ResponseMetadata, Usage
from .providers import (
    NVIDIA,
    XAI,
    Anthropic,
    Azure,
    Bedrock,
    Cerebras,
    Cloudflare,
    Cohere,
    DeepInfra,
    DeepSeek,
    Fireworks,
    Google,
    Groq,
    HuggingFace,
    Mistral,
    Ollama,
    OpenAI,
    OpenAICompatibleProvider,
    OpenRouter,
    SambaNova,
    Together,
)
from .router import Router
from .session import ConversationSession
from .structured import parse_structured

__all__ = [
    # Providers
    "OpenAI",
    "Anthropic",
    "Google",
    "Groq",
    "Azure",
    "OpenRouter",
    "OpenAICompatibleProvider",
    "DeepSeek",
    "Together",
    "Fireworks",
    "Cerebras",
    "NVIDIA",
    "SambaNova",
    "Cloudflare",
    "HuggingFace",
    "Cohere",
    "Bedrock",
    "DeepInfra",
    "XAI",
    "Mistral",
    "Ollama",
    # Core
    "AdvancedConfig",
    "Response",
    "ImageObject",
    "AudioObject",
    # Exceptions
    "AskAIError",
    "AskAIConfigError",
    "AskAINetworkError",
    "AskAIRateLimitError",
    "AskAIParsingError",
    "ProviderError",
    "ProviderAuthError",
    "ProviderConnectionError",
    "ProviderRateLimitError",
    "ProviderTimeoutError",
    "ProviderInvalidRequestError",
    "ProviderUnavailableError",
    "MediaTypeNotSupportedError",
    "MediaSecurityError",
    "StreamNotSupportedError",
    "StructuredValidationError",
    "parse_structured",
    "StreamEvent",
    "TextDelta",
    "ToolCall",
    "UsageUpdate",
    "Completed",
    "Error",
    "Observability",
    "ResponseMetadata",
    "Usage",
    "Capabilities",
    "Router",
    "ConversationSession",
    "MediaPolicy",
    "download_media",
]
