"""Validate streaming options before forwarding a prompt to an opaque adapter."""

import asyncio

import pytest

from ask_ai import AdvancedConfig, Error, Router
from tests.test_dispatch import Client, Owner


def collect(mode, asynchronous, client, **options):
    owner = Owner()
    if mode == "router":
        owner = Router([client])
    elif mode == "nested":
        options["providers"] = [Router([client])]
    else:
        options["providers"] = [client]
    method = "ask_stream_events" if mode == "events" else "ask_stream"
    if not asynchronous:
        return list(getattr(owner, method)("q", **options))

    async def run():
        return [item async for item in getattr(owner, method + "_async")("q", **options)]

    return asyncio.run(run())


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("mode", ["router", "fallback", "events", "nested"])
@pytest.mark.parametrize("options", [
    {"response_model": dict},
    {"config": AdvancedConfig(validation_retries=1)},
    {"output_type": "image"},
    {"output_type": "audio"},
])
def test_reserved_stream_options_stop_before_external_dispatch(mode, asynchronous, options):
    client = Client()
    if mode == "events":
        items = collect(mode, asynchronous, client, **options)
        assert len(items) == 1 and isinstance(items[0], Error)
        assert isinstance(items[0].error, NotImplementedError) and items[0].emitted_chunks == 0
    else:
        with pytest.raises(NotImplementedError, match="not supported for streaming"):
            collect(mode, asynchronous, client, **options)
    assert client.calls == 0


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("mode", ["router", "fallback", "events", "nested"])
def test_explicit_text_overrides_reach_external_adapter(mode, asynchronous):
    client = Client()
    items = collect(
        mode, asynchronous, client,
        config=AdvancedConfig(response_model=dict, validation_retries=1, output_type="audio"),
        response_model=None, validation_retries=0, output_type="text",
    )
    assert client.calls == 1
    assert (items[-1].response.text if mode == "events" else items[0]) == "ok"


@pytest.mark.parametrize("asynchronous", [False, True])
def test_inherited_schema_stops_before_external_factory_and_keeps_cleanup(asynchronous):
    closed, sent = [], []

    class Adapter(Client):
        def __init__(self):
            super().__init__()
            self.closed = closed

        def ask_stream(self, query, **options):
            sent.append(query)
            return super().ask_stream(query, **options)

        def ask_stream_async(self, query, **options):
            sent.append(query)
            return super().ask_stream_async(query, **options)

    owner = Owner(response_model=dict)

    async def run():
        await anext(owner.ask_stream_async("q", fallback=[Adapter]))

    with pytest.raises(NotImplementedError, match="not supported for streaming"):
        if asynchronous:
            asyncio.run(run())
        else:
            next(owner.ask_stream("q", fallback=[Adapter]))
    assert not sent and closed == ["async" if asynchronous else "sync"]


@pytest.mark.parametrize("asynchronous", [False, True])
def test_nonstreaming_router_still_forwards_schema(asynchronous):
    class Adapter(Client):
        def ask(self, query, **options):
            assert options["response_model"] is dict
            assert "_budget" not in options
            return super().ask(query, **options)

    client = Adapter()
    router = Router([client])
    if asynchronous:
        result = asyncio.run(router.ask_async("q", response_model=dict))
    else:
        result = router.ask("q", response_model=dict)
    assert client.calls == 1 and result.text == "ok"
