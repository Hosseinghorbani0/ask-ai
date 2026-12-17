"""Synthetic SDK streams with an independent, retryable failure at close."""

import asyncio
from types import SimpleNamespace

import pytest

from ask_ai import Completed, Error, Google, Groq, OpenAI, ProviderInvalidRequestError, ProviderUnavailableError
from tests.test_sdk_transport import client_for
from tests.test_sdk_transport import wire as wire


@pytest.mark.parametrize("kind", [OpenAI, Groq, Google])
@pytest.mark.parametrize("events", [False, True])
@pytest.mark.parametrize("scenario", ["read", "success", "async-read", "async-success", "async-cancel"])
def test_explicit_sdk_close_cannot_replace_result_or_authorize_replay(kind, events, scenario, wire, monkeypatch, caplog):
    asynchronous = scenario.startswith("async-")
    original = ProviderInvalidRequestError("invalid")
    opened, closed = [], []
    monkeypatch.setattr("ask_ai.base._retry_delay", lambda *_: 0)

    class Source:
        def __iter__(self):
            if scenario.endswith("read"):
                raise original
            if scenario.endswith("cancel"):
                raise asyncio.CancelledError
            delta = SimpleNamespace(content="ok")
            yield SimpleNamespace(text="ok", choices=[SimpleNamespace(delta=delta)])

        async def __aiter__(self):
            for chunk in self:
                yield chunk

        def close(self):
            closed.append(self)
            raise ProviderUnavailableError("private cleanup data")

        async def aclose(self):
            self.close()

    def create(*args, **kwargs):
        opened.append(Source())
        return opened[-1]

    async def create_async(*args, **kwargs):
        return create()

    async def run():
        async with client_for(kind) as client:
            if kind is Google:
                sdk = client.client.aio if asynchronous else client.client
                monkeypatch.setattr(type(sdk.models), "generate_content_stream", create_async if asynchronous else create)
            else:
                sdk = client.async_client if asynchronous else client.client
                monkeypatch.setattr(sdk.chat.completions, "create", create_async if asynchronous else create)

            async def collect():
                if asynchronous:
                    method = client.ask_stream_events_async if events else client.ask_stream_async
                    return [item async for item in method("offline", retry=1)]
                method = client.ask_stream_events if events else client.ask_stream
                return list(method("offline", retry=1))

            if scenario.endswith("cancel"):
                with pytest.raises(asyncio.CancelledError):
                    await collect()
            elif scenario.endswith("read"):
                if events:
                    assert await collect() == [Error(original, 0)]
                else:
                    with pytest.raises(ProviderInvalidRequestError) as error:
                        await collect()
                    assert error.value is original
            else:
                result = await collect()
                if events:
                    assert isinstance(result[-1], Completed)
                    assert result[-1].response.text == "ok"
                else:
                    assert result == ["ok"]

    asyncio.run(run())
    assert len(opened) == 1 and closed == opened
    assert "private cleanup data" not in caplog.text
    assert not wire.requests


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("wrapped", [False, True])
def test_google_early_close_after_second_chunk_closes_source_once(wire, monkeypatch, wrapped, asynchronous):
    class Chunks:
        closed = 0

        def __iter__(self):
            return self

        def __next__(self):
            return SimpleNamespace(text="ok")

        def __aiter__(self):
            return self

        async def __anext__(self):
            return next(self)

        def close(self):
            self.closed += 1

        async def aclose(self):
            self.close()

    chunks = Chunks()

    class Wrapper:
        def __iter__(self):
            return chunks

        def __aiter__(self):
            return chunks

    source = Wrapper() if wrapped else chunks

    async def run():
        async with client_for(Google) as client:
            sdk = client.client.aio if asynchronous else client.client
            monkeypatch.setattr(type(sdk.models), "generate_content_stream", lambda *a, **kw: source)
            if asynchronous:
                stream = client.ask_stream_async("offline")
                assert await anext(stream) == await anext(stream) == "ok"
                await stream.aclose()
            else:
                stream = client.ask_stream("offline")
                assert next(stream) == next(stream) == "ok"
                stream.close()

    asyncio.run(run())
    assert chunks.closed == 1
    assert not wire.requests
