"""A stream already opened for this request must not be acquired again."""

import asyncio
from types import SimpleNamespace

import pytest

from ask_ai import Completed, Error, Google, ProviderInvalidRequestError, ProviderUnavailableError, TextDelta
from tests.test_dispatch import Client, Owner
from tests.test_sdk_transport import client_for
from tests.test_sdk_transport import wire as wire


class SinglePass:
    def __init__(self, items):
        self.items = iter(items)
        self.starts = self.closes = 0

    def __iter__(self):
        self.starts += 1
        if self.starts > 1:
            raise ProviderUnavailableError("already opened")
        return self

    __aiter__ = __iter__

    def __next__(self):
        return next(self.items)

    async def __anext__(self):
        try:
            return next(self)
        except StopIteration:
            raise StopAsyncIteration from None

    def close(self):
        self.closes += 1

    async def aclose(self):
        self.close()


@pytest.mark.parametrize("chunks", [[], ["a", "b"]])
def test_typed_stream_does_not_reopen_or_fall_back(chunks, monkeypatch):
    monkeypatch.setattr("ask_ai.base._retry_delay", lambda *_: 0)
    opened = []

    class Primary(Owner):
        def _send_request_stream(self, messages, config):
            opened.append(SinglePass(chunks))
            return opened[-1]

    primary, backup = Primary(), Client()
    items = list(primary.ask_stream_events("q", providers=[primary, backup], retry=1))
    assert [(s.starts, s.closes) for s in opened] == [(1, 1)]
    assert backup.calls == 0
    assert items[:-1] == [TextDelta(x, i) for i, x in enumerate(chunks)]
    assert isinstance(items[-1], Completed) and items[-1].response.text == "".join(chunks)


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("events", [False, True])
@pytest.mark.parametrize("first", ["", "a"])
def test_google_prefetch_keeps_the_same_cursor(wire, monkeypatch, asynchronous, events, first):
    monkeypatch.setattr("ask_ai.base._retry_delay", lambda *_: 0)
    opened = []

    def create(*args, **kwargs):
        opened.append(SinglePass([SimpleNamespace(text=t) for t in (first, "b")]))
        return opened[-1]

    async def run():
        async with client_for(Google) as client:
            sdk = client.client.aio if asynchronous else client.client
            monkeypatch.setattr(type(sdk.models), "generate_content_stream", create)
            if asynchronous:
                method = client.ask_stream_events_async if events else client.ask_stream_async
                return [item async for item in method("offline", retry=1)]
            method = client.ask_stream_events if events else client.ask_stream
            return list(method("offline", retry=1))

    items = asyncio.run(run())
    assert [(s.starts, s.closes) for s in opened] == [(1, 1)]
    assert not wire.requests
    if events:
        assert isinstance(items[-1], Completed) and items[-1].response.text == first + "b"
        assert items[:-1] == [TextDelta(x, i) for i, x in enumerate(first + "b")]
    else:
        assert items == list(first + "b")


@pytest.mark.parametrize("events", [False, True])
def test_google_acquisition_failure_closes_request_without_replay(wire, monkeypatch, events):
    failure = ProviderInvalidRequestError("cannot start")
    opened, closed = [], []
    backup = Client()

    class Source:
        def __aiter__(self):
            raise failure

        async def close(self):
            closed.append(self)
            raise ProviderUnavailableError("cleanup")

    async def create(*args, **kwargs):
        opened.append(Source())
        return opened[-1]

    async def run():
        async with client_for(Google) as client:
            monkeypatch.setattr(type(client.client.aio.models), "generate_content_stream", create)
            options = {"providers": [client, backup], "retry": 1}
            if events:
                stream = client.ask_stream_events_async("q", **options)
                assert [item async for item in stream] == [Error(failure, 0)]
            else:
                with pytest.raises(ProviderInvalidRequestError) as exc:
                    await anext(client.ask_stream_async("q", **options))
                assert exc.value is failure

    asyncio.run(run())
    assert len(opened) == 1 and closed == opened
    assert not backup.calls and not wire.requests
