"""Cross-provider dispatch must respect deadlines and ownership even for external adapters."""
import asyncio
import time
from contextlib import aclosing

import pytest

from ask_ai import Completed, Error, ProviderTimeoutError, ProviderUnavailableError, Response, Router, TextDelta
from ask_ai.base import BaseProvider


class Owner(BaseProvider):
    def _get_api_key_env_var(self):
        return "UNUSED"

    def _get_default_model(self):
        return "local"


class Client:
    def __init__(self):
        self.calls = 0
        self.closed = []
        self.stream_closed = False

    def close(self):
        self.closed.append("sync")

    async def aclose(self):
        self.closed.append("async")

    def ask(self, query, **options):
        self.calls += 1
        return Response(text="ok")

    async def ask_async(self, query, **options):
        return self.ask(query, **options)

    def ask_stream(self, query, **options):
        try:
            yield self.ask(query).text
        finally:
            self.stream_closed = True

    async def ask_stream_async(self, query, **options):
        try:
            yield self.ask(query).text
        finally:
            self.stream_closed = True

    def ask_stream_events(self, query, **options):
        try:
            result = self.ask(query)
            yield TextDelta(result.text, 0)
            yield Completed(result)
        finally:
            self.stream_closed = True

    async def ask_stream_events_async(self, query, **options):
        try:
            result = self.ask(query)
            yield TextDelta(result.text, 0)
            yield Completed(result)
        finally:
            self.stream_closed = True


METHODS = ("ask", "ask_async", "ask_stream", "ask_stream_async", "ask_stream_events", "ask_stream_events_async")


def dispatch(method, providers, *, stop=False):
    step = getattr(Owner(), method)
    result = step("question", providers=providers, retry=0)
    if method == "ask":
        return result.text
    if method == "ask_async":
        return asyncio.run(result).text
    if method.endswith("_async"):
        async def collect():
            try:
                if stop:
                    return [await anext(result)]
                return [item async for item in result]
            finally:
                await result.aclose()

        chunks = asyncio.run(collect())
    else:
        try:
            chunks = [next(result)] if stop else list(result)
        finally:
            result.close()
    if "events" in method:
        assert not any(isinstance(item, Error) for item in chunks)
        if not stop:
            assert isinstance(chunks[-1], Completed)
        return "".join(item.text for item in chunks if isinstance(item, TextDelta))
    return "".join(chunks)


@pytest.mark.parametrize("method", METHODS)
def test_fallback_closes_owned_clients_before_advancing_but_never_borrowed_clients(method):
    instances = []
    close_mode = "async" if method.endswith("_async") else "sync"

    class Owned(Client):
        def __init__(self):
            super().__init__()
            instances.append(self)

    class Failed(Owned):
        def ask(self, query, **options):
            raise ProviderUnavailableError("unavailable")

    class Succeeded(Owned):
        def ask(self, query, **options):
            assert instances[0].closed == [close_mode]
            return super().ask(query, **options)

    borrowed = Client()
    assert dispatch(method, [Failed, Succeeded]) == "ok"
    assert [client.closed for client in instances] == [[close_mode], [close_mode]]
    assert dispatch(method, [borrowed]) == "ok"
    assert borrowed.calls == 1
    assert not borrowed.closed


@pytest.mark.parametrize("method", METHODS[2:])
def test_stopping_early_closes_stream_before_owned_client(method):
    clients = []

    class Owned(Client):
        def __init__(self):
            super().__init__()
            clients.append(self)

        def close(self):
            self.closed.append(self.stream_closed)

        async def aclose(self):
            self.close()

    assert dispatch(method, [Owned], stop=True) == "ok"
    assert clients[0].closed == [True]


@pytest.mark.parametrize("method", METHODS)
def test_cleanup_failure_does_not_replay_a_successful_request(method, caplog):
    closed = []

    class BrokenClose(Client):
        def close(self):
            closed.append(True)
            raise ProviderUnavailableError("private cleanup data")

        async def aclose(self):
            self.close()

    backup = Client()
    assert dispatch(method, [BrokenClose, backup]) == "ok"
    assert closed == [True]
    assert backup.calls == 0
    assert "private cleanup data" not in caplog.text
    assert "ProviderUnavailableError" in caplog.text


@pytest.mark.parametrize("mode", ["request", "first", "second"])
def test_router_cancels_stalled_external_calls_without_dispatching_a_backup(mode):
    async def run():
        cancelled = asyncio.Event()
        backup = Client()

        class Stalled(Client):
            async def ask_async(self, query, **kwargs):
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()

            async def ask_stream_async(self, query, **kwargs):
                if mode == "second":
                    yield "partial"
                await self.ask_async(query)

        router = Router([Stalled(), backup])
        if mode == "request":
            call = router.ask_async("q", total_timeout=0.1)
        else:
            stream = router.ask_stream_async("q", total_timeout=0.1)
            if mode == "second":
                assert await anext(stream) == "partial"
            call = anext(stream)
        with pytest.raises(ProviderTimeoutError, match="deadline"):
            await asyncio.wait_for(call, timeout=2)
        assert cancelled.is_set()
        assert backup.calls == 0

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["router", "fallback"])
def test_explicit_close_reaches_a_retained_sync_iterator(mode):
    saved = []

    class Retained(Client):
        def ask_stream(self, query, **kwargs):
            saved.append(super().ask_stream(query))
            return saved[-1]

    client = Retained()
    if mode == "router":
        stream = Router([client]).ask_stream("hello")
    else:
        stream = Owner().ask_stream("hello", providers=[client])
    assert next(stream) == "ok"
    stream.close()
    assert client.stream_closed
    assert not client.closed


def test_external_stream_without_aclose_is_supported():
    class Bare:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    class Adapter:
        def ask_stream_async(self, query, **kwargs):
            return Bare()

    async def run():
        assert [x async for x in Router([Adapter()]).ask_stream_async("q")] == []

    asyncio.run(run())


def test_async_fallback_awaits_close_and_propagates_task_cancellation():
    async def run():
        started, closed = asyncio.Event(), asyncio.Event()

        class Slow:
            async def ask_async(self, query, **kwargs):
                started.set()
                await asyncio.Event().wait()

            async def close(self):
                closed.set()

        backup = Client()
        task = asyncio.create_task(Owner().ask_async("q", providers=[Slow, backup], total_timeout=30))
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert closed.is_set()
        assert backup.calls == 0

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["request", "stream"])
def test_async_provider_cannot_return_late_after_suppressing_cancellation(mode):
    class Late(Owner):
        async def _send_request_async(self, messages, config, output_type=None):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return Response("late")

        async def _send_request_stream_async(self, messages, config):
            yield (await self._send_request_async(messages, config)).text

    async def run():
        ai = Late()
        with pytest.raises(ProviderTimeoutError, match="deadline"):
            if mode == "request":
                await ai.ask_async("q", total_timeout=0.05)
            else:
                async with aclosing(ai.ask_stream_async("q", total_timeout=0.05)) as stream:
                    await anext(stream)

    asyncio.run(asyncio.wait_for(run(), timeout=2))


@pytest.mark.parametrize("asynchronous", [True, False])
def test_stream_cleanup_does_not_replace_primary_error_or_authorize_fallback(asynchronous):
    class Failure:
        def __iter__(self):
            return self

        def __aiter__(self):
            return self

        def __next__(self):
            raise ValueError("bad configuration")

        async def __anext__(self):
            return next(self)

        def close(self):
            raise ProviderUnavailableError("cleanup")

        async def aclose(self):
            self.close()

    class Primary:
        def ask_stream(self, query, **options):
            return Failure()

        ask_stream_async = ask_stream

    backup = Client()
    router = Router([Primary(), backup])
    with pytest.raises(ValueError, match="bad configuration"):
        if asynchronous:
            asyncio.run(anext(router.ask_stream_async("q")))
        else:
            list(router.ask_stream("q"))
    assert not backup.calls


@pytest.mark.parametrize("swallow", [False, True])
def test_coarse_timer_cannot_trigger_early_fallback_or_accept_late_result(monkeypatch, swallow):
    # asyncio may schedule a callback up to one monotonic clock tick early.
    async def run():
        from ask_ai import _dispatch

        tick = 0.05
        loop = asyncio.get_running_loop()
        call_at = loop.call_at
        monkeypatch.setattr(_dispatch, "_CLOCK_RESOLUTION", tick + _dispatch._CLOCK_RESOLUTION)

        def early(when, callback, *args, **kwargs):
            return call_at(when - tick, callback, *args, **kwargs)

        monkeypatch.setattr(loop, "call_at", early)

        class Slow(Client):
            async def ask_async(self, query, **kwargs):
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    if swallow:
                        return Response("late")
                    raise

        backup = Client()
        with pytest.raises(ProviderTimeoutError, match="deadline"):
            await Router([Slow(), backup]).ask_async("q", total_timeout=0.08)
        assert backup.calls == 0

    asyncio.run(asyncio.wait_for(run(), timeout=2))


def test_native_timeout_before_deadline_keeps_its_identity():
    from ask_ai._dispatch import await_before

    failure = asyncio.TimeoutError("local read timeout")

    async def fail():
        raise failure

    with pytest.raises(asyncio.TimeoutError) as exc:
        asyncio.run(await_before(fail, time.monotonic() + 30))
    assert exc.value is failure


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("kind", ["router", "missing", "internal"])
def test_typed_fallback_distinguishes_unsupported_streams_from_adapter_errors(asynchronous, kind):
    from ask_ai import StreamNotSupportedError

    nested, backup = Client(), Client()
    internal = AttributeError("adapter error")
    owned = []

    class Unsupported(Client):
        ask_stream_events = ask_stream_events_async = None

        def __init__(self):
            super().__init__()
            owned.append(self)

    class Broken(Client):
        def ask(self, query, **options):
            raise internal

    target = {"router": Router([nested]), "missing": Unsupported, "internal": Broken()}[kind]
    options = dict(providers=[target, backup], retry=1)

    async def collect():
        return [event async for event in Owner().ask_stream_events_async("private query", **options)]

    events = asyncio.run(collect()) if asynchronous else list(Owner().ask_stream_events("private query", **options))
    assert len(events) == 1 and isinstance(events[0], Error)
    assert events[0].emitted_chunks == nested.calls == backup.calls == 0
    if kind == "internal":
        assert events[0].error is internal
    else:
        assert isinstance(events[0].error, StreamNotSupportedError)
        assert "private" not in str(events[0].error)
    if kind == "missing":
        assert owned[0].closed == ["async" if asynchronous else "sync"]
    if kind == "router":
        assert dispatch("ask_stream_async" if asynchronous else "ask_stream", [target]) == "ok"
        assert nested.calls == 1
