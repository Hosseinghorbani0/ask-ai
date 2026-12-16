"""The session queue spends the same time budget as generation."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import aclosing, closing
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from ask_ai import ProviderTimeoutError, Response
from tests.test_session import SessionProvider


class Probe(SessionProvider):
    def __init__(self):
        super().__init__(api_key="offline")
        self.sent = []

    def _send_request(self, messages, config, output_type=None):
        self.sent.append((messages[-1]["content"], config.extra["timeout"]))
        return Response("ok")

    def _send_request_stream(self, messages, config):
        yield self._send_request(messages, config).text

    async def _send_request_stream_async(self, messages, config):
        yield self._send_request(messages, config).text


@pytest.mark.parametrize("stream", [True, False])
def test_sync_turn_expires_behind_paused_stream(stream):
    provider = Probe()
    chat = provider.session(total_timeout=0.02)

    def queued():
        if stream:
            return list(chat.ask_stream("queued"))
        return chat.ask("queued")

    with ThreadPoolExecutor(max_workers=1) as executor:
        with closing(chat.ask_stream("held", total_timeout=None)) as held:
            assert next(held) == "ok"
            with pytest.raises(ProviderTimeoutError):
                executor.submit(queued).result(timeout=1)
        assert chat.messages == []
        assert executor.submit(chat.ask, "new", total_timeout=2).result(timeout=3).text == "ok"
    assert [query for query, _ in provider.sent] == ["held", "new"]


@pytest.mark.parametrize("stream", [True, False])
def test_async_turn_expires_behind_paused_stream(stream):
    provider = Probe()
    chat = provider.session()

    async def queued():
        if stream:
            return [chunk async for chunk in chat.ask_stream_async("queued", total_timeout=0.02)]
        return await chat.ask_async("queued", total_timeout=0.02)

    async def run():
        async with aclosing(chat.ask_stream_async("held")) as held:
            assert await anext(held) == "ok"
            with pytest.raises(ProviderTimeoutError):
                await asyncio.wait_for(queued(), timeout=1)
        assert chat.messages == []
        assert (await asyncio.wait_for(chat.ask_async("new"), timeout=2)).text == "ok"

    asyncio.run(run())
    assert [query for query, _ in provider.sent] == ["held", "new"]


@pytest.mark.parametrize("session", [True, False])
@pytest.mark.parametrize("mode", ["ask", "ask_async", "ask_stream", "ask_stream_async"])
def test_setup_does_not_restart_deadline(monkeypatch, mode, session):
    now = 100.0
    clock = SimpleNamespace(monotonic=lambda: now, perf_counter=lambda: now)
    for module in ("base", "session", "_budget", "_dispatch"):
        monkeypatch.setattr(f"ask_ai.{module}.time", clock)

    class SlowSetup(Probe):
        def _prepare_messages(self, query, config):
            nonlocal now
            now += 7
            return super()._prepare_messages(query, config)

    provider = SlowSetup()
    chat = provider.session() if session else provider

    async def run():
        request = getattr(chat, mode)("hello", total_timeout=10)
        if "stream" in mode:
            return [item async for item in request] if mode.endswith("_async") else list(request)
        return await request if mode.endswith("_async") else request

    asyncio.run(run())
    assert provider.sent == [("hello", 3)]


def test_task_cancelled_in_queue_does_not_steal_or_release_another_turn():
    provider = Probe()
    chat = provider.session()

    async def run():
        async with aclosing(chat.ask_stream_async("held")) as held:
            assert await anext(held) == "ok"
            queued = asyncio.create_task(chat.ask_async("cancel", total_timeout=3))
            await asyncio.sleep(0)
            queued.cancel()
            with pytest.raises(asyncio.CancelledError):
                await queued
            assert chat._async_lock.locked()
        assert (await asyncio.wait_for(chat.ask_async("new"), timeout=2)).text == "ok"

    asyncio.run(run())
    assert [query for query, _ in provider.sent] == ["held", "new"]


@pytest.mark.parametrize("asynchronous", [False, True])
def test_lock_acquired_at_cutoff_is_released_without_dispatch(monkeypatch, asynchronous):
    provider = Probe()
    chat = provider.session()
    now = 100.0
    clock = SimpleNamespace(monotonic=lambda: now, perf_counter=lambda: now)
    for module in ("base", "session", "_budget", "_dispatch"):
        monkeypatch.setattr(f"ask_ai.{module}.time", clock)

    releases = []

    class LateLock:
        def acquire(self, timeout):
            nonlocal now
            assert timeout == 10
            now = 110.0
            return True

        def release(self):
            releases.append(True)

    class AsyncLateLock(LateLock):
        async def acquire(self):
            return super().acquire(10)

    with pytest.raises(ProviderTimeoutError):
        if asynchronous:
            chat._async_lock = AsyncLateLock()
            asyncio.run(chat.ask_async("late", total_timeout=10))
        else:
            chat._sync_lock = LateLock()
            chat.ask("late", total_timeout=10)
    assert releases == [True]
    assert not provider.sent
    assert chat.messages == []


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("valid", [False, True])
def test_late_local_validation_cannot_commit_history(monkeypatch, asynchronous, valid):
    now = 100.0
    clock = SimpleNamespace(monotonic=lambda: now, perf_counter=lambda: now)
    for module in ("base", "session", "_budget", "_dispatch"):
        monkeypatch.setattr(f"ask_ai.{module}.time", clock)

    @dataclass
    class SlowModel:
        value: int

        def __post_init__(self):
            nonlocal now
            now += 11
            if not valid:
                raise ValueError("invalid")

    class Structured(Probe):
        def _send_request(self, messages, config, output_type=None):
            super()._send_request(messages, config, output_type)
            return Response('{"value": 42}')

    provider = Structured()
    chat = provider.session(total_timeout=10, response_model=SlowModel)
    with pytest.raises(ProviderTimeoutError):
        if asynchronous:
            asyncio.run(chat.ask_async("late"))
        else:
            chat.ask("late")
    assert provider.sent == [("late", 10)]
    assert chat.messages == []
