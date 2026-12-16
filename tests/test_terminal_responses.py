"""A terminal provider decision is not a request for schema correction."""

import asyncio

import pytest

from ask_ai import Anthropic, Azure, Google, Groq, Observability, OpenAI, OpenAICompatibleProvider, OpenRouter
from ask_ai.exceptions import StructuredValidationError
from tests.test_sdk_transport import Answer, client_for, payload
from tests.test_sdk_transport import wire as wire

PRIVATE = "fixture-private-data"
CHAT = [OpenAI, Azure, OpenRouter, OpenAICompatibleProvider, Groq]


def terminal(kind, case):
    if case == "prompt-block":
        return {"promptFeedback": {"blockReason": "SAFETY", "blockReasonMessage": PRIVATE}}
    if case == "function-only":
        part = {"functionCall": {"name": "lookup", "args": {"q": PRIVATE}}}
        return {"candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": [part]}}]}
    if kind is Google:
        return {"candidates": [{"finishReason": "SAFETY", "content": {"parts": [{"text": PRIVATE}]}}]}
    if kind is Anthropic:
        body = {**payload(kind, False, PRIVATE), "stop_reason": case}
        if case == "tool_use":
            body["content"] = [{"type": "tool_use", "id": "t", "name": "lookup", "input": {"q": PRIVATE}}]
        return body
    body = payload(kind, False, None)
    choice = body["choices"][0]
    if case == "refusal":
        choice["message"]["refusal"] = PRIVATE
    elif case == "legacy-function":
        choice["message"]["function_call"] = {"name": "lookup", "arguments": PRIVATE}
    else:
        choice["finish_reason"] = case
        if case == "tool_calls":
            choice["message"]["tool_calls"] = [
                {"id": "t", "type": "function", "function": {"name": "generate_image", "arguments": PRIVATE}}
            ]
    return body


@pytest.mark.parametrize(
    "kind,case",
    [(kind, case) for kind in CHAT for case in ("refusal", "content_filter", "tool_calls")]
    + [
        (Anthropic, "refusal"),
        (Anthropic, "tool_use"),
        (Google, "prompt-block"),
        (Google, "safety"),
        (Google, "function-only"),
        (OpenAICompatibleProvider, "legacy-function"),
    ],
)
@pytest.mark.parametrize("asynchronous", [False, True])
def test_terminal_response_never_corrects_or_falls_back(kind, case, asynchronous, wire, caplog):
    wire.kind = kind
    wire.content = '{"value":1}'
    wire.replies.append((200, {}, terminal(kind, case)))
    events = []

    async def run():
        async with client_for(kind) as ai, client_for(OpenAI) as backup:
            ai.use(Observability(events.append))
            options = dict(response_model=Answer, validation_retries=2, retry=1, providers=[ai, backup])
            with pytest.raises(StructuredValidationError) as err:
                if asynchronous:
                    await ai.ask_async("example", **options)
                else:
                    ai.ask("example", **options)
            assert PRIVATE not in str(err.value)

    asyncio.run(run())
    assert len(wire.requests) == 1
    assert PRIVATE not in repr(events) + caplog.text
    assert len(events) == 1 and events[0]["type"] == "failed"


@pytest.mark.parametrize("asynchronous", [False, True])
def test_invalid_json_still_gets_a_correction(asynchronous, wire):
    wire.content = '{"value":1}'
    wire.replies.append((200, {}, payload(OpenAI, False, "invalid")))

    async def run():
        async with client_for(OpenAI) as ai:
            opts = dict(response_model=Answer, validation_retries=1)
            return await ai.ask_async("q", **opts) if asynchronous else ai.ask("q", **opts)

    assert asyncio.run(run()).parsed == Answer(1)
    assert len(wire.requests) == 2


def test_refusal_during_correction_leaves_session_unchanged(wire):
    wire.replies.extend([(200, {}, payload(OpenAI, False, "invalid")), (200, {}, terminal(OpenAI, "refusal"))])
    wire.content = '{"value":1}'
    with client_for(OpenAI) as ai:
        session = ai.session(response_model=Answer, validation_retries=2)
        with pytest.raises(StructuredValidationError):
            session.ask("example")
        assert not session.messages
    assert len(wire.requests) == 2


def test_plain_text_still_preserves_native_response(wire):
    wire.kind = Anthropic
    wire.replies.append((200, {}, terminal(Anthropic, "refusal")))
    with client_for(Anthropic) as ai:
        result = ai.ask("q")
    assert result.text == PRIVATE
    assert result.finish_reason == "refusal"
    assert len(wire.requests) == 1


def test_unspecified_block_reason_allows_schema_correction(wire):
    wire.kind = Google
    wire.content = '{"value":1}'
    wire.replies.append((200, {}, {"promptFeedback": {"blockReason": "BLOCKED_REASON_UNSPECIFIED"}}))
    with client_for(Google) as ai:
        assert ai.ask("q", response_model=Answer, validation_retries=1).parsed == Answer(1)
    assert len(wire.requests) == 2
