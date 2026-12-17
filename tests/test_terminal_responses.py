"""A terminal provider decision is not a request for schema correction."""

import asyncio

import pytest

from ask_ai import Anthropic, Azure, Google, Groq, Observability, OpenAI, OpenAICompatibleProvider, OpenRouter, Usage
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
    assert events[0]["metadata"].prior_validation_usage == ()
    assert events[0]["metadata"].usage == (None if kind is Google else Usage(3, 2, 5))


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


@pytest.mark.parametrize("kind", CHAT + [Anthropic, Google])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_refusal_reports_only_final_usage_and_retains_prior_attempt(kind, asynchronous, wire):
    wire.kind = kind
    denied = terminal(kind, "safety" if kind is Google else "refusal")
    if kind is Google:
        denied["usageMetadata"] = {"promptTokenCount": 9, "candidatesTokenCount": 1, "totalTokenCount": 10}
    elif kind is Anthropic:
        denied["usage"] = {"input_tokens": 9, "output_tokens": 1}
    else:
        denied["usage"] = {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 10}
    wire.replies.extend([(200, {}, payload(kind, False, "invalid")), (200, {}, denied)])
    events = []

    async def run():
        async with client_for(kind) as client:
            client.use(Observability(events.append))
            with pytest.raises(StructuredValidationError):
                opts = dict(response_model=Answer, validation_retries=2)
                if asynchronous:
                    await client.ask_async("q", **opts)
                else:
                    client.ask("q", **opts)

    asyncio.run(run())
    assert len(wire.requests) == 2
    assert len(events) == 1 and events[0]["type"] == "failed"
    assert PRIVATE not in repr(events)
    metadata = events[0]["metadata"]
    assert metadata.usage == Usage(9, 1, 10)
    assert metadata.prior_validation_usage == (Usage(3, 2, 5),)
    assert metadata.estimated_cost is None


@pytest.mark.parametrize("outcome", ["success", "invalid", "refused", "transport"])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_corrections_preserve_unknown_usage_without_reusing_counts(outcome, asynchronous, wire):
    from ask_ai.exceptions import ProviderError

    missing = payload(OpenAI, False, "invalid")
    missing.pop("usage")
    partial = payload(OpenAI, False, "invalid")
    partial["usage"] = {"prompt_tokens": 7}
    wire.replies.extend([(200, {}, missing), (200, {}, partial)])
    if outcome == "refused":
        denied = terminal(OpenAI, "refusal")
        denied.pop("usage")
        wire.replies.append((200, {}, denied))
    if outcome == "transport":
        wire.replies.append((401, {}, {"error": {"message": PRIVATE}}))
    wire.content = '{"value":1}' if outcome == "success" else "invalid"
    events = []

    async def run():
        async with client_for(OpenAI) as client:
            client.use(Observability(events.append, pricing={client.model: {"input": 1, "output": 2}}))
            opts = dict(response_model=Answer, validation_retries=2, retry=0)

            async def ask():
                return await client.ask_async("q", **opts) if asynchronous else client.ask("q", **opts)

            if outcome == "success":
                response = await ask()
                assert response.metadata.estimated_cost == pytest.approx(7 / 1_000_000)
                assert response.metadata == events[0]["metadata"]
            else:
                with pytest.raises(ProviderError if outcome == "transport" else StructuredValidationError):
                    await ask()

    asyncio.run(run())
    assert len(wire.requests) == 3
    assert len(events) == 1 and PRIVATE not in repr(events)
    metadata = events[0]["metadata"]
    assert metadata.usage == (Usage(3, 2, 5) if outcome in ("success", "invalid") else None)
    assert metadata.prior_validation_usage == (None, Usage(input_tokens=7))


def test_network_retry_is_not_a_validation_response_and_history_is_per_call(wire, monkeypatch):
    monkeypatch.setattr("ask_ai.base._retry_delay", lambda *_: 0)
    wire.replies.extend([
        (200, {}, payload(OpenAI, False, "invalid")),
        (503, {}, {"error": {"message": "unavailable"}}),
    ])
    wire.content = '{"value":1}'
    with client_for(OpenAI) as client:
        first = client.ask("q", response_model=Answer, validation_retries=1, retry=1)
        second = client.ask("q", response_model=Answer)
    assert len(wire.requests) == 4
    assert first.metadata.retry_count == 1
    assert first.metadata.prior_validation_usage == (Usage(3, 2, 5),)
    assert first.metadata.usage == first.usage == Usage(3, 2, 5)
    assert second.metadata.prior_validation_usage == ()


def test_attempt_cap_keeps_last_invalid_response_out_of_prior_usage(wire):
    wire.content = "invalid"
    events = []
    with client_for(OpenAI) as client:
        client.use(Observability(events.append))
        with pytest.raises(StructuredValidationError):
            client.ask("q", response_model=Answer, validation_retries=2, max_attempts=1)
    assert len(events) == len(wire.requests) == 1
    assert events[0]["metadata"].usage == Usage(3, 2, 5)
    assert events[0]["metadata"].prior_validation_usage == ()


def test_schema_rejection_does_not_add_a_generation(wire):
    wire.replies.append((400, {}, {"error": {"message": "response_format is not supported"}}))
    wire.content = '{"value":1}'
    with client_for(OpenAI) as client:
        result = client.ask("q", response_model=Answer, validation_retries=1)
    assert len(wire.requests) == 2
    assert result.metadata.usage == Usage(3, 2, 5)
    assert result.metadata.prior_validation_usage == ()
