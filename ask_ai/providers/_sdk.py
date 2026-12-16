"""Keep optional dependencies behind client construction, including when all extras are installed."""

from types import ModuleType

from ..exceptions import ProviderError


def _unavailable(extra: str) -> ProviderError:
    return ProviderError(
        f"Could not import the {extra} SDK. Check the installation with "
        f"python -m pip install askai-python[{extra}]"
    )


def openai_sdk() -> ModuleType:
    try:
        import openai
    except ImportError as exc:
        raise _unavailable("openai") from exc
    return openai


def anthropic_sdk() -> ModuleType:
    try:
        import anthropic
    except ImportError as exc:
        raise _unavailable("anthropic") from exc
    return anthropic


def groq_sdk() -> ModuleType:
    try:
        import groq
    except ImportError as exc:
        raise _unavailable("groq") from exc
    return groq


def google_sdk() -> ModuleType:
    try:
        from google import genai
    except ImportError as exc:
        raise _unavailable("google") from exc
    return genai
