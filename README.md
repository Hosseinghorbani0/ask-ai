# AskAI · One Python API for multiple LLM providers

[![CI](https://github.com/Hosseinghorbani0/ask-ai/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Hosseinghorbani0/ask-ai/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/askai-python.svg)](https://pypi.org/project/askai-python/)
[![Python versions](https://img.shields.io/pypi/pyversions/askai-python.svg)](https://pypi.org/project/askai-python/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

AskAI is a typed Python SDK for OpenAI, Anthropic Claude, Google Gemini, Groq, Azure OpenAI, OpenRouter and OpenAI-compatible endpoints. The development branch also integrates DeepSeek, Together AI, Fireworks AI, Cerebras, NVIDIA NIM, SambaNova, Cloudflare Workers AI, Hugging Face Inference, Cohere, Bedrock, DeepInfra, xAI, Mistral AI and local Ollama. Switch providers without rewriting your streaming or validation code. Requests go directly to your chosen provider.

[Providers and API keys](#providers) · [Examples](examples/) · [CLI](#command-line-interface) · [Migration to 0.7.0](docs/RELEASE_0.7.0.md)

[English](README.md) · [العربية](docs/README_ar.md) · [فارسی](docs/README_fa.md) · [Español](docs/README_es.md) · [日本語](docs/README_ja.md) · [Русский](docs/README_ru.md) · [Türkçe](docs/README_tr.md) · [中文](docs/README_zh.md)

This branch includes [unreleased changes](CHANGELOG.md#unreleased) to provider discovery, SDK loading, fallback cleanup, async deadlines and typed stream metadata. For the published package, see the [0.7.0 documentation](https://github.com/Hosseinghorbani0/ask-ai/tree/v0.7.0).

## Quick start

Install the OpenAI integration on Python 3.10+ and set `OPENAI_API_KEY` in your environment.

```bash
python -m pip install "askai-python[openai]"
```

```python
from ask_ai import OpenAI

with OpenAI() as client:
    reply = client.ask("Explain a Python generator in one sentence.", max_attempts=1)
    print(reply.text)
```

This call allows one generation attempt and may incur charges.

**Switch to Groq** by installing `askai-python[groq]`, setting `GROQ_API_KEY` and replacing `OpenAI` with `Groq` in the import and constructor. Keep the same `client.ask(...)` and `reply.text` lines.

**Exploring without a key?** On the development branch, run `ask-ai --list-providers` to see supported CLI integrations and their installation extras. The [offline Python example](examples/capabilities.py) reads `OpenAI.declared_capabilities` without creating a client. Both work with the core package alone.

## What you can do

| Task | How AskAI handles it |
| --- | --- |
| [Try a second provider](#retries-fallback-and-routing) | Share one attempt limit and deadline across retries and fallback. |
| [Stream a reply](#streaming-and-asynchronous-use) | Read text chunks or events in synchronous and asynchronous code. |
| [Validate JSON](#structured-output) | Parse results into a dataclass or Pydantic model and handle validation errors. |
| [Track usage](#capabilities-and-observability) | Inspect token counts when the provider returns them. |
| [Generate media](#media-generation-and-secure-downloads) | Choose an image or speech model explicitly on supported providers. |

Requests accept text input. AskAI does not execute tools, accept vision input or persist conversation history across processes.

<details>
<summary>Full API guide</summary>

- [Requirements and installation](#requirements-and-installation)
- [Providers](#providers)
- [Public API](#public-api)
- [Request options](#request-options)
- [Retries, fallback, and routing](#retries-fallback-and-routing)
- [Structured output](#structured-output)
- [Streaming and asynchronous use](#streaming-and-asynchronous-use)
- [Media generation and secure downloads](#media-generation-and-secure-downloads)
- [Conversation sessions and client lifecycle](#conversation-sessions-and-client-lifecycle)
- [Capabilities and observability](#capabilities-and-observability)
- [Architecture](#architecture)
- [CLI](#command-line-interface)
- [Compatibility and troubleshooting](#compatibility-and-troubleshooting)
- [Contributing, support, and license](#contributing-support-and-license)

</details>

## Requirements and installation

- Python 3.10+ is required.
- The core has no required dependencies. Importing provider classes, running `ask-ai --help` and checking the version do not load vendor SDKs. Each client loads the SDK it needs when you construct it.

Install the base package:

```bash
python -m pip install askai-python
```

Install only the provider SDKs you need:

```bash
python -m pip install "askai-python[openai,groq]"   # OpenAI and Groq
python -m pip install "askai-python[openai]"       # OpenAI and compatible chat providers
python -m pip install "askai-python[anthropic]"
python -m pip install "askai-python[google]"
python -m pip install "askai-python[groq]"
python -m pip install "askai-python[structured]"   # Pydantic and jsonschema
python -m pip install "askai-python[media]"        # Pillow 13 (Python >=3.11)
python -m pip install "askai-python[httpx]"        # secure media downloads
python -m pip install "askai-python[all]"
```

Set credentials in your environment or pass `api_key=` when constructing a provider. Avoid hard-coding secrets in source code.

## Providers

| Provider | Import | Extra | Credential environment variable | Default model |
|---|---|---|---|---|
| OpenAI | `OpenAI` | `openai` | `OPENAI_API_KEY` | `gpt-5.4-mini` |
| Anthropic | `Anthropic` | `anthropic` | `ANTHROPIC_API_KEY` | `claude-sonnet-5-5` |
| Google Gen AI | `Google` | `google` | `GOOGLE_API_KEY` | `gemini-3.8-flash` |
| Groq | `Groq` | `groq` | `GROQ_API_KEY` | `openai/gpt-oss-120b` |
| Azure OpenAI | `Azure` | `openai` | `AZURE_OPENAI_API_KEY` | Deployment name required |
| OpenRouter | `OpenRouter` | `openai` | `OPENROUTER_API_KEY` | `openai/gpt-5.4-mini` |
| [DeepSeek](https://api-docs.deepseek.com/) | `DeepSeek` | `openai` | `DEEPSEEK_API_KEY` | Model ID required |
| [Together AI](https://docs.together.ai/docs/inference/openai-compatibility) | `Together` | `openai` | `TOGETHER_API_KEY` | Model ID required |
| [Fireworks AI](https://docs.fireworks.ai/api-reference/post-chatcompletions) | `Fireworks` | `openai` | `FIREWORKS_API_KEY` | Model ID required |
| [Cerebras](https://inference-docs.cerebras.ai/resources/openai) | `Cerebras` | `openai` | `CEREBRAS_API_KEY` | Model ID required |
| [NVIDIA NIM](https://docs.api.nvidia.com/nim/reference/llm-apis) | `NVIDIA` | `openai` | `NVIDIA_API_KEY` | Model ID required |
| [SambaNova](https://cloud.sambanova.ai/dashboard) | `SambaNova` | `openai` | `SAMBANOVA_API_KEY` | Model ID required |
| [Cloudflare Workers AI](https://developers.cloudflare.com/workers-ai/configuration/open-ai-compatibility/) | `Cloudflare` | `openai` | `CLOUDFLARE_API_KEY` | Model ID required |
| [Hugging Face Inference](https://huggingface.co/docs/inference-providers/tasks/chat-completion) | `HuggingFace` | `openai` | `HF_TOKEN` | Model ID required |
| [Cohere](https://docs.cohere.com/docs/compatibility-api) | `Cohere` | `openai` | `COHERE_API_KEY` | Model ID required |
| [Amazon Bedrock](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-chat-completions.html) | `Bedrock` | `openai` | `AWS_BEARER_TOKEN_BEDROCK` | Model ID required |
| [DeepInfra](https://docs.deepinfra.com/chat/overview) | `DeepInfra` | `openai` | `DEEPINFRA_API_TOKEN` | Model ID required |
| [xAI](https://docs.grok.com/developers/rest-api-reference/inference/chat-completions) | `XAI` | `openai` | `XAI_API_KEY` | Model ID required |
| [Mistral AI](https://docs.mistral.ai/inference/conversations/chat-completion#openai-compatibility) | `Mistral` | `openai` | `MISTRAL_API_KEY` | Model ID required |
| [Ollama](https://docs.ollama.com/api/openai-compatibility) | `Ollama` | `openai` | None (local server) | Installed model ID required |
| OpenAI-compatible | `OpenAICompatibleProvider` | `openai` | None (optional) | Required at construction |

Azure also requires `AZURE_OPENAI_ENDPOINT`; its deployment can be provided as `model=` or through `AZURE_OPENAI_DEPLOYMENT_NAME`. `AZURE_OPENAI_API_VERSION` defaults to `2024-10-21`. The compatible provider requires an absolute HTTP(S) `base_url` and a model; `api_key` may be omitted for local endpoints.

The new hosted integrations use their respective text-chat endpoints. Cloudflare also needs `CLOUDFLARE_ACCOUNT_ID` or `account_id=`. Use a Cloudflare token with Workers AI permission. Hugging Face Inference is a gateway and can route requests to upstream providers. Select an allowed upstream via the [provider-qualified model ID](https://huggingface.co/docs/inference-providers/providers) when routing matters. Bedrock requires `AWS_REGION`, `AWS_DEFAULT_REGION` or `region=` and an Amazon Bedrock API key. This adapter targets the documented `bedrock-mantle` Chat Completions path in that region. Check model and region availability with AWS. It covers bearer authentication and does not perform IAM SigV4 signing. The xAI adapter uses the stateless Chat Completions API that xAI labels legacy. The NVIDIA adapter uses the hosted API catalog. Self-hosted NIMs can use the generic compatible client. Choose an available provider model explicitly with `model=` in Python or `--model` in the CLI. Use a configured instance in Router or fallback lists for any provider that requires a model. They support synchronous and asynchronous text requests and streams, including typed text events, plus AskAI's local prompt-based structured validation on non-streaming requests. Mistral's compatibility endpoint is a vendor preview. Ollama sends requests to `127.0.0.1:11434` without inheriting environment proxy settings. Choose a local model installed on that server for offline use. For a remote Ollama server, configure the generic compatible client explicitly. Usage is reported only when supplied by the service. Media, tool execution and provider-native structured output are outside this integration scope. The HTTP contract has been exercised with synthetic responses and the OpenAI SDK.

`capabilities()` returns declared support for text, streaming, async streaming, structured output, tool calls, image generation, audio generation, and vision. These are provider declarations, not a guarantee that every model or account enables the feature. In particular, tool-call execution and vision input are not exposed as general request features.

## Public API

| Method | Result | Description |
|---|---|---|
| `provider.ask(query, **options)` | `Response` | Synchronous request |
| `await provider.ask_async(query, **options)` | `Response` | Native asynchronous request |
| `provider.ask_stream(query, **options)` | Iterator of strings | Synchronous text stream |
| `async for chunk in provider.ask_stream_async(query, **options)` | Async iterator of strings | Asynchronous text stream |
| `provider.ask_stream_events(query, **options)` | Iterator of event objects | Typed synchronous stream |
| `provider.ask_stream_events_async(query, **options)` | Async iterator of event objects | Typed asynchronous stream |

The `Response` provides `text`, unmodified `raw`, parsed `json`, `parsed`/`pydantic` when `response_model` was requested, optional `media`, `usage`, and `metadata`. `response.json` parses the response text; use `json=True` to request JSON-style output, or `response_model=...` when validation is required.

On the development branch both parsers reject duplicate object keys and numbers that would become non-finite floats. `response.json` raises `AskAIParsingError` and still accepts fenced JSON. Schema validation raises `StructuredValidationError` and still requires a bare JSON value. Use `response.raw` if your application needs a different decoding policy.

## Request options

Constructor defaults are updated by `provider.advanced(...)`, then by session defaults, then by the request. Each layer accepts `config=AdvancedConfig(...)`. Explicit keywords win within that layer. Use `response_model=None` to disable inherited structured validation or `output_type="text"` to override a media setting. Set `strict_options=True` to reject unknown option names.

| Option | Purpose |
|---|---|
| `temperature`, `max_tokens`, `top_p` | Common generation controls |
| `frequency_penalty`, `presence_penalty`, `stop` | Provider-supported sampling controls |
| `system_message` (aliases: `system`, `prompt`) | System instruction |
| `timeout` | Timeout for an individual provider call (default 30 seconds in provider clients) |
| `total_timeout` | Shared deadline across retries and fallback; sync is best-effort and cannot interrupt a blocking call |
| `retry` | Up to two additional network retries by default |
| `max_attempts` | Shared positive limit on generation attempts across all paths |
| `json=True` | Request JSON-formatted output and allow parsing via `response.json` |
| `response_model`, `validation_retries` | Parse and validate a supported structured model |
| `output_type`, `media_model` | Select image or audio generation and an explicit model or deployment |
| `clean`, `strip`, `code` | Apply text cleanup/extraction when reading `response.text` |
| `strict_options=True` | Raise on unknown options instead of warning |

Provider/model support for individual options varies. Unknown options warn by default; strict mode raises `ValueError`. The deprecated `safe_mode` option has no defined behavior. Unsupported output types raise rather than being silently ignored.

```python
from ask_ai import OpenAI

with OpenAI() as client:
    response = client.ask(
        "Explain how a cache works in three bullets.",
        max_tokens=250,
        system_message="Be concise and factual.",
        total_timeout=20,
    )
    print(response.text)
```

## Retries, fallback, and routing

Pass existing clients to reuse their connections and keep control of when they close. If you pass a provider class in `providers=[OpenAI, Groq]`, AskAI constructs and closes that client for its turn in the fallback chain. When stopping a stream early, use `contextlib.closing` or `contextlib.aclosing` on the stream so its resources are released immediately.

For transient failures, AskAI allows two network retries by default. Authentication and invalid requests stop immediately. The local backoff is capped at 30 seconds. A longer valid `Retry-After` takes priority. The development branch also reads `retry-after-ms` (milliseconds). If both headers are valid, the longer delay wins.

Set `total_timeout` to bound the whole call, including fallback and wait time. `timeout` limits an individual provider call. For cooperative async providers, `total_timeout` cancels an outstanding call or a stalled stream read, including through `Router`. The deadline covers the entire stream and does not restart after each chunk. Cleanup can take additional time. A synchronous call or blocking worker thread cannot be interrupted by AskAI. Late results are discarded. Before an async schema resend, validation retry or provider switch, the development branch gives pending cancellation a chance to stop the next request. Cancellation does not guarantee that the remote provider stops generation or billing.

`max_attempts=1` allows only one generation dispatch. A schema resend, validation retry, provider switch or network retry consumes another slot. Without a cap, normal text allows `1 + retry` dispatches, or `len(providers) + retry` with fallback. Structured output adds one slot for a possible schema resend plus `validation_retries`. A provider may reject a request locally after a slot is reserved.

```python
from ask_ai import Groq, OpenAI

with OpenAI() as primary, Groq() as backup:
    response = primary.ask(
        "Explain how a cache works.",
        providers=[primary, backup],
        retry=0,
        max_attempts=2,
        total_timeout=20,
    )
    print(response.text)
```

Install `askai-python[openai,groq]` and configure both API keys for these examples. The example above allows one attempt per provider. A retryable failure before output begins can send the same prompt to Groq, so choose providers that may receive your data. Router disables network retries within each selected provider. Its default budget is the number of providers. A request can lower the router cap.

```python
from ask_ai import Groq, OpenAI, Router

with OpenAI() as primary, Groq() as backup:
    router = Router([primary, backup], max_attempts=2)
    print(router.ask("Explain how a cache works.").text)
```

Retries and fallbacks can incur additional requests and provider charges, but the shared budget prevents their counts from multiplying. Set a small retry count and a total deadline for cost- and latency-sensitive work. A stream is not retried after chunks have already been yielded.

## Structured output

Install `askai-python[openai,structured]` for the example below. Use `response_model` with supported Pydantic models, dataclasses, `TypedDict`, or JSON Schema definitions. The request returns a regular `Response`; access the validated result through `.parsed`:

```python
from pydantic import BaseModel
from ask_ai import OpenAI

class Summary(BaseModel):
    title: str
    points: list[str]

with OpenAI() as client:
    response = client.ask(
        "Summarize the water cycle.",
        response_model=Summary,
        validation_retries=1,
    )
    print(response.parsed.title)
```

On the development branch, an explicit provider refusal, content block or tool-only response raises `StructuredValidationError` when you use `response_model`. AskAI stops without sending that response back for correction or trying another provider. Ordinary invalid JSON still follows `validation_retries`.

AskAI validates structured responses locally. An explicit HTTP 400 or 422 rejection of native structured output can trigger one resend using the schema in the prompt, when the attempt budget permits. Ambiguous errors, unrelated parameters and unsupported schema keywords do not authorize this downgrade. Use `max_attempts=1` to prevent a resend. All streaming methods reject `response_model` and `validation_retries` before dispatch. Fixed tuples and optional fields whose omission differs from null use prompt-based schemas. External JSON Schema references are rejected.

## Streaming and asynchronous use

```python
from ask_ai import OpenAI

with OpenAI() as client:
    for chunk in client.ask_stream("Write a short greeting."):
        print(chunk, end="", flush=True)
```

Async methods use provider async clients:

```python
import asyncio
from ask_ai import OpenAI

async def main():
    async with OpenAI() as client:
        response = await client.ask_async("Give me a concise definition of an API.")
        print(response.text)
        async for chunk in client.ask_stream_async("Define an API in five words."):
            print(chunk, end="", flush=True)

asyncio.run(main())
```

On the development branch, failures during AskAI's explicit stream cleanup for OpenAI-compatible, Groq and Google clients or during Anthropic stream context exit produce a warning with the resource and exception types. They do not trigger a new request. Errors raised inside SDK reads still follow the usual retry rules.

For sync-only custom providers, AskAI runs the iterator in a worker thread when you stream asynchronously. On the development branch, an exception from the iterator's `close()` produces a warning without triggering a retry. Cancellation still propagates. If a provider blocks inside a read, the thread can stay alive until that read returns. Configure a timeout on the provider itself.

If a custom provider returns itself as its iterator, the development branch leaves client cleanup to the client owner. For per-request cleanup, return a separate iterator with `close()` or `aclose()`. Text streams close the iterator. The default async event adapter first checks the returned wrapper for cleanup because it may already close the iterator. It uses the iterator only if the wrapper has no cleanup method.

Custom async stream methods must return an async iterable directly. Use `yield` in `async def` or a regular function that returns an async iterator. AskAI never awaits a stream factory result to start a generation. A native coroutine method without `yield` triggers a `TypeError` before it is called on the development branch.

For typed stream fallback, pass event-capable providers directly, for example `client.ask_stream_events("Hello", providers=[primary, backup])`. `Router` currently supports plain text streams only. On the development branch, selecting a fallback without the required event method yields an `Error` containing `StreamNotSupportedError` and stops the chain.

Typed stream events include `TextDelta`, `UsageUpdate`, `Completed`, and `Error`. `ToolCall` is exported as an event type, but current provider adapters do not emit tool-call events. Use `ask_stream_events` or `ask_stream_events_async` when event objects are preferable to text chunks. Catch cancellation and provider exceptions in the calling application as appropriate.

### Checking why a response ended

On the development branch, use `response.finish_reason` after `ask` or `ask_async`. Typed streams expose the same field on `event.response` when you receive `Completed`. The value is the provider's original string. A token limit may appear as `length`, `max_tokens` or `MAX_TOKENS`. A missing reason stays `None`, even if the SDK ended without raising an error.

Azure filter annotations can arrive separately from text. AskAI skips annotation-only chunks without emitting empty text. Check `Completed.response.finish_reason` for `content_filter` if your application needs to distinguish a filtered response from a normal stop. Earlier text may already have been delivered.

```python
from ask_ai import Completed, Error, OpenAI

with OpenAI() as client:
    for event in client.ask_stream_events("Explain a solar eclipse in one sentence."):
        if isinstance(event, Error):
            raise event.error
        if isinstance(event, Completed):
            reason = event.response.finish_reason
            if reason == "stop":
                print(event.response.text)
            else:
                print("Review the response before using it.", reason)
```

`Completed` reports the end of iteration. A provider can return partial text, or an SDK can stop reading without reporting a reason. Check the reason and validate content before relying on it. AskAI does not repeat a request just because the reason is missing or indicates a token limit.

## Media generation and secure downloads

Text requests never execute media tools. For OpenAI and Azure, pass both `output_type="image"` or `"audio"` and `media_model` with a supported model or deployment. OpenRouter supports explicit image models. Its default text model cannot generate images. Model availability depends on the account and endpoint. Vision input is unsupported. Set `IMAGE_MODEL` to an image model available to your account before running this example.

```python
import os
from ask_ai import OpenAI

with OpenAI() as client:
    result = client.ask(
        "A botanical sketch", output_type="image",
        media_model=os.environ["IMAGE_MODEL"], max_attempts=1,
    )
    if result.media is not None:
        image_bytes = result.media.bytes
```

The CLI requires `--output-type`, `--media-model` and `--output` together. It refuses to overwrite an existing file. Pillow-based helpers require Python 3.11 or later. On 3.10, `[all]` omits Pillow and raw media bytes remain available.

On the development branch, `ImageObject.dimensions` can read PNG, GIF, BMP, JPEG and WebP headers without Pillow. It returns `(None, None)` if dimensions are unavailable. `AudioObject.duration_seconds` measures WAV frames, including sub-centisecond clips, and returns `None` when the duration is unknown. Header metadata alone cannot prove that every pixel or sample will decode.

In Python, `result.media.save(path)` can overwrite the supplied path. To require a new file, open it with `"xb"` and pass the binary stream to `save`. AskAI flushes the stream and leaves it open for the caller. If a write fails, discard any partial output before using it.

On the development branch, downloads of generated images share the call's `total_timeout`. If generation uses 7 of 10 seconds, the download gets at most 3 seconds of remaining time. A blocking DNS lookup or socket read may finish late. Async cancellation signals the worker to stop at the next checkpoint. AskAI omits signed URLs from its HTTP download errors. Check your application's own HTTP logging before handling private links.

Secure media downloads require the optional `httpx` extra. By default, downloads require HTTPS, reject redirects and non-public DNS results, and enforce a 25 MiB limit and 30-second timeout. Replace the example URL and host below with an image URL and host you trust.

```python
from ask_ai import MediaPolicy, download_media

data = download_media(
    "https://example.com/image.png",
    MediaPolicy(
        max_bytes=10 * 1024 * 1024,
        allowed_mime_types={"image/png"},
        allowed_hosts={"example.com"},
    ),
)
```

Only set `allow_private=True` for trusted private-network URLs. A media policy does not make arbitrary provider-generated URLs safe to use elsewhere.

## Conversation sessions and client lifecycle

`provider.session()` creates an optional in-memory conversation:

```python
from ask_ai import OpenAI

with OpenAI() as client:
    session = client.session(max_messages=20)
    session.ask("My name is Ada.")
    print(session.ask("What is my name?").text)
```

AskAI keeps history in memory. `max_messages` counts individual messages and retains only complete user/assistant pairs. For example, `max_messages=20` keeps up to 10 turns. Use one session per conversation and avoid mixing synchronous and asynchronous requests concurrently on the same session.

On the development branch, `session.ask_async("Next", total_timeout=5)` spends those five seconds across the queue, message preparation, generation and local validation. The same rule applies to synchronous calls and streams. A stream starts its clock when iteration begins. If a queued turn expires, AskAI raises `ProviderTimeoutError` without sending the request or adding it to history. Close paused streams to release their turn.

On this branch, `session.clear()` removes stored messages immediately. Turns already running or waiting on a session lock can still return results to their callers, but cannot repopulate the cleared history. Clearing history does not cancel a provider request, erase remote data or retract earlier callbacks.

Providers support `close()`/`aclose()` and synchronous/asynchronous context managers. Close clients when finished, especially in long-running services. A cached async client is bound to the first event loop that uses it; use a provider instance per loop.

## Capabilities and observability

Use `provider.capabilities()` to inspect declared provider support. Attach an observability hook with `provider.use(Observability(...))` to receive request metadata such as provider, model, latency, retry count, and normalized token usage. Estimated cost is available only when pricing rates are supplied and usage is reported by the provider.

```python
from ask_ai import Observability, OpenAI

events = []
with OpenAI() as client:
    client.use(Observability(on_event=events.append))
    response = client.ask("Return one word.")
    print(response.metadata)
```

On this branch, `ask_stream_events` and `ask_stream_events_async` return a final `Completed` or `Error` after dispatch. Use `Completed.response.metadata` for timing, dispatched network retries, and normalized usage. The last provider usage update is a snapshot. Adding every update can overcount tokens. If a typed stream ends in an error, the `failed` observability event keeps only the last reported snapshot. Earlier values do not fill missing fields. That snapshot may describe only part of the generation. With no usage update, usage stays `None`.

```python
from ask_ai import Completed, Error, OpenAI, TextDelta

with OpenAI() as client:
    for event in client.ask_stream_events("Name a planet.", max_attempts=1):
        if isinstance(event, TextDelta):
            print(event.text, end="")
        elif isinstance(event, Completed):
            print(event.response.usage)
        elif isinstance(event, Error):
            raise event.error
```

For structured requests on the development branch, `metadata.usage` describes the final response. On a refusal or a validation failure, inspect the `failed` event's metadata. A missing count means unknown. Failed events have no cost estimate.

`metadata.prior_validation_usage` contains one entry for each earlier response rejected for local schema correction, oldest first. For example, if the first response used 12 tokens and the correction used 8, the tuple holds the 12-token record and `metadata.usage` holds the 8-token record. An entry can be `None` or have missing fields. The tuple excludes network retries, native schema rejections and other providers. It is empty on a first-pass success.

Pricing uses input and output rates per million tokens keyed by model. Both rates and both token counts are required. Unknown prices or counts leave `estimated_cost` as `None`. The estimate covers the reported generation only. It excludes prior attempts and any special provider pricing.

Typed stream hooks receive completion metadata or a failure category. They omit text, tool arguments and exception messages. Stopping early does not emit a completion. Direct text streams yield chunks without accumulating a response for telemetry. Ordinary calls and session completion hooks can include a full `response`. Log only the fields you need. Hook exceptions are isolated from the request path.

## Architecture

`ask_ai` provides a shared provider base, provider-specific SDK adapters, a common `Response`, optional `Router` and `ConversationSession`, and utilities for structured output and media security. Provider SDKs are imported optionally, so importing the package does not require installing every integration. The library does not proxy requests through its own service.

## Command-line interface

The `ask-ai` command is installed with the package. It supports the named providers in the table above. On this branch, inspect declared features and configuration variable names offline. This does not check credentials, SDK installation or model availability.

```bash
ask-ai --list-providers
ask-ai --list-providers --provider groq --json
ask-ai --list-providers --provider deepseek --json
```

After installing the matching provider extra and setting the environment variables, run a query. These requests can incur charges.

```bash
ask-ai --provider openai "Explain recursion in one sentence."
ask-ai --provider groq --stream "List three Python tips."
ask-ai --help
```

The CLI uses the selected provider's environment credentials. The generic OpenAI-compatible provider is available through the Python API, not the current CLI provider choices.

## Compatibility and troubleshooting

- **Python:** 3.10–3.13 are listed in package classifiers; the declared minimum is 3.10.
- **Typing:** the distribution includes `ask_ai/py.typed`.
- **Operating systems:** the package is pure Python; provider SDK support and network behavior depend on your platform and installed SDK.
- **No SDK installed:** install the matching provider extra, for example `askai-python[openai]`.
- **Missing credentials:** set the provider environment variable listed above, or pass `api_key=`.
- **Azure initialization fails:** set `AZURE_OPENAI_ENDPOINT`, API key, and a deployment name/model.
- **Unknown option warning:** check the spelling, or set `strict_options=True` to fail immediately.
- **Async loop error:** do not reuse an async provider client across event loops; construct one provider per loop.
- **Structured output invalid:** validate the model/schema and increase `validation_retries` only when another billed attempt is acceptable.
- **Live provider behavior:** mock-based tests do not guarantee that a live provider accepts a model or option. Real-provider checks are optional and may incur charges.

## Contributing, support, and license

[Report a bug](https://github.com/Hosseinghorbani0/ask-ai/issues/new?template=bug_report.yml) · [Request a feature](https://github.com/Hosseinghorbani0/ask-ai/issues/new?template=feature_request.yml) · [Contributing guide](CONTRIBUTING.md)

The [CI workflow](https://github.com/Hosseinghorbani0/ask-ai/actions/workflows/ci.yml) runs on Linux and Windows with Python 3.10–3.13. [SDK transport tests](tests/test_sdk_transport.py) use controlled HTTP responses. [Live checks](docs/SMOKE_TEST.md) are optional and can incur charges.

Review [CHANGELOG.md](CHANGELOG.md) for release history. Usage questions and bug reports should include a minimal reproducible example and omit API keys, personal data, and other secrets.

Licensed under the [MIT License](LICENSE). See the [PyPI project page](https://pypi.org/project/askai-python/) and [GitHub repository](https://github.com/Hosseinghorbani0/ask-ai) for releases and project updates.
