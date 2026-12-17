import asyncio
from contextlib import aclosing, closing

import pytest

from ask_ai import (
    Completed,
    Error,
    Observability,
    ProviderTimeoutError,
    Response,
    TextDelta,
    ToolCall,
    Usage,
    UsageUpdate,
)
from tests.test_observability import ObservableProvider

RATES = {"test-model": {"input": 1.0, "output": 2.0}}


class Events(ObservableProvider):
    def __init__(self, *items, failures=0):
        super().__init__(api_key="offline")
        self.items = items
        self.failures = failures
        self.calls = 0

    def _send_request_stream_events(self, messages, config):
        self.calls += 1
        if self.calls <= self.failures:
            raise ProviderTimeoutError("retry me")
        for item in self.items:
            if isinstance(item, Exception):
                raise item
            yield item

    async def _send_request_stream_events_async(self, messages, config):
        for event in self._send_request_stream_events(messages, config):
            yield event


@pytest.fixture(params=[False, True], ids=["sync", "async"])
def collect(request):
    def run(client, **kwargs):
        async def consume():
            return [e async for e in client.ask_stream_events_async("private query", **kwargs)]

        if request.param:
            return asyncio.run(consume())
        return list(client.ask_stream_events("private query", **kwargs))

    return run


def test_stream_reports_last_usage_and_retry_once_without_content(collect, monkeypatch):
    monkeypatch.setattr("ask_ai.base._retry_delay", lambda *_: 0)
    events = []
    usage = UsageUpdate(1000, 500)
    client = Events(
        ToolCall("private tool", {"private": True}),
        TextDelta("private reply", 0), UsageUpdate(1000, 200), usage,
        failures=1,
    ).use(Observability(events.append, RATES))
    result = collect(client, retry=1)
    final = result[-1]
    assert isinstance(final, Completed) and final.usage is usage
    assert final.response.text == "private reply"
    assert final.response.usage == Usage(1000, 500, 1500)
    meta = final.response.metadata
    assert meta.usage == final.response.usage
    assert (meta.provider, meta.model) == ("Events", "test-model")
    assert meta.estimated_cost == pytest.approx(0.002)
    assert meta.retry_count == 1 and meta.latency_ms >= 0
    assert client.calls == 2
    assert [(e["type"], e["metadata"]) for e in events] == [("completed", meta)]
    assert "private" not in repr(events)
    assert "response" not in events[0]


@pytest.mark.parametrize("first", [True, False])
def test_failed_typed_stream_reports_only_error_class(collect, first):
    hooks = []
    failure = ProviderTimeoutError("private reason")
    prefix = [] if first else [TextDelta("secret", 0)]
    client = Events(*prefix, failure).use(Observability(hooks.append))
    result = collect(client, retry=0)
    assert result == [*prefix, Error(failure, len(prefix))]
    assert [h["type"] for h in hooks] == ["failed"]
    assert hooks[0]["metadata"].failure_reason == "ProviderTimeoutError"
    assert "private" not in repr(hooks) and "secret" not in repr(hooks)


@pytest.mark.parametrize("failed", [False, True])
def test_adapter_terminal_event_is_final(collect, failed):
    events = []
    end = Error(ValueError("bad"), 1) if failed else Completed(Response("final"))
    client = Events(TextDelta("ok", 0), end, TextDelta("unreachable", 1))
    client.use(Observability(events.append))
    result = collect(client)
    assert result == [TextDelta("ok", 0), end]
    assert [e["type"] for e in events] == ["failed" if failed else "completed"]


@pytest.mark.parametrize("update", [None, UsageUpdate(input_tokens=5), UsageUpdate(total_tokens=42)])
def test_missing_stream_usage_stays_unknown(collect, update):
    items = [] if update is None else [update]
    final = collect(Events(*items).use(Observability(pricing=RATES)))[-1]
    assert final.usage == update
    expected = None if update is None else Usage(**vars(update))
    assert final.response.usage == expected
    assert final.response.metadata.usage == expected
    assert final.response.metadata.estimated_cost is None


def test_consumers_who_stop_early_do_not_emit_a_completion():
    events = []
    client = Events(TextDelta("one", 0)).use(Observability(events.append))
    with closing(client.ask_stream_events("q")) as stream:
        next(stream)

    async def run():
        async with aclosing(client.ask_stream_events_async("q")) as stream:
            await anext(stream)

    asyncio.run(run())
    assert not events


@pytest.mark.parametrize("rates", [
    {}, {"input": 1}, {"input": 1, "output": -1}, {"input": 1, "output": float("nan")},
    {"input": True, "output": 1}, {"input": 1, "output": "unavailable"},
])
def test_invalid_or_incomplete_prices_are_unknown(rates):
    observer = Observability(pricing={"model": rates})
    assert observer.cost("model", Usage(100, 500)) is None


def test_intentional_zero_rates_are_valid():
    observer = Observability(pricing={"model": {"input": 0, "output": 0}})
    assert observer.cost("model", Usage(100, 500)) == 0.0


def test_faulty_cost_extension_cannot_replay_a_paid_result(caplog):
    class Broken(Observability):
        def cost(self, model, usage):
            raise ProviderTimeoutError("private pricing service error")

    class Billed(ObservableProvider):
        calls = 0

        def _send_request(self, *args):
            self.calls += 1
            return Response("ok", usage=Usage(100, 30))

    first, backup = Billed(api_key="offline").use(Broken()), Billed(api_key="offline")
    response = first.ask("q", providers=[first, backup], retry=0)
    assert response.text == "ok"
    assert first.calls == 1 and backup.calls == 0
    assert response.metadata.estimated_cost is None
    assert "private pricing" not in caplog.text


def test_bad_usage_cannot_turn_a_completion_into_a_retry():
    partial = {"input_tokens": "unknown", "output_tokens": 5}
    assert Observability(pricing=RATES).cost("test-model", partial) is None


def test_failing_custom_emitter_preserves_primary_error_and_success(collect, caplog):
    class Broken(Observability):
        def emit(self, event):
            raise ProviderTimeoutError("private callback text")

    success = Events(TextDelta("ok", 0)).use(Broken())
    failure = ValueError("original failure")
    failed = Events(failure).use(Broken())
    assert collect(success)[-1].response.text == "ok"
    assert collect(failed) == [Error(failure, 0)]
    assert success.calls == failed.calls == 1
    assert "private callback" not in caplog.text


def test_interleaved_streams_keep_distinct_retry_counts(monkeypatch):
    monkeypatch.setattr("ask_ai.base._retry_delay", lambda *_: 0)
    client = Events(TextDelta("ok", 0), failures=1)
    first = client.ask_stream_events("a")
    second = client.ask_stream_events("b")
    assert next(first) == next(second) == TextDelta("ok", 0)
    assert next(first).response.metadata.retry_count == 1
    assert next(second).response.metadata.retry_count == 0
    assert client.calls == 3


@pytest.mark.parametrize("last, expected", [
    (UsageUpdate(input_tokens=0), Usage(input_tokens=0)),
    (UsageUpdate(total_tokens=11), Usage(total_tokens=11)),
    (UsageUpdate(-2, True, "private"), None),
])
def test_failed_stream_does_not_fill_or_leak_missing_counts(collect, last, expected):
    hooks = []
    error = Error(ValueError("private"), 0)
    client = Events(UsageUpdate(2, 3, 5), last, error).use(Observability(hooks.append))
    assert collect(client)[-1] is error
    assert len(hooks) == 1 and "private" not in repr(hooks)
    assert hooks[0]["metadata"].usage == expected
    assert hooks[0]["metadata"].estimated_cost is None
