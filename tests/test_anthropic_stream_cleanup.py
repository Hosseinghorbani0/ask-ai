"""Run Anthropic's own context managers on an offline HTTP transport."""

import asyncio

import pytest

from ask_ai import Anthropic, Completed, Error, ProviderError, ProviderUnavailableError
from tests.test_sdk_transport import client_for
from tests.test_sdk_transport import wire as wire


@pytest.mark.parametrize("events", [False, True])
@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("stage", ["entry", "read", "success"])
def test_anthropic_cleanup_does_not_change_result(stage, asynchronous, events, wire, monkeypatch, caplog):
    from anthropic import AsyncMessageStream, MessageStream

    wire.kind = Anthropic
    if stage == "entry":
        wire.replies.append((401, {}, {"error": {"type": "authentication_error", "message": "invalid key"}}))
    if stage == "read":
        failure = b'event: error\ndata: {"type":"error","error":{"type":"invalid_request_error","message":"invalid"}}\n\n'
        wire.replies.append((200, {"Content-Type": "text/event-stream"}, (failure,)))

    monkeypatch.setattr("ask_ai.base._retry_delay", lambda *_: 0)
    closed = []

    def fail():
        closed.append(True)
        raise ProviderUnavailableError("private cleanup data")

    close, aclose = MessageStream.close, AsyncMessageStream.close

    def bad_close(self):
        close(self)
        fail()

    async def bad_aclose(self):
        await aclose(self)
        fail()

    monkeypatch.setattr(MessageStream, "close", bad_close)
    monkeypatch.setattr(AsyncMessageStream, "close", bad_aclose)

    async def run():
        async with client_for(Anthropic) as client:
            async def collect():
                if asynchronous:
                    method = client.ask_stream_events_async if events else client.ask_stream_async
                    return [item async for item in method("offline", retry=1)]
                method = client.ask_stream_events if events else client.ask_stream
                return list(method("offline", retry=1))

            if stage == "success":
                items = await collect()
                if events:
                    assert isinstance(items[-1], Completed) and items[-1].response.text == "AB"
                else:
                    assert "".join(items) == "AB"
            elif events:
                items = await collect()
                assert len(items) == 1 and isinstance(items[0], Error)
                assert isinstance(items[0].error, ProviderError)
                assert not isinstance(items[0].error, ProviderUnavailableError)
            else:
                with pytest.raises(ProviderError) as exc:
                    await collect()
                assert not isinstance(exc.value, ProviderUnavailableError)

    asyncio.run(run())
    assert len(wire.requests) == 1 and len(closed) == int(stage != "entry")
    assert "private cleanup data" not in caplog.text


@pytest.mark.parametrize("events", [False, True])
def test_anthropic_close_failure_cannot_swallow_cancellation(events, wire, monkeypatch):
    from anthropic import AsyncMessageStream

    wire.kind, wire.block = Anthropic, True
    original = AsyncMessageStream.close

    async def bad_close(self):
        await original(self)
        raise ProviderUnavailableError("cleanup")

    monkeypatch.setattr(AsyncMessageStream, "close", bad_close)

    async def run():
        wire.waiting = asyncio.Event()
        async with client_for(Anthropic) as client:
            method = client.ask_stream_events_async if events else client.ask_stream_async
            stream = method("offline", retry=0)
            task = asyncio.create_task(anext(stream))
            await asyncio.wait_for(wire.waiting.wait(), 3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await stream.aclose()

    asyncio.run(run())
    assert len(wire.requests) == wire.closed == 1
