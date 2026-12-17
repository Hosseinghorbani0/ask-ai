"""Exercise the installed SDKs (including serialization and SSE parsing) without network I/O."""

import asyncio
import importlib
import json
import socket
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from ask_ai import (
    NVIDIA,
    XAI,
    Anthropic,
    AskAIConfigError,
    Azure,
    Bedrock,
    Cerebras,
    Cloudflare,
    Cohere,
    Completed,
    DeepInfra,
    DeepSeek,
    Fireworks,
    Google,
    Groq,
    HuggingFace,
    MediaTypeNotSupportedError,
    Mistral,
    Observability,
    Ollama,
    OpenAI,
    OpenAICompatibleProvider,
    OpenRouter,
    ProviderAuthError,
    ProviderError,
    ProviderUnavailableError,
    SambaNova,
    TextDelta,
    Together,
    UsageUpdate,
)

CLOUDFLARE_ACCOUNT = "0123456789abcdef" * 2
NAMED_CHAT = {
    DeepSeek: ("https://api.deepseek.com/chat/completions", "DEEPSEEK_API_KEY", False),
    Together: ("https://api.together.ai/v1/chat/completions", "TOGETHER_API_KEY", False),
    Fireworks: ("https://api.fireworks.ai/inference/v1/chat/completions", "FIREWORKS_API_KEY", True),
    Cerebras: ("https://api.cerebras.ai/v1/chat/completions", "CEREBRAS_API_KEY", False),
    NVIDIA: ("https://integrate.api.nvidia.com/v1/chat/completions", "NVIDIA_API_KEY", False),
    SambaNova: ("https://api.sambanova.ai/v1/chat/completions", "SAMBANOVA_API_KEY", False),
    Cloudflare: (
        f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT}/ai/v1/chat/completions",
        "CLOUDFLARE_API_KEY",
        False,
    ),
    HuggingFace: ("https://router.huggingface.co/v1/chat/completions", "HF_TOKEN", False),
    Cohere: ("https://api.cohere.ai/compatibility/v1/chat/completions", "COHERE_API_KEY", False),
    Bedrock: (
        "https://bedrock-mantle.us-east-1.api.aws/v1/chat/completions",
        "AWS_BEARER_TOKEN_BEDROCK",
        False,
    ),
    DeepInfra: ("https://api.deepinfra.com/v1/openai/chat/completions", "DEEPINFRA_API_TOKEN", False),
    XAI: ("https://api.x.ai/v1/chat/completions", "XAI_API_KEY", False),
    Mistral: ("https://api.mistral.ai/openai/v1/chat/completions", "MISTRAL_API_KEY", False),
}
PROVIDERS = [OpenAI, Azure, OpenRouter, OpenAICompatibleProvider, Groq, Anthropic, Google, *NAMED_CHAT, Ollama]


def client_for(kind, **kwargs):
    if kind is Ollama:
        return Ollama(model="fixture", **kwargs)
    if kind is Azure:
        kwargs.update(endpoint="https://azure.example.test", deployment_name="fixture")
    if kind is OpenAICompatibleProvider:
        kwargs.update(base_url="https://local.example.test/v1", model="fixture")
    if kind is Cloudflare:
        kwargs.setdefault("account_id", CLOUDFLARE_ACCOUNT)
    if kind is Bedrock:
        kwargs.setdefault("region", "us-east-1")
    if kind in NAMED_CHAT:
        # A test model beginning with an OpenAI prefix still uses max_tokens on these services.
        kwargs.setdefault("model", "synthetic/gpt-5-fixture")
    return kind(api_key="offline-test", **kwargs)


def sse(item):
    return f"data: {json.dumps(item)}\n\n".encode()


def payload(kind, streaming, content):
    if kind is Google:

        def google_chunk(value):
            return {
                "candidates": [{"content": {"role": "model", "parts": [{"text": value}]}}],
                "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 2, "totalTokenCount": 5},
            }

        if streaming:
            return [sse(google_chunk("A")), sse(google_chunk("B"))]
        return google_chunk(content)
    if kind is Anthropic:
        start = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "fixture",
            "usage": {"input_tokens": 3, "output_tokens": 2},
            "content": [],
        }
        if not streaming:
            return {**start, "content": [{"type": "text", "text": content}]}
        events = [
            {"type": "message_start", "message": start},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            *[{"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": s}} for s in "AB"],
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": 2},
            },
            {"type": "message_stop"},
        ]
        return [b"event: " + event["type"].encode() + b"\n" + sse(event) for event in events]
    usage = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
    base = {"id": "chatcmpl-1", "model": "fixture", "created": 1}
    if not streaming:
        return {
            **base,
            "object": "chat.completion",
            "usage": usage,
            "choices": [{"message": {"role": "assistant", "content": content}, "index": 0, "finish_reason": "stop"}],
        }
    chunk = {**base, "object": "chat.completion.chunk"}
    chunks = [{**chunk, "choices": [{"index": 0, "delta": {"content": s}}]} for s in "AB"]
    if kind is Groq:
        chunks[-1]["x_groq"] = {"usage": usage}
    elif kind is DeepSeek:
        chunks.append({**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": usage})
    else:
        chunks.append({**chunk, "choices": [], "usage": usage})
    return [sse(item) for item in chunks] + [b"data: [DONE]\n\n"]


@pytest.fixture
def wire(monkeypatch):
    # Real proxy settings must not affect an in-process MockTransport (in
    # particular older HTTPX versions do not understand socks5h).
    for variable in ("ALL_PROXY", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY"):
        monkeypatch.delenv(variable, raising=False)
        monkeypatch.delenv(variable.lower(), raising=False)
    state = SimpleNamespace(
        requests=[], targets=[], account_headers=[], replies=[], closed=0, block=False, content="AB", kind=OpenAI
    )

    original_connect = socket.socket.connect

    def reject_network(sock, address):
        # Windows implements asyncio's internal socketpair using loopback TCP.
        if isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
            return original_connect(sock, address)
        pytest.fail("Unexpected external network request")

    monkeypatch.setattr(socket.socket, "connect", reject_network)

    def install(http):
        class Body(http.SyncByteStream, http.AsyncByteStream):
            def __init__(self, frames):
                self.frames = frames

            def __iter__(self):
                yield from self.frames

            async def __aiter__(self):
                for i, part in enumerate(self.frames):
                    if i and state.block:
                        state.waiting.set()
                        await asyncio.Event().wait()
                    yield part

            def close(self):
                state.closed += 1
                if hasattr(state, "released"):
                    state.released.set()

            async def aclose(self):
                self.close()

        def handle(request):
            if request.method == "GET" and hasattr(state, "on_download"):
                state.on_download(request)
                return http.Response(200, headers={"Content-Type": "image/png"}, content=b"\x89PNG\r\n\x1a\n")
            state.targets.append((str(request.url), request.headers.get("authorization")))
            state.account_headers.append((request.headers.get("openai-organization"), request.headers.get("openai-project")))
            data = json.loads(request.content)
            state.requests.append((request.url.path, data))
            if state.replies:
                status, headers, body = state.replies.pop(0)
                if getattr(state, "on_reply", None) is not None:
                    state.on_reply(status)
                if isinstance(body, tuple):
                    return http.Response(status, headers=headers, stream=Body(body))
                if isinstance(body, bytes):
                    return http.Response(status, headers=headers, content=body)
                return http.Response(status, headers=headers, json=body)
            stream = data.get("stream") or "streamGenerateContent" in request.url.path
            result = payload(state.kind, stream, state.content)
            if stream:
                return http.Response(200, headers={"Content-Type": "text/event-stream"}, stream=Body(result))
            return http.Response(200, json=result)

        transport = http.MockTransport(handle)
        for cls in (http.Client, http.AsyncClient):
            monkeypatch.setattr(cls, "_transport_for_url", lambda self, url: transport)

    for module in ("httpx", "httpx2"):
        try:
            http = importlib.import_module(module)
        except ModuleNotFoundError:
            continue
        install(http)
    return state


@pytest.mark.parametrize("kind", PROVIDERS)
@pytest.mark.parametrize(
    "operation", ["ask", "ask_async", "ask_stream", "ask_stream_async", "ask_stream_events", "ask_stream_events_async"]
)
def test_sdk_contract(kind, operation, wire, monkeypatch):
    wire.kind = kind
    if kind in NAMED_CHAT or kind is Ollama:
        monkeypatch.setenv("OPENAI_ORG_ID", "unrelated-org")
        monkeypatch.setenv("OPENAI_PROJECT_ID", "unrelated-project")

    async def run():
        async with client_for(kind) as provider:
            method = getattr(provider, operation)
            result = method("hello", max_tokens=20, retry=0)
            if "stream" not in operation:
                answer = await result if operation.endswith("_async") else result
                assert answer.text == "AB"
                assert answer.metadata.usage.total_tokens == 5
            else:
                items = [x async for x in result] if operation.endswith("_async") else list(result)
                if "events" in operation:
                    assert isinstance(items[-1], Completed), items
                    assert items[-1].response.text == "AB"
                    assert items[-1].response.metadata.usage == items[-1].response.usage
                    assert items[-1].response.usage.total_tokens == 5
                    if kind is DeepSeek:
                        assert items[-1].response.finish_reason == "stop"
                    assert items[-1].response.metadata.retry_count == 0
                    assert [x.text for x in items if isinstance(x, TextDelta)] == ["A", "B"]
                    assert any(isinstance(x, UsageUpdate) and x.total_tokens == 5 for x in items)
                else:
                    assert items == ["A", "B"]

    asyncio.run(run())
    assert len(wire.requests) == 1
    path, data = wire.requests[0]
    assert "tools" not in data
    if kind is Groq:
        assert "stream_options" not in data
    if kind is Azure:
        assert "/deployments/fixture/" in path
    if kind in NAMED_CHAT:
        url, _, request_usage = NAMED_CHAT[kind]
        assert wire.targets == [(url, "Bearer offline-test")]
        if kind is XAI:
            assert data["max_completion_tokens"] == 20 and "max_tokens" not in data
        else:
            assert data["max_tokens"] == 20 and "max_completion_tokens" not in data
        expected = {"include_usage": True} if request_usage and "events" in operation else None
        assert data.get("stream_options") == expected
    if kind is Ollama:
        assert wire.targets == [("http://127.0.0.1:11434/v1/chat/completions", "Bearer ollama")]
        assert data.get("stream_options") == ({"include_usage": True} if "events" in operation else None)
    if kind in NAMED_CHAT or kind is Ollama:
        assert wire.account_headers == [(None, None)]


def test_existing_clients_keep_explicit_openai_account_headers(monkeypatch, wire):
    monkeypatch.setenv("OPENAI_ORG_ID", "existing-org")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "existing-project")
    with client_for(OpenAI) as native, client_for(OpenAICompatibleProvider) as generic:
        assert native.ask("hello", max_attempts=1).text == "AB"
        assert generic.ask("hello", max_attempts=1).text == "AB"
    assert wire.account_headers == [("existing-org", "existing-project")] * 2


def test_ollama_uses_loopback_transport_without_environment_proxy(monkeypatch, wire):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example.test:8080")
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://outside.example.test/v1")
    with pytest.raises(AskAIConfigError, match="local Ollama model"):
        Ollama()

    async def run():
        async with Ollama(model="fixture") as provider:
            assert provider.client._client.trust_env is False
            assert provider.async_client._client.trust_env is False
            assert provider.ask("hello", max_attempts=1).text == "AB"
            assert (await provider.ask_async("hello", max_attempts=1)).text == "AB"

    asyncio.run(run())
    assert wire.targets == [("http://127.0.0.1:11434/v1/chat/completions", "Bearer ollama")] * 2


@pytest.mark.parametrize("kind", NAMED_CHAT)
def test_named_chat_configuration_and_auth_failure(kind, monkeypatch, wire):
    url, credential, _ = NAMED_CHAT[kind]
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-key")
    if kind is Cloudflare:
        monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", CLOUDFLARE_ACCOUNT)
    if kind is Bedrock:
        monkeypatch.delenv("AWS_REGION", raising=False)
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv(credential, raising=False)
    with pytest.raises(AskAIConfigError, match=credential):
        kind(model="fixture")
    monkeypatch.setenv(credential, "provider-key")
    with pytest.raises(AskAIConfigError, match="model"):
        kind()
    with pytest.raises(AskAIConfigError, match=credential):
        kind(api_key=" ", model="fixture")
    with kind(model="fixture") as provider:
        with pytest.raises(MediaTypeNotSupportedError):
            provider.ask("hello", output_type="image")
        with pytest.raises(NotImplementedError, match="streaming"):
            next(provider.ask_stream("hello", response_model=Answer))
        assert not wire.requests
        wire.replies.append((401, {}, {"error": {"message": "unauthorized"}}))
        with pytest.raises(ProviderAuthError):
            provider.ask("hello", retry=3)
    assert wire.targets == [(url, "Bearer provider-key")]


@pytest.mark.parametrize("account_id", [None, "", "../account", "https://outside.example.test", "g" * 32])
def test_cloudflare_rejects_bad_account_ids(account_id, monkeypatch, wire):
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    with pytest.raises(AskAIConfigError, match="CLOUDFLARE_ACCOUNT_ID"):
        Cloudflare(api_key="fixture", model="fixture", account_id=account_id)
    assert not wire.requests


@pytest.mark.parametrize("region", [None, "", "us-east-1.example", "us-east-1/path"])
def test_bedrock_rejects_bad_regions(region, monkeypatch, wire):
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    with pytest.raises(AskAIConfigError, match="AWS_REGION"):
        Bedrock(api_key="fixture", model="fixture", region=region)
    assert not wire.requests


@pytest.mark.parametrize("kind", NAMED_CHAT)
@pytest.mark.parametrize("limit", [1, 2])
def test_named_chat_fallback_preserves_budget_and_selected_hosts(kind, limit, wire):
    url, _, _ = NAMED_CHAT[kind]
    wire.replies.append((503, {}, {"error": {"message": "busy"}}))
    wire.kind = kind
    with client_for(kind) as primary, client_for(OpenAI) as backup:
        kwargs = dict(providers=[primary, backup], max_attempts=limit, retry=0, total_timeout=5)
        if limit == 1:
            with pytest.raises(ProviderError, match="All fallback providers failed") as failure:
                primary.ask("hello", **kwargs)
            assert isinstance(failure.value.__cause__, ProviderUnavailableError)
        else:
            assert primary.ask("hello", **kwargs).text == "AB"
    assert len(wire.targets) == limit
    assert wire.targets[0] == (url, "Bearer offline-test")
    if limit == 2:
        assert wire.targets[1] == ("https://api.openai.com/v1/chat/completions", "Bearer offline-test")


@pytest.mark.parametrize("kind", [Groq, Google, *NAMED_CHAT, Ollama])
@pytest.mark.parametrize("events", [False, True])
@pytest.mark.parametrize("cancel", [False, True])
def test_sdk_incremental_cleanup(kind, events, cancel, wire):
    wire.kind, wire.block = kind, True

    async def run():
        wire.waiting, wire.released = asyncio.Event(), asyncio.Event()
        async with client_for(kind) as ai:
            method = ai.ask_stream_events_async if events else ai.ask_stream_async
            stream = method("hello", retry=0)
            chunk = await asyncio.wait_for(anext(stream), 3)
            assert chunk == (TextDelta("A", 0) if events else "A")
            if cancel:

                async def drain():
                    async for _ in stream:
                        pass

                task = asyncio.create_task(drain())
                await asyncio.wait_for(wire.waiting.wait(), 3)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            await stream.aclose()
            await asyncio.wait_for(wire.released.wait(), 2)
            assert wire.closed == 1

    asyncio.run(run())
    assert len(wire.requests) == 1


@pytest.mark.parametrize("kind", [Azure, OpenRouter])
def test_actual_constructor_observability(kind, wire):
    seen = []
    with client_for(kind, persona="test").use(Observability(on_event=seen.append)) as ai:
        answer = ai.ask("hello")
        assert seen[0]["metadata"] == answer.metadata
        assert answer.metadata.model == ai.model
    assert wire.requests[0][1]["messages"][0]["content"] == "test"


@dataclass
class Answer:
    value: int


@pytest.mark.parametrize("kind", PROVIDERS)
def test_sdk_structured(kind, wire):
    wire.kind, wire.content = kind, '{"value":1}'
    with client_for(kind) as provider:
        answer = provider.ask("hello", response_model=Answer, retry=0)
        assert answer.parsed == Answer(1)
        assert len(wire.requests) == 1


@pytest.mark.parametrize("kind", [Groq, Google, *NAMED_CHAT, Ollama])
@pytest.mark.parametrize("events", [False, True])
def test_sdk_sync_early_close(kind, events, wire):
    wire.kind = kind
    with client_for(kind) as ai:
        method = ai.ask_stream_events if events else ai.ask_stream
        stream = method("hello", retry=0)
        assert next(stream) == (TextDelta("A", 0) if events else "A")
        stream.close()
        assert wire.closed == 1


@pytest.mark.parametrize("mode", ["direct", "session", "fallback", "router"])
@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("reason", ["schema", "validation", "network"])
def test_one_attempt_is_one_http_request(wire, monkeypatch, mode, asynchronous, reason):
    from ask_ai import ProviderError, Router, StructuredValidationError

    wire.content = "invalid"
    if reason != "validation":
        status = 400 if reason == "schema" else 503
        wire.replies.append((status, {}, {"error": {"message": "response_format is not supported"}}))

    async def run():
        async with client_for(OpenAI) as ai, client_for(Groq) as other:
            options = dict(max_attempts=1, retry=2, validation_retries=2, response_model=Answer)
            target = ai
            if mode == "session":
                target = ai.session()
            if mode == "fallback":
                options["providers"] = [ai, other]
            if mode == "router":
                target = Router([ai, other], max_attempts=2)
            with pytest.raises(StructuredValidationError if reason == "validation" else ProviderError):
                if asynchronous:
                    await target.ask_async("extract", **options)
                else:
                    target.ask("extract", **options)

    asyncio.run(run())
    assert len(wire.requests) == 1


@pytest.mark.parametrize("router", [False, True])
def test_schema_then_failure_cannot_replenish_budget(wire, router):
    from ask_ai import ProviderError, Router

    wire.replies = [
        (400, {}, {"error": {"message": "response_format is not supported"}}),
        (503, {}, {"error": {"message": "temporarily unavailable"}}),
    ]
    with client_for(OpenAI) as first, client_for(OpenAI) as second:
        options = dict(response_model=Answer, validation_retries=2, retry=0, max_attempts=2)
        with pytest.raises(ProviderError):
            if router:
                Router([first, second], max_attempts=2).ask("hello", **options)
            else:
                first.ask("hello", providers=[first, second], **options)
    assert len(wire.requests) == 2
    assert "response_format" in wire.requests[0][1]
    assert "response_format" not in wire.requests[1][1]


@pytest.mark.parametrize(
    "operation", ["ask", "ask_async", "ask_stream", "ask_stream_async", "ask_stream_events", "ask_stream_events_async"]
)
@pytest.mark.parametrize("status", [429, 503])
def test_sdk_retry_after(wire, monkeypatch, operation, status):
    delays = []

    async def record(delay):
        delays.append(delay)

    monkeypatch.setattr("ask_ai.base.time.sleep", delays.append)
    monkeypatch.setattr("ask_ai.base.asyncio.sleep", record)
    wire.replies.append((status, {"Retry-After": "12"}, {"error": {"message": "retry later"}}))

    async def run():
        async with client_for(OpenAI) as ai:
            result = getattr(ai, operation)("hello", retry=1)
            if "stream" in operation:
                items = [x async for x in result] if operation.endswith("_async") else list(result)
                assert items
            elif operation.endswith("_async"):
                await result

    asyncio.run(run())
    assert delays == [12]
    assert len(wire.requests) == 2


def test_config_precedence_and_round_trip(wire):
    from ask_ai import AdvancedConfig

    wire.content = '{"value":42}'
    config = AdvancedConfig(retry=0, response_model=Answer, system="constructor")
    assert AdvancedConfig.from_dict(config.to_dict()).extra == config.extra
    with client_for(OpenAI, response_model=Answer, system="constructor", max_tokens=1) as ai:
        ai.advanced(system="global", max_tokens=2, strict_options=True)
        assert ai.ask("hello").parsed == Answer(42)
        session = ai.session(prompt="session", max_tokens=3)
        assert session.ask("hello").parsed == Answer(42)
        assert session.ask("hello", system="request", max_tokens=4, response_model=None).response_model is None
        with pytest.raises(ValueError, match="Unknown option"):
            ai.ask("hello", max_tokes=3)
    for (_, data), source, limit in zip(wire.requests, ["global", "session", "request"], [2, 3, 4], strict=True):
        assert data["messages"][0]["content"].startswith(source)
        assert data.get("max_completion_tokens", data.get("max_tokens")) == limit


def test_streaming_rejects_structured_before_dispatch(wire):
    with client_for(OpenAI, response_model=Answer) as ai:
        for stream in [ai.ask_stream, ai.ask_stream_events, ai.session().ask_stream]:
            with pytest.raises(NotImplementedError, match="not supported"):
                list(stream("hello"))
    assert not wire.requests


def test_no_automatic_replay_on_redirect(wire):
    from ask_ai import ProviderError

    wire.replies.append((307, {"location": "https://api.openai.com/v1/replay"}, {}))
    with client_for(OpenAI) as ai, pytest.raises(ProviderError):
        ai.ask("hello", retry=0)
    assert len(wire.requests) == 1


@pytest.mark.parametrize("kind", [OpenAI, Azure, OpenRouter])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_explicit_media_model_base64(kind, asynchronous, wire):
    wire.replies.append((200, {}, {"created": 1, "data": [{"b64_json": "iVBORw0KGgo="}]}))

    async def run():
        async with client_for(kind) as ai:
            options = {"output_type": "image", "media_model": "image-fixture", "retry": 0}
            result = await ai.ask_async("draw", **options) if asynchronous else ai.ask("draw", **options)
            assert result.media.bytes == b"\x89PNG\r\n\x1a\n"
            assert result.metadata.model == "image-fixture"
            assert result.metadata.usage is None

    asyncio.run(run())
    assert len(wire.requests) == 1
    assert wire.requests[0][1]["model"] == "image-fixture"


@pytest.mark.parametrize("kind, output", [(OpenAI, "image"), (Azure, "audio"), (OpenRouter, "image")])
def test_no_implicit_media_model(kind, output, wire):
    with client_for(kind) as ai, pytest.raises(ValueError, match="media_model"):
        ai.ask("hello", output_type=output, retry=0)
    assert not wire.requests


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("tool", ["generate_image", "generate_speech"])
def test_unsolicited_tool_never_dispatches(asynchronous, tool, wire):
    body = payload(OpenAI, False, "text only")
    body["choices"][0]["message"]["tool_calls"] = [
        {"type": "function", "id": "id", "function": {"name": tool, "arguments": '{"text":"hi","prompt":"hi"}'}}
    ]
    wire.replies.append((200, {}, body))

    async def run():
        async with client_for(OpenAI) as ai:
            answer = await ai.ask_async("say hi", retry=0) if asynchronous else ai.ask("say hi", retry=0)
            assert answer.text == "text only"
            assert answer.media is None

    asyncio.run(run())
    assert len(wire.requests) == 1


def test_cli_keeps_existing_file(tmp_path, monkeypatch):
    from ask_ai import ImageObject, Response, cli

    class Local:
        def ask(self, *args, **kwargs):
            return Response("", media=ImageObject(b"\x89PNG\r\n\x1a\n"))

    monkeypatch.setattr(cli, "PROVIDER_MAP", {"openai": Local})
    monkeypatch.setattr("sys.argv", ["ask-ai", "hello"])
    monkeypatch.chdir(tmp_path)
    output = tmp_path / "output.png"
    output.write_bytes(b"my data")
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 1
    assert output.read_bytes() == b"my data"


@pytest.mark.parametrize("kind", [OpenAI, Azure, Groq, OpenRouter, Anthropic, Google])
def test_retry_hint_cannot_cross_deadline(kind, wire, monkeypatch):
    from ask_ai import ProviderTimeoutError

    wire.kind = kind
    delays = []
    # Advance the clock with the simulated sleeps, independent of host timer precision.
    monkeypatch.setattr("ask_ai.base.time.monotonic", lambda: 100.0 + sum(delays))
    monkeypatch.setattr("ask_ai.base.time.sleep", delays.append)
    wire.replies.append(
        (429, {"Retry-After": "120"}, {"error": {"message": "limited", "code": 429, "status": "RESOURCE_EXHAUSTED"}})
    )
    with client_for(kind) as ai, pytest.raises(ProviderTimeoutError) as caught:
        ai.ask("hello", retry=1, total_timeout=20)
    assert len(wire.requests) == 1
    assert delays == [20.0]
    assert str(caught.value.__cause__.retry_after) == "120"


def test_advanced_config_in_all_layers(wire):
    from ask_ai import AdvancedConfig, Router

    wire.content = '{"value":9}'
    settings = AdvancedConfig(system_message="defaults", response_model=Answer, max_attempts=1, retry=0)
    with client_for(OpenAI, config=settings, strict_options=True) as ai:
        assert ai.ask("hello").parsed == Answer(9)
        ai.advanced(config=AdvancedConfig(system="updated"))
        assert ai.ask("hello").parsed == Answer(9)
        session = ai.session(config=AdvancedConfig(prompt="session"))
        assert session.ask("hello").parsed == Answer(9)
        assert session.ask("hello", config=settings, system="inline").parsed == Answer(9)
        assert Router([ai]).ask("hello", config=settings).parsed == Answer(9)
    prompts = [data["messages"][0]["content"].splitlines()[0] for _, data in wire.requests]
    assert prompts == ["defaults", "updated", "session", "inline", "defaults"]
    assert settings.system_message == "defaults"


def test_nested_router_shares_parent_cap(wire):
    from ask_ai import ProviderError, Router

    wire.replies.append((503, {}, {"error": {"message": "offline"}}))
    with client_for(OpenAI) as ai, client_for(OpenAI) as other:
        with pytest.raises(ProviderError):
            ai.ask("hello", providers=[Router([ai, other])], max_attempts=1)
    assert len(wire.requests) == 1


@pytest.mark.parametrize("schema", [{"type": "invalid"}, {"$ref": "https://example.test/schema"}, object()])
def test_schema_configuration_error_never_dispatches(wire, schema):
    from ask_ai import StructuredValidationError

    with client_for(OpenAI) as ai, pytest.raises(StructuredValidationError):
        ai.ask("hello", response_model=schema, validation_retries=2)
    assert not wire.requests


@pytest.mark.parametrize("method", ["ask_stream", "ask_stream_events", "ask_stream_async", "ask_stream_events_async"])
def test_stream_one_request_limit(wire, method):
    from ask_ai import Error, ProviderRateLimitError

    wire.replies.append((429, {"Retry-After": "30"}, {"error": {"message": "limited"}}))

    async def run():
        async with client_for(OpenAI) as provider:
            stream = getattr(provider, method)("hi", max_attempts=1, retry=3)

            async def collect():
                return [x async for x in stream] if method.endswith("async") else list(stream)

            if "events" in method:
                items = await collect()
                assert len(items) == 1 and isinstance(items[0], Error)
                assert isinstance(items[0].error, ProviderRateLimitError)
            else:
                with pytest.raises(ProviderRateLimitError):
                    await collect()

    asyncio.run(run())
    assert len(wire.requests) == 1


@pytest.mark.parametrize("asynchronous", [False, True])
def test_explicit_speech_bytes(wire, asynchronous):
    wire.replies.append((200, {"Content-Type": "audio/mpeg"}, b"ID3\x04fixture"))

    async def run():
        async with client_for(OpenAI, output_type="audio", media_model="speech-fixture") as ai:
            reply = await ai.ask_async("speak") if asynchronous else ai.ask("speak")
            assert reply.media.bytes == b"ID3\x04fixture"
            assert reply.metadata.model == "speech-fixture"
            assert reply.metadata.usage is None

    asyncio.run(run())
    assert len(wire.requests) == 1
    assert wire.requests[0][0].endswith("/audio/speech")


def test_cli_explicit_media_exclusive_write(tmp_path, monkeypatch, wire):
    from ask_ai import cli

    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    output = tmp_path / "new.png"
    wire.replies.append((200, {}, {"created": 1, "data": [{"b64_json": "iVBORw0KGgo="}]}))
    monkeypatch.setattr(
        "sys.argv", ["ask-ai", "draw", "--output-type", "image", "--media-model", "fixture", "--output", str(output)]
    )
    cli.main()
    assert output.read_bytes() == b"\x89PNG\r\n\x1a\n"
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert len(wire.requests) == 1


def test_anthropic_multiple_content_blocks(wire):
    body = payload(Anthropic, False, "A")
    body["content"] = [
        {"type": "thinking", "thinking": "omit", "signature": "sig"},
        *body["content"],
        {"type": "text", "text": "B"},
    ]
    wire.replies.append((200, {}, body))
    with client_for(Anthropic) as provider:
        assert provider.ask("hello").text == "AB"


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("kind", [OpenAI, OpenRouter])
def test_download_timeout_never_replays_generation(kind, asynchronous, wire, monkeypatch):
    from ask_ai import MediaSecurityError

    def fail_download(*args):
        raise MediaSecurityError("media download timeout")

    async def fail_async(*args):
        fail_download()

    async def no_wait(*args):
        pass

    monkeypatch.setattr("ask_ai.providers.openai_provider._download_bytes", fail_download)
    monkeypatch.setattr("ask_ai.providers.openai_provider._download_bytes_async", fail_async)
    monkeypatch.setattr("ask_ai.base.time.sleep", lambda _: None)
    monkeypatch.setattr("ask_ai.base.asyncio.sleep", no_wait)
    wire.replies.extend([(200, {}, {"created": 1, "data": [{"url": "https://cdn.example.test/asset.png"}]})] * 2)

    async def run():
        async with client_for(kind) as ai, client_for(kind) as second:
            opts = dict(output_type="image", media_model="fixture", providers=[ai, second], retry=1)
            with pytest.raises(MediaSecurityError):
                if asynchronous:
                    await ai.ask_async("draw", **opts)
                else:
                    ai.ask("draw", **opts)

    asyncio.run(run())
    assert len(wire.requests) == 1


@pytest.mark.parametrize("asynchronous", [False, True])
def test_validation_schema_and_network_retry_share_one_cap(wire, monkeypatch, asynchronous):
    from ask_ai import StructuredValidationError

    async def no_wait(*args):
        pass

    monkeypatch.setattr("ask_ai.base.time.sleep", lambda _: None)
    monkeypatch.setattr("ask_ai.base.asyncio.sleep", no_wait)
    wire.replies.extend(
        [
            (503, {}, {"error": {"message": "busy"}}),
            (400, {}, {"error": {"message": "response_format not supported"}}),
        ]
    )
    wire.content = "invalid"

    async def run():
        async with client_for(OpenAI) as ai, client_for(Groq) as second:
            opts = dict(providers=[ai, second], retry=1, validation_retries=2, response_model=Answer, max_attempts=3)
            with pytest.raises(StructuredValidationError):
                if asynchronous:
                    await ai.ask_async("extract", **opts)
                else:
                    ai.ask("extract", **opts)

    asyncio.run(run())
    assert ["response_format" in body for _, body in wire.requests] == [True, True, False]


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("limit", [1, 2])
def test_router_streaming_failover_counts_and_closes(wire, asynchronous, limit):
    from ask_ai import ProviderError, Router

    wire.replies.append((503, {}, {"error": {"message": "busy"}}))

    async def run():
        async with client_for(OpenAI) as first, client_for(OpenAI) as second:
            router = Router([first, second], max_attempts=2)
            kwargs = dict(max_attempts=limit, retry=4, total_timeout=5)
            if asynchronous:
                stream = router.ask_stream_async("hi", **kwargs)
                if limit == 1:
                    with pytest.raises(ProviderError):
                        await anext(stream)
                else:
                    assert await anext(stream) == "A"
                    await stream.aclose()
            else:
                stream = router.ask_stream("hi", **kwargs)
                if limit == 1:
                    with pytest.raises(ProviderError):
                        next(stream)
                else:
                    assert next(stream) == "A"
                    stream.close()
            assert wire.closed == limit - 1

    asyncio.run(run())
    assert len(wire.requests) == limit


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("kind", [OpenAI, Azure, OpenRouter, Google, Groq, Anthropic])
def test_schema_fallback_success_over_http(wire, kind, asynchronous):
    wire.kind = kind
    wire.content = '{"value":5}'
    wire.replies.append((400, {}, {"error": {"message": "JSON schema not supported", "code": 400}}))

    async def run():
        async with client_for(kind) as provider:
            options = dict(response_model=Answer, retry=0, max_attempts=2, total_timeout=10)
            answer = await provider.ask_async("hi", **options) if asynchronous else provider.ask("hi", **options)
            assert answer.parsed == Answer(5)

    asyncio.run(run())
    assert len(wire.requests) == 2
    field = "response_format"
    bodies = [body for _, body in wire.requests]
    if kind is Google:
        field = "responseJsonSchema"
        bodies = [body["generationConfig"] for body in bodies]
    elif kind is Anthropic:
        field = "output_config"
    assert field in bodies[0] and field not in bodies[1]


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("kind", [OpenAI, Google, Groq, Anthropic])
@pytest.mark.parametrize("reason", [
    "Unsupported parameter: temperature. A JSON schema was supplied.",
    "Invalid JSON schema: unsupported keyword minLength.",
])
def test_invalid_request_cannot_downgrade_native_schema(wire, asynchronous, kind, reason):
    from ask_ai import ProviderError

    wire.kind = kind
    wire.content = '{"value":5}'
    wire.replies.append((400, {}, {"error": {"message": reason, "code": 400}}))

    async def run():
        async with client_for(kind) as provider:
            options = dict(response_model=Answer, retry=0, max_attempts=2)
            with pytest.raises(ProviderError):
                if asynchronous:
                    await provider.ask_async("hi", **options)
                else:
                    provider.ask("hi", **options)

    asyncio.run(run())
    assert len(wire.requests) == 1


@pytest.mark.parametrize("kind", PROVIDERS)
@pytest.mark.parametrize(
    "operation", ["ask", "ask_async", "ask_stream", "ask_stream_async", "ask_stream_events", "ask_stream_events_async"]
)
def test_millisecond_retry_hint_cannot_cross_total_deadline(kind, operation, wire, monkeypatch):
    from ask_ai import Error, ProviderTimeoutError

    wire.kind = kind
    wire.replies.append((429, {"retry-after-ms": "45000"}, {
        "error": {"message": "limited", "code": 429, "status": "RESOURCE_EXHAUSTED"},
    }))
    delays = []
    sleep = asyncio.sleep

    async def record(delay):
        if delay > 0:
            delays.append(delay)
        await sleep(0)

    async def run():
        async with client_for(kind) as ai:
            result = getattr(ai, operation)("hello", retry=1, total_timeout=10)
            if "stream" in operation:
                items = [x async for x in result] if operation.endswith("_async") else list(result)
                if "events" in operation:
                    assert len(items) == 1 and isinstance(items[0], Error)
                    raise items[0].error
            elif operation.endswith("_async"):
                await result

    monkeypatch.setattr("ask_ai.base.time.sleep", delays.append)
    monkeypatch.setattr("ask_ai.base.asyncio.sleep", record)
    with pytest.raises(ProviderTimeoutError):
        asyncio.run(run())
    assert len(wire.requests) == 1
    assert len(delays) == 1 and 0 < delays[0] <= 10


@pytest.mark.parametrize("kind", PROVIDERS)
@pytest.mark.parametrize("operation", ["ask_async", "ask_stream_async", "ask_stream_events_async"])
def test_cancellation_during_server_backoff_never_replays(kind, operation, wire, monkeypatch):
    wire.kind = kind
    wire.replies.append((429, {"Retry-After": "90"}, {
        "error": {"message": "limited", "code": 429, "status": "RESOURCE_EXHAUSTED"},
    }))
    sleep = asyncio.sleep

    async def run():
        entered, left = asyncio.Event(), asyncio.Event()

        async def wait(delay):
            if delay != 90:
                await sleep(delay)
                return
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                left.set()

        monkeypatch.setattr("ask_ai.base.asyncio.sleep", wait)
        async with client_for(kind) as ai, client_for(OpenAI) as backup:
            async def consume():
                result = getattr(ai, operation)("q", providers=[ai, backup], retry=1, total_timeout=180)
                if "stream" in operation:
                    return [item async for item in result]
                return await result

            task = asyncio.create_task(consume())
            try:
                await asyncio.wait_for(entered.wait(), 3)
            finally:
                task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert left.is_set()

    asyncio.run(run())
    assert len(wire.requests) == 1


@pytest.mark.parametrize("kind", [OpenAI, Azure, Anthropic, Google, Groq])
def test_cancel_on_native_schema_rejection_prevents_resend(kind, wire):
    wire.kind = kind
    wire.content = '{"value":1}'
    wire.replies.append((400, {}, {"error": {"message": "JSON schema not supported", "code": 400}}))

    async def run():
        async with client_for(kind) as ai:
            task = asyncio.create_task(ai.ask_async("q", response_model=Answer, retry=0, max_attempts=2))
            wire.on_reply = lambda _: task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())
    assert len(wire.requests) == 1


@pytest.mark.parametrize("mode", ["validation", "direct", "routed", "chunks", "routed_chunks", "events"])
def test_cancel_before_another_generation_does_not_reach_transport(mode, wire):
    from ask_ai import Router

    wire.content = '{"value":1}'
    if mode == "validation":
        wire.replies.append((200, {}, payload(OpenAI, False, "invalid")))
    else:
        wire.replies.append((503, {}, {"error": {"message": "unavailable"}}))

    async def run():
        async with client_for(OpenAI) as first, client_for(OpenAI) as second:
            async def request():
                target = first
                options = dict(retry=0, max_attempts=2)
                if mode == "validation":
                    options.update(response_model=Answer, validation_retries=1)
                elif mode.startswith("routed"):
                    target = Router([first, second])
                else:
                    options.update(providers=[first, second])
                if "chunks" in mode:
                    return [s async for s in target.ask_stream_async("q", **options)]
                if mode == "events":
                    return [e async for e in target.ask_stream_events_async("q", **options)]
                return await target.ask_async("q", **options)

            task = asyncio.create_task(request())
            wire.on_reply = lambda _: task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())
    assert len(wire.requests) == 1


@pytest.mark.parametrize("kind", [OpenAI, Azure, OpenRouter])
@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("elapsed, timeout, expected", [(7, 30, 3), (7, 2, 2), (10, 30, None)])
def test_generated_asset_uses_only_remaining_time(kind, asynchronous, elapsed, timeout, expected, wire, monkeypatch):
    from ask_ai import ProviderTimeoutError

    now = 100.0
    clock = SimpleNamespace(
        monotonic=lambda: now, perf_counter=lambda: now, sleep=lambda _: pytest.fail("unexpected retry")
    )
    for module in ("base", "_dispatch", "_budget"):
        monkeypatch.setattr(f"ask_ai.{module}.time", clock)

    def after_generation(status):
        nonlocal now
        now += elapsed

    downloads = []

    def download(request):
        downloads.append(request.extensions["timeout"]["read"])

    wire.on_reply = after_generation
    wire.on_download = download
    wire.replies.append((200, {}, {"created": 1, "data": [{"url": "https://cdn.example.test/asset.png"}]}))
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )

    async def run():
        async with client_for(kind) as ai, client_for(kind) as backup:
            opts = dict(
                output_type="image",
                media_model="fixture",
                providers=[ai, backup],
                retry=1,
                timeout=timeout,
                total_timeout=10,
            )
            return await ai.ask_async("draw", **opts) if asynchronous else ai.ask("draw", **opts)

    if expected is None:
        with pytest.raises(ProviderTimeoutError):
            asyncio.run(run())
        assert not downloads
    else:
        assert asyncio.run(run()).media.format == "png"
        assert downloads == [expected]
    assert len(wire.requests) == 1


@pytest.mark.parametrize("kind", [OpenAI, Azure, OpenRouter])
def test_cancel_before_generated_asset_download(kind, wire, monkeypatch):
    downloads = []

    async def download(url, timeout):
        downloads.append(timeout)
        return b"\x89PNG\r\n\x1a\n"

    wire.replies.append((200, {}, {"created": 1, "data": [{"url": "https://cdn.example.test/asset.png"}]}))
    monkeypatch.setattr("ask_ai.providers.openai_provider._download_bytes_async", download)

    async def run():
        async with client_for(kind) as ai:
            task = asyncio.create_task(ai.ask_async("draw", output_type="image", media_model="fixture"))
            wire.on_reply = lambda _: task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())
    assert not downloads
    assert len(wire.requests) == 1
