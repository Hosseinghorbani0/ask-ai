"""Transport retry diagnostics must be bounded and specific to one request."""

import asyncio
import gc
import weakref
from contextvars import Context, copy_context
from dataclasses import dataclass

import pytest

from ask_ai import Observability, Response
from ask_ai.exceptions import ProviderTimeoutError
from tests.test_observability import ObservableProvider


class RetryProvider(ObservableProvider):
    calls = 0

    def _send_request(self, messages, config, output_type=None):
        self.calls += 1
        if self.calls == 1:
            raise ProviderTimeoutError("retry")
        return super()._send_request(messages, config, output_type)

    async def _send_request_async(self, *args):
        return self._send_request(*args)


def test_short_lived_providers_leave_bounded_context_state(monkeypatch):
    monkeypatch.setattr("ask_ai.base._retry_delay", lambda *_: 0)

    def run():
        references = []
        for _ in range(128):
            client = RetryProvider(api_key="offline")
            assert client.ask("hello").metadata.retry_count == 1
            references.append(weakref.ref(client))
        del client
        gc.collect()
        assert all(ref() is None for ref in references)
        return len(copy_context())

    assert Context().run(run) <= 1


def test_diagnostics_preserve_independent_contexts_and_clients():
    a, b = ObservableProvider(api_key="a"), ObservableProvider(api_key="b")
    a._retry_count = 1
    b._retry_count = 2
    other = copy_context()
    a._retry_count = 0
    assert other.run(lambda: (a._retry_count, b._retry_count)) == (1, 2)
    assert (a._retry_count, b._retry_count) == (0, 2)
    assert Context().run(lambda: b._retry_count) == 0


@pytest.mark.parametrize("use_async", [False, True])
def test_timeout_during_backoff_does_not_count_an_unsent_retry(use_async, monkeypatch):
    monkeypatch.setattr("ask_ai.base._retry_delay", lambda *_: 30)
    async def no_sleep(_):
        pass

    monkeypatch.setattr("ask_ai.base.time.sleep", lambda *_: None)
    monkeypatch.setattr("ask_ai.base.asyncio.sleep", no_sleep)
    events = []
    client = RetryProvider(api_key="offline").use(Observability(on_event=events.append))
    with pytest.raises(ProviderTimeoutError):
        if use_async:
            asyncio.run(client.ask_async("hello", total_timeout=10))
        else:
            client.ask("hello", total_timeout=10)
    assert client.calls == 1
    assert [e["metadata"].retry_count for e in events] == [0]


def test_nested_request_does_not_change_outer_failure_count(monkeypatch):
    monkeypatch.setattr("ask_ai.base._retry_delay", lambda *_: 0)
    events = []

    class Nested(RetryProvider):
        def _send_request(self, messages, config, output_type=None):
            if self.calls == 1:
                self.calls += 1
                self.ask("unrelated request")
                raise ValueError("outer failure")
            return super()._send_request(messages, config, output_type)

    client = Nested(api_key="offline").use(Observability(on_event=events.append))
    with pytest.raises(ValueError, match="outer failure"):
        client.ask("outer")
    assert [(e["type"], e["metadata"].retry_count) for e in events] == [
        ("completed", 0), ("failed", 1)
    ]


@pytest.mark.parametrize("use_async", [True, False])
def test_transport_retries_accumulate_across_validation_rounds(use_async, monkeypatch):
    monkeypatch.setattr("ask_ai.base._retry_delay", lambda *_: 0)

    @dataclass
    class Result:
        ok: bool

    class Structured(RetryProvider):
        def _send_request(self, messages, config, output_type=None):
            self.calls += 1
            if self.calls in (1, 3):
                raise ProviderTimeoutError("retry")
            return Response("{}" if self.calls == 2 else '{"ok": true}')

    client = Structured(api_key="offline")
    options = dict(response_model=Result, validation_retries=1, retry=1, max_attempts=4)
    if use_async:
        response = asyncio.run(client.ask_async("extract", **options))
    else:
        response = client.ask("extract", **options)
    assert response.parsed == Result(True)
    assert client.calls == 4
    assert response.metadata.retry_count == 2


@pytest.mark.parametrize("mode", ["direct", "routed", "chunks", "routed_chunks", "events"])
def test_cancel_at_provider_boundary_skips_backup(mode):
    from ask_ai import Router

    calls = []

    class ImmediateFailure(ObservableProvider):
        async def _send_request_async(self, *args):
            calls.append(self)
            asyncio.current_task().cancel()
            raise ProviderTimeoutError("offline")

        async def _send_request_stream_async(self, *args):
            yield await self._send_request_async(*args)

    async def run():
        first, backup = ImmediateFailure(api_key="a"), ImmediateFailure(api_key="b")
        options = dict(retry=0)
        target = first
        if mode.startswith("routed"):
            target = Router([first, backup])
        else:
            options.update(providers=[first, backup])

        async def request():
            if "chunks" in mode:
                return [item async for item in target.ask_stream_async("q", **options)]
            if mode == "events":
                return [item async for item in target.ask_stream_events_async("q", **options)]
            return await target.ask_async("q", **options)

        with pytest.raises(asyncio.CancelledError):
            await asyncio.create_task(request())
        assert calls == [first]

    asyncio.run(run())


@pytest.mark.parametrize(
    "seconds, milliseconds, expected",
    [
        ("4", "12500", 12.5),
        ("16", "12500", 16.0),
        ("not a time", "12500", 12.5),
        ("16", "invalid", 16.0),
        ("16", "-2000", 16.0),
        ("nan", "inf", 2.0),
        ("Sun, 06 Nov 1994 08:49:37 GMT", "12500", 12.5),
    ],
)
def test_retry_hints_respect_longest_valid_delay(monkeypatch, seconds, milliseconds, expected):
    from ask_ai.base import _retry_delay
    from ask_ai.exceptions import map_provider_exception

    monkeypatch.setattr("ask_ai.base.random.uniform", lambda *_: 0)
    error = ProviderTimeoutError()
    error.headers = {"ReTry-AfteR": seconds, "Retry-After-MS": milliseconds, "X-Other": "private"}
    assert _retry_delay(error, 1) == expected

    sdk_error = RuntimeError("timeout")
    sdk_error.headers = error.headers
    mapped = map_provider_exception(sdk_error, "test")
    assert _retry_delay(mapped, 1) == expected
    assert not hasattr(mapped, "headers")


def test_unrepresentable_millisecond_wait_stops_before_sleep():
    from ask_ai.base import _retry_delay

    error = ProviderTimeoutError()
    error.retry_after_ms = "1e30"
    with pytest.raises(ProviderTimeoutError, match="supported wait"):
        _retry_delay(error, 1)


@pytest.mark.parametrize("route", ["direct", "fallback", "router"])
def test_clock_rounding_never_extends_timeout_or_backoff(route, monkeypatch):
    from types import SimpleNamespace

    from ask_ai import Router

    # Crossing 256 on one clock tick makes (now + 10) - now exceed 10.
    waits = []
    timeouts = []
    clock = SimpleNamespace(monotonic=lambda: 246.004, perf_counter=lambda: 0.0, sleep=waits.append)
    for module in ("base", "_dispatch", "_budget", "router"):
        monkeypatch.setattr(f"ask_ai.{module}.time", clock)

    class Probe(ObservableProvider):
        def _send_request(self, messages, config, output_type=None):
            timeouts.append(config.extra["timeout"])
            if route == "direct":
                error = ProviderTimeoutError("retry")
                error.retry_after_ms = "45000"
                raise error
            return Response("ok")

    client = Probe(api_key="offline")
    if route == "direct":
        with pytest.raises(ProviderTimeoutError):
            client.ask("q", retry=1, total_timeout=10)
        assert len(waits) == 1 and 9.999 < waits[0] <= 10
    elif route == "fallback":
        client.ask("q", providers=[client], total_timeout=10)
    else:
        Router([client]).ask("q", total_timeout=10)
    assert len(timeouts) == 1 and 9.999 < timeouts[0] <= 10
