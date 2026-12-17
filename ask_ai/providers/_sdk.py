"""Keep optional dependencies behind client construction, including when all extras are installed."""

from types import ModuleType
from typing import Any, Optional

from ..config import AdvancedConfig
from ..exceptions import ProviderError, StructuredValidationError
from ..observability import Usage


def finish_reason(result: Any) -> Optional[str]:
    """Return the native reason for the first choice, including string-valued SDK enums."""
    choices = getattr(result, "choices", None) or getattr(result, "candidates", None)
    reason = getattr(choices[0], "finish_reason", None) if choices else getattr(result, "stop_reason", None)
    value = getattr(reason, "value", reason)
    return value if isinstance(value, str) and value else None


def check_structured_result(result: Any, config: AdvancedConfig, usage: Optional[Usage]) -> None:
    """Stop explicit terminal outcomes before local parsing can schedule a correction."""
    if config.extra.get("response_model") is None:
        return

    def rejected(message: str) -> StructuredValidationError:
        error = StructuredValidationError(message)
        error._usage = usage
        return error

    reason = finish_reason(result)
    choices = getattr(result, "choices", None)
    message = getattr(choices[0], "message", None) if choices else None
    if reason == "refusal" or getattr(message, "refusal", None):
        raise rejected("Provider declined the structured response.")

    candidates = getattr(result, "candidates", None)
    feedback = getattr(result, "prompt_feedback", None)
    block = getattr(feedback, "block_reason", None)
    blocked = {"content_filter", "SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "RECITATION", "MODEL_ARMOR"}
    if reason in blocked or (not candidates and block and block != "BLOCKED_REASON_UNSPECIFIED"):
        raise rejected("Provider blocked the structured response.")

    # Gemini can finish with STOP and only a function call. Inspect parts before
    # accessing .text, which discards non-text parts and can emit a warning.
    content = getattr(candidates[0], "content", None) if candidates else None
    parts = getattr(content, "parts", None) or ()
    function_only = any(getattr(p, "function_call", None) for p in parts) and not any(
        getattr(p, "text", None) and not getattr(p, "thought", False) for p in parts
    )
    chat_tool = getattr(message, "tool_calls", None) or getattr(message, "function_call", None)
    if reason in {"tool_calls", "function_call", "tool_use"} or function_only or (
        chat_tool and not getattr(message, "content", None)
    ):
        raise rejected("Provider requested a tool instead of a structured response.")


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
