"""A stream may return an iterator distinct from its wrapper or provider."""

import asyncio

import pytest

from ask_ai import Completed, Error, ProviderTimeoutError, ProviderUnavailableError, Router, TextDelta
from tests.test_dispatch import Client, Owner


@pytest.mark.parametrize("exit_mode", ["early", "complete", "read", "cancel", "timeout"])
@pytest.mark.parametrize("delegates", [False, True])
def test_typed_stream_finalizes_one_resource(exit_mode, delegates, caplog):
    closed = []
    original = ValueError("read")
    entered = []

    class Iterator:
        sent = False

        async def __anext__(self):
            if not self.sent:
                self.sent = True
                return "first"
            if exit_mode == "read":
                raise original
            if exit_mode == "cancel":
                raise asyncio.CancelledError
            if exit_mode == "timeout":
                await asyncio.Event().wait()
            raise StopAsyncIteration

        async def aclose(self):
            closed.append("iterator")
            raise ProviderUnavailableError("private close error")

    iterator = Iterator()

    class Wrapper:
        def __aiter__(self):
            entered.append(True)
            return iterator

    class Delegating(Wrapper):
        async def aclose(self):
            closed.append("wrapper")
            await iterator.aclose()

    owner = Owner()
    owner._send_request_stream_async = lambda *_: Delegating() if delegates else Wrapper()

    async def run():
        options = {"total_timeout": 0.5} if exit_mode == "timeout" else {}
        stream = owner.ask_stream_events_async("q", **options)
        assert await anext(stream) == TextDelta("first", 0)
        if exit_mode == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await anext(stream)
        elif exit_mode != "early":
            end = await asyncio.wait_for(anext(stream), 3)
            if exit_mode == "complete":
                assert isinstance(end, Completed) and end.response.text == "first"
            elif exit_mode == "read":
                assert isinstance(end, Error) and end.error is original
            else:
                assert isinstance(end, Error) and isinstance(end.error, ProviderTimeoutError)
        await stream.aclose()
        assert entered == [True]
        assert closed == (["wrapper", "iterator"] if delegates else ["iterator"])

    asyncio.run(run())
    assert "private close error" not in caplog.text


@pytest.mark.parametrize("mode", ["router", "fallback", "events", "direct", "typed", "session"])
@pytest.mark.parametrize("separate", [False, True])
def test_stream_does_not_own_borrowed_provider(mode, separate):
    item = TextDelta("first", 0) if mode == "events" else "first"

    class Cursor:
        async def __anext__(self):
            return item

    class Provider(Owner):
        closed = 0

        def __aiter__(self):
            return Cursor() if separate else self

        async def __anext__(self):
            return "first"

        def _send_request_stream_async(self, *args):
            return self

        async def aclose(self):
            self.closed += 1

    class External(Client):
        def __aiter__(self):
            return Cursor() if separate else self

        async def __anext__(self):
            return item

        def ask_stream_async(self, *args, **kwargs):
            return self

        ask_stream_events_async = ask_stream_async

    async def run():
        owner, client = Provider(), External()
        if mode == "router":
            stream = Router([client]).ask_stream_async("q")
        elif mode == "fallback":
            stream = owner.ask_stream_async("q", providers=[client])
        elif mode == "events":
            stream = owner.ask_stream_events_async("q", providers=[client])
        elif mode == "session":
            stream = owner.session().ask_stream_async("q")
        elif mode == "typed":
            stream = owner.ask_stream_events_async("q")
        else:
            stream = owner.ask_stream_async("q")
        expected = TextDelta("first", 0) if mode == "typed" else item
        assert await anext(stream) == expected
        await stream.aclose()
        assert not client.closed and not owner.closed

    asyncio.run(run())


def test_fallback_constructed_client_owns_its_own_iterator():
    instances = []

    class Owned(Client):
        def __init__(self):
            super().__init__()
            instances.append(self)

        def ask_stream_async(self, *args, **kwargs):
            return self

        def __aiter__(self):
            return self

        async def __anext__(self):
            return "first"

    async def consume():
        stream = Owner().ask_stream_async("q", providers=[Owned])
        assert await anext(stream) == "first"
        await stream.aclose()
        assert [client.closed for client in instances] == [["async"]]

    asyncio.run(consume())


@pytest.mark.parametrize("mode", ["direct", "events", "session", "worker", "worker_events"])
def test_sync_only_provider_can_be_its_own_iterator(mode):
    class Provider(Owner):
        closed = 0

        def _send_request_stream(self, *args):
            return self

        def __iter__(self):
            return self

        def __next__(self):
            return "first"

        def close(self):
            self.closed += 1

    provider = Provider()

    async def run():
        method = provider.ask_stream_async if mode == "worker" else provider.ask_stream_events_async
        stream = method("q")
        assert await anext(stream) == ("first" if mode == "worker" else TextDelta("first", 0))
        await stream.aclose()

    if mode.startswith("worker"):
        asyncio.run(run())
    else:
        client = provider.session() if mode == "session" else provider
        method = client.ask_stream_events if mode == "events" else client.ask_stream
        stream = method("q")
        assert next(stream) == (TextDelta("first", 0) if mode == "events" else "first")
        stream.close()
    assert not provider.closed


@pytest.mark.parametrize("mode", ["router", "fallback", "events", "owned"])
def test_sync_dispatch_leaves_client_lifetime_to_owner(mode):
    instances = []
    item = TextDelta("first", 0) if mode == "events" else "first"

    class External(Client):
        def __init__(self):
            super().__init__()
            instances.append(self)

        def __iter__(self):
            return self

        def __next__(self):
            return item

        def ask_stream(self, *args, **kwargs):
            return self

        ask_stream_events = ask_stream

    if mode == "router":
        stream = Router([External()]).ask_stream("q")
    elif mode == "events":
        stream = Owner().ask_stream_events("q", providers=[External()])
    else:
        stream = Owner().ask_stream("q", providers=[External if mode == "owned" else External()])
    assert next(stream) == item
    stream.close()
    assert [client.closed for client in instances] == ([["sync"]] if mode == "owned" else [[]])
