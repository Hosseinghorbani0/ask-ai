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
