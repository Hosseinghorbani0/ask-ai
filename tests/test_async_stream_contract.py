"""An async stream must be iterable without starting an extra generation."""

import asyncio
import gc
import inspect
import warnings
from functools import partial

import pytest

from ask_ai import Completed, Error, ProviderUnavailableError, Router, TextDelta
from tests.test_dispatch import Client, Owner


@pytest.mark.parametrize("failure", ["read", "empty", "cancel"])
def test_typed_adapter_cleanup_cannot_authorize_replay(failure, monkeypatch, caplog):
    monkeypatch.setattr("ask_ai.base._retry_delay", lambda *_: 0)
    original = ValueError("private reason")
    backup = Client()

    class Source:
        closed = 0

        def __aiter__(self):
            return self

        async def __anext__(self):
            if failure == "cancel":
                raise asyncio.CancelledError
            if failure == "empty":
                raise StopAsyncIteration
            raise original

        async def aclose(self):
            self.closed += 1
            raise ProviderUnavailableError("private cleanup")

    class Provider(Owner):
        calls = 0

        def _send_request_stream_async(self, messages, config):
            self.calls += 1
            self.source = Source()
            return self.source

    client = Provider()

    async def run():
        stream = client.ask_stream_events_async("q", providers=[client, backup], retry=1)
        if failure == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await anext(stream)
            return
        items = [x async for x in stream]
        if failure == "empty":
            assert len(items) == 1 and isinstance(items[0], Completed)
        else:
            assert items == [Error(original, 0)]

    asyncio.run(run())
    assert client.calls == client.source.closed == 1
    assert backup.calls == 0 and "private" not in caplog.text


@pytest.mark.parametrize("mode", [
    "router", "fallback", "events", "direct", "typed", "session", "event_hook", "partial",
])
def test_coroutine_adapter_is_rejected_without_creating_an_unawaited_call(mode):
    calls = []

    async def invalid(*args, **kwargs):
        calls.append("started")

    client, backup = Client(), Client()
    client.ask_stream_async = client.ask_stream_events_async = invalid
    owner = Owner()
    if mode == "partial":
        owner._send_request_stream_async = partial(invalid, "prefix")
    elif mode == "event_hook":
        owner._send_request_stream_events_async = invalid
    else:
        owner._send_request_stream_async = invalid

    async def run():
        if mode in ("typed", "events", "event_hook"):
            opts = {"providers": [client, backup]} if mode == "events" else {}
            items = [x async for x in owner.ask_stream_events_async("q", **opts)]
            assert len(items) == 1 and isinstance(items[0], Error)
            return items[0].error
        if mode == "router":
            stream = Router([client, backup]).ask_stream_async("q")
        elif mode == "fallback":
            stream = owner.ask_stream_async("q", providers=[client, backup])
        elif mode == "session":
            stream = owner.session().ask_stream_async("q")
        else:
            stream = owner.ask_stream_async("q")
        with pytest.raises(TypeError) as exc:
            await anext(stream)
        return exc.value

    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always", RuntimeWarning)
        error = asyncio.run(run())
        assert isinstance(error, TypeError) and "async iterator" in str(error)
        del error
        gc.collect()
    assert not [w for w in captured if issubclass(w.category, RuntimeWarning)]
    assert not calls and not backup.calls


def test_invalid_factory_result_may_belong_to_another_task():
    async def work():
        return 42

    async def run():
        shared = work()
        task = asyncio.create_task(shared)
        client = Client()
        client.ask_stream_async = lambda *a, **kw: shared
        with pytest.raises(TypeError):
            await anext(Router([client]).ask_stream_async("q"))
        assert await task == 42

    asyncio.run(run())


def test_awaitable_iterable_factory_remains_supported_without_aclose():
    class Stream:
        def __await__(self):
            raise AssertionError("must iterate, never await")

        async def __aiter__(self):
            yield "ok"

    def factory(*args, **kwargs):
        return Stream()

    if hasattr(inspect, "markcoroutinefunction"):
        factory = inspect.markcoroutinefunction(factory)
    owner = Owner()
    owner._send_request_stream_async = factory

    async def run():
        assert [x async for x in owner.ask_stream_async("q")] == ["ok"]
        items = [x async for x in owner.ask_stream_events_async("q")]
        assert items[0] == TextDelta("ok", 0)
        assert isinstance(items[-1], Completed)

    asyncio.run(run())


@pytest.mark.parametrize("early", [False, True])
def test_typed_bridge_closes_original_source_with_separate_iterator(early):
    class Wrapper:
        closed = 0

        async def __aiter__(self):
            yield "first"
            yield "second"

        async def aclose(self):
            self.closed += 1

    source = Wrapper()
    client = Owner()
    client._send_request_stream_async = lambda *_: source

    async def run():
        stream = client.ask_stream_events_async("q")
        assert await anext(stream) == TextDelta("first", 0)
        if not early:
            assert isinstance([x async for x in stream][-1], Completed)
        await stream.aclose()
        assert source.closed == 1

    asyncio.run(run())
