"""Real SDK parsing with controlled responses. No paid calls."""

import asyncio
import json

import pytest

from ask_ai import Anthropic, Azure, Completed, DeepSeek, Google, Groq, OpenAI, TextDelta, UsageUpdate
from tests.test_sdk_transport import PROVIDERS, client_for, payload, sse
from tests.test_sdk_transport import wire as wire


def reply(kind, streaming, reason):
    body = payload(kind, streaming, "AB")
    if not streaming:
        if kind is Google:
            body["candidates"][0]["finishReason"] = reason
        elif kind is Anthropic:
            body["stop_reason"] = reason
        else:
            body["choices"][0]["finish_reason"] = reason
        return 200, {}, body

    if kind is Google:
        chunk = json.loads(body[-1].removeprefix(b"data: "))
        chunk["candidates"][0]["finishReason"] = reason
        body[-1] = sse(chunk)
    elif kind is Anthropic:
        body[-2] = body[-2].replace(b'"end_turn"', json.dumps(reason).encode())
    else:
        # Follow the finishing choice with a separate usage frame when present.
        index = -2 if kind in (Groq, DeepSeek) else -3
        chunk = json.loads(body[index].removeprefix(b"data: "))
        chunk["choices"][0]["finish_reason"] = reason
        body[index] = sse(chunk)
    return 200, {"Content-Type": "text/event-stream"}, b"".join(body)


@pytest.mark.parametrize("kind", PROVIDERS)
@pytest.mark.parametrize("operation", ["ask", "ask_async", "ask_stream_events", "ask_stream_events_async"])
@pytest.mark.parametrize("limited", [True, False])
def test_finish_reason_is_native_and_does_not_cause_replay(kind, operation, limited, wire):
    normal, limit = {Google: ("STOP", "MAX_TOKENS"), Anthropic: ("end_turn", "max_tokens")}.get(
        kind, ("stop", "length")
    )
    expected = limit if limited else normal
    streaming = "stream" in operation
    wire.kind = kind
    wire.replies.append(reply(kind, streaming, expected))

    async def run():
        async with client_for(kind) as ai:
            result = getattr(ai, operation)("sample", retry=1)
            if not streaming:
                return await result if operation.endswith("_async") else result
            events = [e async for e in result] if operation.endswith("_async") else list(result)
            assert [e.text for e in events if isinstance(e, TextDelta)] == ["A", "B"]
            assert isinstance(events[-1], Completed)
            assert all(isinstance(e, (TextDelta, UsageUpdate)) for e in events[:-1])
            return events[-1].response

    response = asyncio.run(run())
    assert response.text == "AB"
    assert response.finish_reason == expected
    assert type(response.finish_reason) is str
    assert response.usage.total_tokens == 5
    assert len(wire.requests) == 1


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("case", ["empty", "partial", "invalid_tail", "usage_only"])
def test_stream_without_provider_reason_remains_unknown(case, asynchronous, wire):
    frames = payload(OpenAI, True, "")
    body = {
        "empty": b"",
        "partial": frames[0],
        "invalid_tail": frames[0] + b'data: {"id":',
        "usage_only": frames[-2] + frames[-1],
    }[case]
    wire.replies.append((200, {"Content-Type": "text/event-stream"}, body))

    async def run():
        async with client_for(OpenAI) as ai:
            if asynchronous:
                return [e async for e in ai.ask_stream_events_async("test", retry=1)]
            return list(ai.ask_stream_events("test", retry=1))

    events = asyncio.run(run())
    assert isinstance(events[-1], Completed)
    assert events[-1].response.text == ("A" if case in ("partial", "invalid_tail") else "")
    assert events[-1].response.finish_reason is None
    assert len(wire.requests) == 1


@pytest.mark.parametrize("asynchronous", [False, True])
def test_error_after_text_cannot_become_completion_or_trigger_fallback(asynchronous, wire):
    from ask_ai import Error

    first = payload(OpenAI, True, "")[0]
    failure = sse({"error": {"message": "service unavailable", "type": "server_error", "code": 503}})
    wire.replies.append((200, {"Content-Type": "text/event-stream"}, first + failure))

    async def run():
        async with client_for(OpenAI) as ai, client_for(Groq) as backup:
            opts = dict(providers=[ai, backup], retry=1)
            if asynchronous:
                return [e async for e in ai.ask_stream_events_async("test", **opts)]
            return list(ai.ask_stream_events("test", **opts))

    events = asyncio.run(run())
    assert len(events) == 2
    assert isinstance(events[0], TextDelta) and events[0].text == "A"
    assert isinstance(events[-1], Error) and events[-1].emitted_chunks == 1
    assert len(wire.requests) == 1


@pytest.mark.parametrize("operation", ["ask_stream", "ask_stream_async", "ask_stream_events", "ask_stream_events_async"])
@pytest.mark.parametrize("position", ["before", "after", "terminal"])
def test_azure_annotation_without_delta_does_not_interrupt_stream(operation, position, wire):
    frames = payload(Azure, True, "")
    choice = {"index": 0, "finish_reason": None, "content_filter_results": {"hate": {"filtered": False}}}
    if position == "terminal":
        choice = {"index": 0, "finish_reason": "content_filter", "delta": None}
    annotation = sse({"id": "", "created": 0, "object": "", "model": "", "choices": [choice]})
    if position == "terminal":
        frames[1] = annotation
    else:
        last = json.loads(frames[1].removeprefix(b"data: "))
        last["choices"][0]["finish_reason"] = "stop"
        frames[1] = sse(last)
        frames.insert(0 if position == "before" else 2, annotation)
    wire.kind = Azure
    wire.replies.append((200, {"Content-Type": "text/event-stream"}, tuple(frames)))

    async def run():
        async with client_for(Azure) as ai:
            stream = getattr(ai, operation)("sample", retry=1)
            return [item async for item in stream] if operation.endswith("_async") else list(stream)

    items = asyncio.run(run())
    expected = "A" if position == "terminal" else "AB"
    if "events" in operation:
        assert isinstance(items[-1], Completed)
        assert items[-1].response.text == expected
        assert items[-1].response.finish_reason == ("content_filter" if position == "terminal" else "stop")
        assert items[-1].response.usage.total_tokens == 5
        assert [(e.index, e.text) for e in items if isinstance(e, TextDelta)] == list(enumerate(expected))
    else:
        assert items == list(expected)
    assert len(wire.requests) == wire.closed == 1


def test_unexplained_null_delta_after_text_still_fails_without_replay(wire):
    from ask_ai import Error

    first = payload(Azure, True, "")[0]
    incomplete = json.loads(first.removeprefix(b"data: "))
    incomplete["choices"][0]["delta"] = None
    wire.replies.append((200, {"Content-Type": "text/event-stream"}, (first, sse(incomplete))))

    with client_for(Azure) as ai:
        events = list(ai.ask_stream_events("sample", retry=1))
    assert len(events) == 2
    assert isinstance(events[0], TextDelta) and events[0].text == "A"
    assert isinstance(events[-1], Error) and events[-1].emitted_chunks == 1
    assert len(wire.requests) == wire.closed == 1


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("fallback", [False, True])
def test_sdk_error_retains_last_reported_usage_only(wire, asynchronous, fallback):
    from ask_ai import Error, Observability, Usage

    frames = payload(OpenAI, True, "")
    latest = json.loads(frames[-2].removeprefix(b"data: "))
    latest["usage"] = {"prompt_tokens": 3, "completion_tokens": 6, "total_tokens": 9}
    failed = sse({"error": {"message": "private reason", "type": "server_error", "code": 503}})
    data = (frames[0], frames[-2], sse(latest), failed)
    wire.replies.append((200, {"Content-Type": "text/event-stream"}, data))
    observed = []

    async def run():
        async with client_for(OpenAI) as client, client_for(Groq) as other:
            client.use(Observability(observed.append, pricing={client.model: {"input": 1, "output": 1}}))
            opts = {"providers": [client, other]} if fallback else {}
            if asynchronous:
                return [e async for e in client.ask_stream_events_async("private query", retry=1, **opts)]
            return list(client.ask_stream_events("private query", retry=1, **opts))

    items = asyncio.run(run())
    assert items[:-1] == [TextDelta("A", 0), UsageUpdate(3, 2, 5), UsageUpdate(3, 6, 9)]
    assert isinstance(items[-1], Error) and items[-1].emitted_chunks == 1
    assert len(wire.requests) == wire.closed == 1
    assert len(observed) == 1 and observed[0]["type"] == "failed"
    assert "private" not in repr(observed) and "response" not in observed[0]
    meta = observed[0]["metadata"]
    assert meta.usage == Usage(3, 6, 9)
    assert meta.estimated_cost is None and meta.prior_validation_usage == ()
