"""The default text, event and thread adapters share sync iterator ownership."""

import asyncio

import pytest

from ask_ai import Completed, Error, ProviderUnavailableError, TextDelta
from tests.test_dispatch import Client, Owner


class SyncOnly(Owner):
    def __init__(self, chunks, error=None, close_error=None):
        super().__init__()
        self.chunks = chunks
        self.error = error
        self.close_error = close_error
        self.calls = self.closed = 0

    def _send_request_stream(self, messages, config):
        self.calls += 1
        owner = self
        chunks = iter(self.chunks)

        class Source:
            def __iter__(self):
                return self

            def __next__(self):
                if owner.error is not None:
                    raise owner.error
                return next(chunks)

            def close(self):
                owner.closed += 1
                if owner.close_error is not None:
                    raise owner.close_error
                raise ProviderUnavailableError("private cleanup detail")

        return Source()


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("mode", ["text", "events", "session"])
@pytest.mark.parametrize("chunks", [[], ["a", "b"]])
def test_sync_only_close_failure_never_replays(chunks, mode, asynchronous, monkeypatch, caplog):
    monkeypatch.setattr("ask_ai.base._retry_delay", lambda *_: 0)
    provider, backup = SyncOnly(chunks), Client()
    session = provider.session()
    target = session if mode == "session" else provider
    options = {} if mode == "session" else {"providers": [provider, backup]}

    async def collect():
        method = target.ask_stream_events_async if mode == "events" else target.ask_stream_async
        return [item async for item in method("q", retry=1, **options)]

    if asynchronous:
        items = asyncio.run(collect())
    else:
        method = target.ask_stream_events if mode == "events" else target.ask_stream
        items = list(method("q", retry=1, **options))
    assert provider.calls == provider.closed == 1 and backup.calls == 0
    if mode == "events":
        assert items[:-1] == [TextDelta(chunk, i) for i, chunk in enumerate(chunks)]
        assert isinstance(items[-1], Completed) and items[-1].response.text == "".join(chunks)
    else:
        assert items == chunks
    if mode == "session":
        assert [m["content"] for m in session.messages] == ["q", "".join(chunks)]
    assert "private cleanup detail" not in caplog.text


@pytest.mark.parametrize("asynchronous", [False, True])
def test_sync_only_event_read_error_survives_cleanup(asynchronous):
    original = ValueError("read")
    provider = SyncOnly([], original)

    async def collect():
        return [item async for item in provider.ask_stream_events_async("q")]

    items = asyncio.run(collect()) if asynchronous else list(provider.ask_stream_events("q"))
    assert len(items) == 1 and isinstance(items[0], Error) and items[0].error is original
    assert provider.calls == provider.closed == 1


def test_sync_event_early_exit_closes_source_once():
    provider = SyncOnly(["a", "b"])
    stream = provider.ask_stream_events("q")
    assert next(stream) == TextDelta("a", 0)
    stream.close()
    assert provider.calls == provider.closed == 1


@pytest.mark.parametrize("stage", ["read", "close"])
@pytest.mark.parametrize("events", [False, True])
def test_sync_only_worker_propagates_cancellation(stage, events):
    cancelled = asyncio.CancelledError()
    provider = SyncOnly([], cancelled) if stage == "read" else SyncOnly([], close_error=cancelled)
    backup = Client()

    async def consume():
        method = provider.ask_stream_events_async if events else provider.ask_stream_async
        stream = method("q", providers=[provider, backup], retry=1)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(anext(stream), 2)

    asyncio.run(consume())
    assert provider.calls == provider.closed == 1 and backup.calls == 0
