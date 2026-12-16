import json
import re
from collections.abc import Iterator

from ._json import JSONValue, loads
from .exceptions import AskAIParsingError

# Pre-compiled regex patterns for performance
_CODE_BLOCK_RE = re.compile(r'```(?:[\w]*\n)?(.*?)```', re.DOTALL)
_THINK_BLOCK_RE = re.compile(r'<think>.*?</think>', re.DOTALL)
_HTML_TAG_RE = re.compile(r'<[^>]+>')
_JSON_BLOCK_RE = re.compile(r'```(?:json)?\s*\n?([\s\S]*?)```')


def clean_markdown(text: str) -> str:
    """Removes markdown code blocks like ```json ... ```"""
    text = text.strip()
    if text.startswith("```"):
        first_newline = text.find("\n")
        if first_newline != -1:
            text = text[first_newline + 1:]
        if text.endswith("```"):
            text = text[:-3]
    return text.strip()


def extract_code(text: str) -> str:
    """Extracts code blocks from text, ignoring conversational filler."""
    text = str(text)
    matches = _CODE_BLOCK_RE.findall(text)
    if matches:
        return "\n\n".join(m.strip() for m in matches)
    return text


def strip_tags(text: str) -> str:
    """Removes XML/HTML tags, including <think>...</think> blocks."""
    text = _THINK_BLOCK_RE.sub('', text)
    text = _HTML_TAG_RE.sub('', text)
    return text.strip()


def _json_candidates(text: str) -> Iterator[str]:
    yield text
    cleaned = clean_markdown(text)
    if cleaned != text:
        yield cleaned
    match = _JSON_BLOCK_RE.search(text)
    if match and match.group(1).strip() != cleaned:
        yield match.group(1).strip()


def parse_json(text: str) -> JSONValue:
    """Accept Markdown wrappers, while retaining the same value checks as structured output."""
    for candidate in _json_candidates(text):
        try:
            return loads(candidate)
        except json.JSONDecodeError:
            continue
        except (ValueError, RecursionError, TypeError):
            # A complete but ambiguous or out-of-range value is terminal.
            break
    raise AskAIParsingError(
        f"Failed to parse JSON from response ({len(text)} characters)."
    )
