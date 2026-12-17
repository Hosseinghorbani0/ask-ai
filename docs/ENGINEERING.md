# AskAI engineering notes

This is the handoff between development sessions. Start by checking the current branch, CI, open issues, recent changes and the last entry below. Update this file when a decision, measurement or unresolved risk affects the next change. Keep user data, credentials and live prompts out of it.

## 2026-12-16 · Starting point

At [7c079fe](https://github.com/Hosseinghorbani0/ask-ai/tree/7c079fe0f31f0adca916b8f49399382de4864510), the latest published version was 0.7.0. The public issue history is small. [Issue 2](https://github.com/Hosseinghorbani0/ask-ai/issues/2) specifically asked for asynchronous calls, which are now supported. There were no open issues or pull requests at review time. Treat the priorities below as engineering hypotheses. We lack evidence about user retention and production traffic.

**Product decision.** Optimize for Python applications that need a small in-process client, optional vendor dependencies and predictable behavior when the first provider fails. Keep selection explicit. A second provider can receive the same input and each additional generation can incur charges. Preserve direct provider access and typed events. Avoid introducing a gateway, background telemetry or a new orchestration dependency without a demonstrated use case.

**What informed the choice**

- [LiteLLM router](https://github.com/BerriAI/litellm/blob/aef0aeeaafe3c8c18d08cf1aa4aef465b2893c53/litellm/router.py) separates the interface from deployment policy. Its [package initializer](https://github.com/BerriAI/litellm/blob/aef0aeeaafe3c8c18d08cf1aa4aef465b2893c53/litellm/__init__.py) also handles lazy exports. AskAI can keep ordinary class imports and defer just the SDK imports.
- [Pydantic AI fallback](https://github.com/pydantic/pydantic-ai/blob/6e2387547f9c478ea4f796399e025f48d63bc655/pydantic_ai_slim/pydantic_ai/models/fallback.py) and [its tests](https://github.com/pydantic/pydantic-ai/blob/6e2387547f9c478ea4f796399e025f48d63bc655/tests/models/test_fallback.py) distinguish opening a stream from delivering its first event. This is an important boundary for retry safety. [A LiteLLM report on stream replay](https://github.com/BerriAI/litellm/issues/42955) illustrates why repeated output matters. These are design references, not a benchmark of other projects.

### Optional SDK imports

Previously, importing one provider loaded every installed provider SDK. This also made the CLI and unrelated providers depend on import-time behavior of other libraries. Keep the public classes eagerly available and use ordinary local imports when an adapter needs a client. Missing or broken installations produce a provider-specific installation hint with the import exception chained.

Run `python scripts/benchmark_import.py --runs 7` from the checkout. Pass `--root PATH` to measure a different checkout with the same interpreter. It times the first `from ask_ai import OpenAI` in each new Python process after interpreter startup. It excludes client construction, generation and network I/O. Filesystem caches are not flushed.

| Same Linux host, CPython 3.13.5 | Median of 7 runs | Additional modules | Vendor SDKs loaded |
| --- | ---: | ---: | ---: |
| 7c079fe | 1,618 ms | 4,653 | 4 |
| Deferred vendor imports | 55 ms | 127 | 0 |

Installed packages were openai 3.71.0, anthropic 2.21.0, google-genai 3.10.0 and groq 1.7.0. The first construction still pays the selected SDK's import cost. The regression check is structural in [test_optional_sdks.py](../tests/test_optional_sdks.py) because wall-clock thresholds would be machine-dependent.

### Dispatch deadlines and resource ownership

In a local asyncio probe, an external adapter that slept for 150 ms exceeded a 20 ms router deadline. Both a regular call and a first stream read waited for the full 150 ms before raising. With [shared dispatch helpers](../ask_ai/_dispatch.py) both raised after about 21 ms on this host. Regression tests use blocked operations and cancellation signals instead of a machine-specific latency threshold.

- Enforce one monotonic deadline before and after each read, including retries and nested routing. Use [asyncio.timeout](https://docs.python.org/3/library/asyncio-task.html#asyncio.timeout) on Python 3.11+ and [wait_for](https://docs.python.org/3.10/library/asyncio-task.html#asyncio.wait_for) on 3.10. A post-check rejects results returned by an adapter that suppressed cancellation. A thread doing synchronous I/O can still outlive its caller.
- Borrow supplied instances. Close provider instances constructed from classes and finalize their streams first. Keep cleanup exceptions out of the retry decision and log only the resource and exception types. Caller cancellation still propagates.
- [Dispatch tests](../tests/test_dispatch.py) cover ordinary calls, early exit, cleanup failures and blocked async adapters. Real providers may continue billing after a local cancellation.

The cold-start work also addresses a [recurring developer concern](https://github.com/BerriAI/litellm/issues/7605). We have not measured competitor performance or production throughput.

### Deadlines on coarse clocks and retry accounting

The first Linux run passed, but three Windows 3.11 tests caught raw timeouts and accepted late results. [Asyncio callbacks can run one clock tick early](https://docs.python.org/3/library/asyncio-eventloop.html#asyncio.loop.call_at). Pad only the cancellation timer by one clock resolution. The absolute acceptance deadline remains unchanged. Tests simulate both propagated and suppressed cancellation on a coarse clock.

A single process issuing 1,000 calls on short-lived offline providers added 1,000 keys to `copy_context()` at 2550b5e, even after garbage collection. After the change it added zero. This was retention of [context variables](https://docs.python.org/3/library/contextvars.html#contextvars.ContextVar), not evidence that entire clients or prompts were retained.

Each request budget now counts transport retries at dispatch. A backoff interrupted before dispatch adds zero. Schema fallback and validation consume attempts separately. A nested request must never overwrite a parent request's metadata. The private last-call diagnostic uses a single context variable with weak keys and copy-on-write isolation. See [retry regression tests](../tests/test_retry_accounting.py).

### Consumer type contracts

The old CI target checked one adapter. Running mypy 2.4.1 across the package after the dispatch work reported 53 errors in 11 files, including newly introduced closeable iterator annotations. Checking unannotated function bodies exposed two more. The [contributor command](../CONTRIBUTING.md#run-the-checks) now covers all 27 modules and [consumer examples](../tests/typing_contracts.py). Keep those examples independent of vendor credentials. The SDK exports `StreamEvent` so narrowing `Completed` exposes a `Response`, and the provider type survives context management and `use()`.

This is a regression check, not complete static coverage. Provider SDKs are optional, external imports may lack types, and extension points still use `Any`.

### Typed stream observations

The SDK now reuses request metadata for typed streams. Only the last usage snapshot is used. [OpenAI's streaming reference](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) describes why an interrupted stream may lack a final usage report. Following [OpenTelemetry's separation between metrics and content](https://opentelemetry.io/blog/2026/genai-observability/), new stream hooks receive metadata without response contents or tool arguments. No exporter or dependency is installed. Legacy response callbacks retain their existing response field.

[Regression cases](../tests/test_stream_observability.py) include an observer whose cost calculation raises a provider timeout. Before isolation, a successful response could be replayed on a second provider. Pricing for a reported generation is an estimate. It excludes unreported attempts, discounts, cache pricing and media. Direct text streams stay incremental and do not retain full output for telemetry.

### Offline provider discovery

The old capabilities example needed a vendor package and created an HTTP client with a placeholder key. A frozen `declared_capabilities` value now describes each built-in integration before construction. The instance method still supports custom overrides. The CLI lists only selectable integrations and prints variable names, not environment contents. It intentionally makes no inference about the account or installed SDK. The generic compatible adapter remains Python-only.

With the same import probe as above, the development checkout after this change measured 47.7 ms median, 128 additional modules and no vendor imports. A core-only subprocess verifies both the CLI and absent optional dependencies. The local 3.13.5 run passed 735 tests with 86% statement coverage. The only warning was the existing `safe_mode` deprecation.

### Clearing a session with work in flight

A blocked offline call followed by `session.clear()` restored two messages when the response arrived. Five [session regressions](../tests/test_session.py) reproduced this across callbacks, queued async calls, paused streams and a blocking sync call. Each turn now captures a generation before waiting on its per-mode lock. A short history lock makes snapshots, clears and conditional pair insertion atomic. Never hold the history lock across I/O, a callback, an await or a yield. Clearing history does not cancel generation. A coroutine or generator first run after the clear begins a new turn.

### Schema negotiation

The old text matcher paired any mention of schema with any unsupported option. A mocked HTTP rejection of temperature or a schema keyword caused a second generation without the native schema. Tests now exercise both failures across four SDK families in sync and async modes. Prefer the provider's explicit error parameter and inner error message. Decline ambiguous downgrades. Retain the existing positive rejection cases, local validation and shared dispatch budget.

A separate [nested fallback probe](../tests/test_schema_negotiation.py) verified that the failed provider sees its own invalid output for validation feedback and the next receives only the original request. This was already correct and is now regression tested.

### JSON integrity and final verification

The default Python decoder [keeps the last value for repeated keys](https://docs.python.org/3/library/json.html#repeated-names). [RFC 8259 section 4](https://www.rfc-editor.org/rfc/rfc8259#section-4) highlights the interoperability risk. Both readers reject duplicates within a single object, including escaped equivalents, and floating-point overflow. Keep the raw response available to applications that need different semantics. The plain reader still accepts Markdown fences. Validation errors participate in the existing correction budget.

Generate one typed branch per scalar kind for [mixed enum values](https://json-schema.org/understanding-json-schema/reference/enum). In particular `Literal["pending", 1, None]` must accept all three cases without treating `true` as 1. See [JSON integrity tests](../tests/test_json_integrity.py).

An alternating run of the import probe on the final checkout and 7c079fe, using seven new processes per checkout on the same machine, yielded medians of 66.8 ms and 1,720 ms respectively. The new checkout added 129 modules and loaded zero vendor SDKs. Timing varies by host and load. The structural guarantee matters more than any one median.

### Media writes and viewer lifetime

A writer accepting three bytes per call received only 3 of 19 bytes while `save` reported success. The write loop now requires forward progress, flushes caller streams, and leaves ownership with callers. Path writes retain their overwrite semantics. This does not make arbitrary destinations transactional. Failed temporary writes and failed viewer launches release only the associated file. Successful viewer launches may need the file after returning, so retain it for exit cleanup. Test with controlled streams and mocked viewer calls in [media I/O tests](../tests/test_media_io.py). No desktop applications or audio devices are required.

### Retry timing and cancellation before a second dispatch

At d01ce0a, a simulated 429 with a 45,000 ms hint and a 10 s total deadline allowed a second request. This reproduced across five adapters and six entry points on both current and minimum SDKs. [Azure documents the millisecond header](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/quota). Preserve [HTTP Retry-After](https://www.rfc-editor.org/rfc/rfc9110#section-10.2.3) dates and seconds as well. Take the longest valid delay so adding a shorter hint cannot decrease a previously respected wait. Never retain a whole response on a mapped error for this purpose.

Cancelling during backoff already stopped dispatch. Cancellation queued at schema rejection or invalid output could arrive after a second request. A custom adapter that raised without suspending also reached the backup in all five tested fallback paths. Yield to the event loop before a second dispatch in those paths, then recheck time and charge the shared budget. Keep the first dispatch free of additional waits. The [transport](../tests/test_sdk_transport.py) and [accounting](../tests/test_retry_accounting.py) suites passed 269 checks on both local SDK sets. They measure client requests against controlled transports, not server-side cancellation.

### Reading media metadata

A one-second, 8 kHz mono PCM clip reported 1.01 s. An odd three-byte JUNK chunk before the format chunk changed that to 503.5 s. Traverse the [RIFF container](https://www.mmsp.ece.mcgill.ca/Documents/AudioFormats/WAVE/WAVE.html) within its declared size and use complete frames. Account for padding between chunks, including Python wave files that omit the last data pad. For compressed audio only use an explicit sample count. See the [WAV tests](../tests/test_wav_metadata.py).

A truncated PNG reported 4,294,967,295 pixels per side. The parser now checks the [PNG header](https://www.w3.org/TR/png-3/#11IHDR), skips JPEG segments by length and stops before scan data. It reads [WebP canvas and frame dimensions](https://www.rfc-editor.org/rfc/rfc9649.html) in a core install. Leave an invalid supported header unknown even when Pillow is installed. Other formats retain optional decoding. These are metadata checks, not full decoders. See the [image tests](../tests/test_image_metadata.py).

A separate local comparison against Pillow 13 and Python wave matched 200 encoded images and 320 PCM files. 31,340 prefix checks either returned the original dimensions from a complete header or left the missing metadata unknown. Reproduce the main cases with `python -m pytest tests/test_image_metadata.py tests/test_wav_metadata.py`. The optional encoder checks skip if Pillow is absent.

### Fetching a generated image

A controlled SDK reply arrived after 7 s of a 10 s total timeout. HTTPX still received a 10 s read timeout. Even replies at the cutoff started a GET. This reproduced on OpenAI, Azure and OpenRouter in both modes. The [transport tests](../tests/test_sdk_transport.py) now inspect the timeout at the HTTP boundary and count generation POSTs separately. The download uses the original monotonic deadline, including time in a worker queue. [HTTPX read timeouts](https://www.python-httpx.org/advanced/timeouts/) apply between reads, so check the deadline between chunks as well.

A cancelled caller could leave the worker reading more chunks. Signal that worker and close its response at the next checkpoint. An already blocking read or DNS call may still finish late. A synthetic 403 also included the signed URL in the exception chain. Retain the status while suppressing transport text in the displayed traceback. This does not change third-party logging. See [download lifecycle tests](../tests/test_media_security.py).

### Deadlines across session turns

A request with a 20 ms budget still waited at a 1 s test cutoff behind a paused stream in all four session entry points. Make the deadline once on the private per-call budget, before queueing and message preparation. Limit the lock wait, check again on acquisition and release only a lock actually acquired. A stream starts on its first iteration. Keep synchronous and asynchronous turn locks separate. A blocking validator can run late, but its result must not reach history.

The [session deadline tests](../tests/test_session_deadlines.py) also check the race where acquisition completes at the cutoff. In a separate ten-round local asyncio probe, 500 queued turns expired and 500 were cancelled. No queued request reached the provider. The next turn succeeded in each round.

### What a completed stream tells the caller

On 5550bfd, five chat-compatible adapters ended a controlled empty stream, a single delta, a partial SSE tail and a usage-only stream with `Completed`. A normal stream also used the same event. Both local SDK sets behaved this way in sync and async modes. End of iteration alone cannot prove that generation reached a normal stop.

Keep the event contract and expose the first choice's native reason on the response. See [OpenAI](https://developers.openai.com/api/reference/resources/chat/subresources/completions/streaming-events/), [Anthropic](https://platform.claude.com/docs/en/build-with-claude/handling-stop-reasons) and [Google](https://ai.google.dev/api/generate-content). Preserve a reason across a trailing usage frame. Wait for stream cleanup before delivering it. An absent reason stays unknown. An explicit stream error after text stays an error without replay. [Contract tests](../tests/test_finish_reasons.py) cover ordinary and token-limited results across seven adapters, including SDK enums. Run them against both SDK sets when upgrading.

### Stop structured correction on explicit provider decisions

On 35e8c4b, 43 of the 47 [terminal response cases](../tests/test_terminal_responses.py) failed with both SDK sets. A synthetic valid second answer could mask an earlier refusal. In the Anthropic refusal and Google safety fixtures, the correction prompt could include the first response text. The same problem occurred when a refusal arrived during an existing correction.

Inspect the first native result before text extraction and local schema repair. [OpenAI refusals](https://developers.openai.com/api/docs/guides/structured-outputs/), [Anthropic stop reasons](https://platform.claude.com/docs/en/build-with-claude/handling-stop-reasons) and [Google prompt blocks](https://ai.google.dev/api/generate-content) use different fields. A Google function-only candidate can even have a normal STOP. Raise the existing non-retryable `StructuredValidationError` with a fixed message. In 42 sync and async cases across seven adapters, each initial terminal result now ends after one dispatch with no fallback or payload in the error or observation. The remaining cases check session history, ordinary corrections, unspecified block status and plain text.

This applies to known structured response signals. Do not infer a refusal from prose or an absent finish reason. Text and streaming contracts remain unchanged. The tests use offline SDK transports and make no claims about model behavior.

### Azure annotations without text

On d649392, all 12 [Azure stream cases](../tests/test_finish_reasons.py) failed against both SDK sets. Each of the four streaming APIs read `delta.content` unconditionally on nonempty choices. [Azure's streaming examples](https://learn.microsoft.com/en-us/azure/foundry/openai/concepts/content-streaming) include a separate annotation without a delta. The [AutoGen report](https://github.com/microsoft/autogen/issues/6465) describes related interoperability problems.

Share first-choice extraction across the OpenAI-compatible streaming paths. An omitted or null delta with filter metadata or a content_filter stop carries no text. Preserve the native reason, usage, indices and stream cleanup. The tests cover annotations before text, after the last choice and at a filtered stop. All 12 now finish with one request and one close. An unexplained null delta after text still produces an error without replay. This does not retract already delivered content or expose annotation offsets.

### Absolute deadlines and clock rounding

The [Windows 3.11 job](https://github.com/Hosseinghorbani0/ask-ai/actions/runs/49928671221/job/153886100851) on d649392 requested a 10.000000000000028 second backoff with a 10 second budget. The rerun passed unchanged. Freezing the clock at 246.004 reproduced the excess in direct calls, provider fallback and Router. All three [regressions](../tests/test_retry_accounting.py) now pass. Keep the existing transport assertion strict.

When adding the timeout and subtracting the same clock reading would grant extra time, shift the deadline one representable float toward the start with [math.nextafter](https://docs.python.org/3.10/library/math.html#math.nextafter). Exactly representable budgets stay unchanged. With CPython 3.13, Random(246004) and 200,000 successive pairs of uniform(0, 1e7) and 10 ** uniform(-6, 5), 99,828 computed intervals exceeded their inputs before this change and zero did afterwards. This checks arithmetic on synthetic values. The differences are tiny and the sample does not estimate user impact. Scheduler delays, blocking calls and cleanup can still exceed a wall-clock budget.

### Usage across local corrections

On a907c8e the earlier probe found a five-token response followed by another five-token response indistinguishable from a single success in metadata. A refusal lost even the final counts. In [the transport regressions](../tests/test_terminal_responses.py), 22 new cases failed with each SDK set. They distinguish a five-token invalid response from a ten-token refusal across seven adapters and exercise partial counts, missing usage and a later network error.

Keep final usage and successful cost estimates scoped to one response. [Pydantic AI](https://pydantic.dev/docs/ai/api/pydantic-ai/usage/) also distinguishes request usage from run usage. In AskAI, a total could hide gaps or combine providers with different prices. Store normalized counts in an immutable `prior_validation_usage` tuple on metadata, retaining missing entries. It only covers earlier responses that triggered local correction. A terminal validation error can now carry normalized counts to the existing failed event without copying response text. No new event or dependency is needed. Serializing the entire metadata dataclass includes an extra field. Storage grows with actual corrections, not the configured limit.

All 25 additional cases pass on both SDK sets. A separate in-process probe interleaved 500 async calls on one client per environment with zero to three corrections and a unique token count per call. Each history matched its own inputs. These are synthetic measurements. No aggregate price or cross-provider total is implied.

### Usage after interrupted typed streams

On 612f1ed, eight of ten new cases failed in both SDK environments. In the [HTTP replay](../tests/test_finish_reasons.py) the SDK emitted a five-token snapshot, a nine-token snapshot and then an error. The observer lost both counts. Record only the latest delivered UsageUpdate in failed metadata through the same normalization as success. This may be partial. Do not add snapshots, carry forward missing fields, expose generated text or estimate a price.

The four SDK cases now report nine tokens, one failed event, one HTTP request and one close each. The [adapter cases](../tests/test_stream_observability.py) cover zero, partial and malformed counts. Tested direct and provider-list fallback in sync and async modes. Router currently offers plain text streams only. A separate probe in each environment cancelled 100 async calls while waiting after a usage event. All 100 sources closed with no terminal hook or replay. No change to the cancellation contract.

### Unsupported typed fallback clients

On a39bc55, passing a Router in a typed stream provider list produced an Error containing AttributeError before any transport call. Non-callable event methods yielded TypeError. Four of six [dispatch cases](../tests/test_dispatch.py) failed. Check the requested method only when selecting that fallback. Use StreamNotSupportedError within the existing terminal event. Never skip to a different provider or silently downgrade to plain text. An adapter's own AttributeError must survive unchanged.

Both SDK sets verified one HTTP dispatch for nested plain text streaming and zero for unsupported event streams, sync and async. Tests also verify cleanup of constructed clients and zero backup calls. Router still has no typed stream methods. This check covers missing and non-callable methods only.

### Async stream factory ownership

On 234eaab, a custom async text iterator raised ValueError on read and ProviderUnavailableError on close. The default typed adapter dispatched twice to the original provider, switched to a backup and emitted Completed. The same cleanup error swallowed cancellation. Close the original iterable safely, including on early exit. In [contract tests](../tests/test_async_stream_contract.py), the primary error now reaches the caller after one dispatch, one close and zero backup calls. The cancellation case propagates CancelledError. A valid source may omit aclose.

Native coroutine stream methods also leaked an unawaited coroutine. Check the [Python coroutine code flag](https://docs.python.org/3/library/inspect.html#inspect.CO_COROUTINE) on Python functions and bound methods, including standard partials, before calling them. Do not follow decorator metadata. A sync factory marked as a coroutine function can still produce a valid async iterable. An invalid factory can return a coroutine already scheduled elsewhere. Closing one in the created state broke its owner's task in a synthetic probe. Never await or close an invalid factory result to suppress a warning. Opaque factories can still create their own unawaited coroutines.

The initial 12 cases produced 11 failures in both environments. Further tests caught a wrapper cleanup regression and cover partials. All 15 pass, including forced collection and a shared task returning 42. No live requests.

### Explicit SDK cleanup and retry safety

On b38dd37, 32 of 34 [controlled SDK cases](../tests/test_sdk_stream_cleanup.py) failed in each environment. A retryable exception from an explicit close could replace a non-retryable read error, mask cancellation or discard a completed result. Reuse the dispatch cleanup helpers for OpenAI-compatible, Groq and Google streams. Ordinary cleanup exceptions produce a type-only warning. Cancellation still propagates. This does not suppress failures raised by the SDK while reading.

Google previously closed a sync iterator twice when stopped after the second chunk. Delegating directly to the iterator forwarded GeneratorExit while ExitStack also owned cleanup. Chain the prefetched chunk and the remaining iterator, and register one cleanup target for the SDK stream. If the outer iterable has no close method, use its iterator. The separate HTTP response hook still owns nested transport cleanup. All four early-stop controls now close once. All 30 success, failure and cancellation cases open and close one synthetic stream apiece. No live provider behavior or billing was measured.

### Anthropic stream context exits

On 602edab, 10 of 14 [offline HTTP cases](../tests/test_anthropic_stream_cleanup.py) failed with both anthropic 1.0.0 and 2.21.0. A retryable exception injected after the SDK closed a stream could replace a successful result, a server error or cancellation. Each tested manager only closes the stream on exit. Delegate entry, the original exception details and the manager's return value unchanged. If exit itself raises an ordinary exception, log only the types and preserve the original outcome. Recheck this assumption if the SDK adds other work to exit.

All 14 cases pass with one request each, covering sync and async text and event streams. A 401 on entry still fails without a stream close. A server error while reading still fails without a retry. Both cancelled reads propagate cancellation and close the transport once. The SDK ran against synthetic responses. No provider calls or billing measurements.

### Sync-only stream adapters

On 2fdcc1d, 14 of 19 [custom provider cases](../tests/test_sync_stream_cleanup.py) failed with both SDK sets. After an empty stream, a retryable close error led the async worker to dispatch twice to the primary and once to the backup. After two chunks it replaced success with an error. The sync event adapter skipped cleanup entirely. Reuse safe_close on the iterator in both paths. Forward asyncio.CancelledError to the waiting reader when raised by the sync provider. Previously cancellation during read emitted Completed and cancellation during close left the reader waiting past the two-second test limit.

All cases now pass. Each fallback probe uses one primary call, one close and no backup. Sessions remember one complete turn. A separate stress probe in each environment used a failing close attribute lookup with 50 empty reads and 50 consumer cancellations. All 100 attempted cleanup once with no replay. Cancellation of a consumer cannot interrupt a blocking read in a provider thread. The [AnyIO worker guidance](https://anyio.readthedocs.io/en/stable/threads.html#reacting-to-cancellation-in-worker-threads) describes this limitation. Keep the bounded join and let the worker close the iterator when control returns.

### Iterator and client lifetimes

On 617d05a, 22 of 32 [ownership cases](../tests/test_iterator_ownership.py) failed in both environments. Early exit closed a borrowed provider that returned itself as the iterator. A constructed fallback could close twice. In the other direction, a typed async stream lost the iterator's close method when only its wrapper was retained.

Keep client ownership with the caller or the fallback context. Compare by identity in direct calls, sessions, Router, fallback and the sync worker. In the default async event adapter, acquire the [iterator](https://docs.python.org/3/library/functions.html#aiter) once and retain it through cleanup. Prefer the original wrapper's method. If it delegates and raises, never close again. Use the iterator only when the wrapper lacks cleanup or is the client. This preserves [deterministic early cleanup](https://docs.python.org/3/library/contextlib.html#contextlib.aclosing) without relying on garbage collection.

All 32 cases pass. Each environment also ran 100 concurrent consumer cancellations alongside 100 early exits with a mix of delegating and plain wrappers. Each iterator closed once. These synthetic checks do not establish live network behavior. A text wrapper may be shared across requests. Automatically closing it in the absence of iterator cleanup previously closed a borrowed client. Leave text cleanup with the iterator and document how to supply one.

### Single-pass stream acquisition

On 56a6bbb, all 12 [single-pass cases](../tests/test_single_pass_streams.py) failed on both SDK sets. The default sync event adapter called iter twice. When a custom cursor rejected the second call with a transient error, two primary calls and a backup returned the wrong provider's answer. The text path used one call. Route the event adapter through iter_before, keeping the deadline in the outer retry loop. The request now returns the primary answer after one call and one close.

After Google's first chunk, consume the same cursor with next or [anext](https://docs.python.org/3/library/functions.html#anext). Reentering iteration could lose later chunks, even after a metadata-only first chunk. If async acquisition fails, close the request-specific SDK source even when cleanup uses an awaitable close method. Keep the existing preference for aclose on the wrapper and otherwise the acquired iterator. Never try a second close after a cleanup failure.

All 12 cases pass. A separate offline matrix covering SDK acquisition and first-read failures for Google, OpenAI and Groq improved from 34 to 36 passes out of 36 per environment. Eight shared text sources per environment remained reusable after failed acquisition across direct calls, sessions, Router and fallback. These are synthetic adapter tests with google-genai 1.47.0 and 3.10.0 installed. They do not establish a live SDK defect. Generic wrappers may be shared, so their owners remain responsible for cleanup when opening fails.

### Provider expansion toward 1.0

The 0.8 development milestone starts at `33b0b2c` with six named integrations. The first candidate batch adds three independently configured chat clients. All three use the existing optional OpenAI extra and require an explicit model ID. The generic compatible client remains available. [LiteLLM's catalog](https://docs.litellm.ai/docs/providers/) and [Pydantic AI's compatible APIs](https://pydantic.dev/docs/ai/models/compatible-apis/) informed the tradeoff between shared transport and provider-specific configuration.

| Candidate integration | API contract | Streaming usage handling |
| --- | --- | --- |
| [DeepSeek](https://api-docs.deepseek.com/api/create-chat-completion/) | Direct hosted Chat Completions | Read the final choice carrying usage and finish reason. |
| [Together AI](https://docs.together.ai/docs/inference/openai-compatibility) | Hosted inference with OpenAI-compatible Chat Completions | Read usage if supplied by the server. |
| [Fireworks AI](https://docs.fireworks.ai/api-reference/post-chatcompletions) | Hosted inference with OpenAI-compatible Chat Completions | Request usage for typed events using documented stream options. |

Use the same native sync and async SDK clients and dispatch ownership as the existing compatible client. Keep API credentials scoped to the selected service and avoid applying OpenAI model-name heuristics to other services. The expanded transport suite uses the actual SDKs with synthetic HTTP responses. It verifies request hosts and bearer keys, usage and finish reasons, cancellation and stream cleanup, fallback and deadlines, and local structured validation. Live provider behavior remains unverified. The batch passed 1,424 tests on Linux CPython 3.12 with both OpenAI 1.55.3 and 3.72.0, reached 92% statement coverage, and passed Ruff, full-package mypy, wheel/sdist metadata checks, an isolated core-only wheel smoke test, and the local dependency audit.

Before pushing this batch, verify the annotated baseline checkpoint `checkpoint/0.8.0-dev.000-33b0b2c` on the remote and create a distinct annotated checkpoint for the final feature commit. Confirm the remote default branch, checkpoint and feature SHAs, full CI matrix and dependency audit before promotion. To reverse a promoted change, use a tested revert commit carrying a fresh checkpoint. The package metadata remains 0.7.0 during this development milestone.

| Milestone | Acceptance evidence |
| --- | --- |
| 0.8 provider coverage | Up to 20 named integrations on main. Each has a documented endpoint, model selection, key handling, truthful capabilities, offline CLI discovery and synthetic SDK contract coverage. Keep zero required dependencies and run both the lower-bound SDK and latest SDK test paths. The 20-integration candidate is assembled on the feature branch. GitHub CI and tag verification are the remaining promotion gates. Track vendor preview and legacy APIs before widening support promises. |
| 0.9 release readiness | Measure cold import median, wheel size, peak memory and routing overhead using the same local fixtures and build tools on the baseline and candidate. Investigate regressions with repeatable runs. Verify Python 3.10–3.13 on Linux and Windows, update the error and capability matrix, and document fallback data flow and upgrade paths. Evaluate tools, embeddings and multimodal requests as separate product decisions. |
| 1.0 release candidate | Document and freeze the supported typed public API. Pass contract, wheel/sdist, dependency and migration checks from the candidate commit. Record limitations, support and deprecation policy, signed-off release and rollback steps, and an optional live smoke plan requiring separate authorization and budget. |

### Hosted inference batch

Cerebras, NVIDIA NIM and SambaNova reuse the named chat transport and the optional OpenAI SDK. Choose an explicit model, with the credentials and endpoint listed in the README. Cerebras documents `max_tokens` as a completion-token limit alias. NVIDIA uses the hosted catalog endpoint and SambaNova uses the primary SambaCloud endpoint. The shared tests check the selected host and credential on each integration, and measure no live traffic. The feature tree now has 12 named integrations.

### Account-scoped and gateway integrations

Cloudflare Workers AI requires a scoped token and validates the account identifier before composing the fixed HTTPS endpoint. Hugging Face Inference is a gateway with a distinct credential and routing policy. Cohere uses its documented compatibility endpoint. The feature tree has 15 named integrations after this batch. Local Linux regression suites passed 1,627 tests with both SDK sets and 92% statement coverage. Ruff and whole-package mypy passed.

### Regional and stateless chat

Amazon Bedrock uses the documented Mantle Chat Completions endpoint with regional configuration and bearer credentials. The Runtime and IAM-signing paths are separate concerns. xAI's stateless Chat Completions API is documented as legacy. Its adapter sends `max_completion_tokens` for the public `max_tokens` option, independent of model naming. DeepInfra replaces Perplexity in the 20-provider candidate list because the Perplexity documentation directs new Sonar work toward its Agent API. DeepInfra documents a straightforward Chat Completions and SSE contract. The feature tree has 18 named integrations and passes 1,730 tests on both SDK sets, with 92% statement coverage.

### Twenty-integration candidate

The last batch adds Mistral's public-preview compatibility endpoint and loopback Ollama. The Ollama clients avoid environment proxies and use a placeholder key required by the SDK. Synthetic tests exercise the exact local destination even with conflicting OpenAI and proxy settings. New named clients omit inherited OpenAI organization and project headers. The existing OpenAI and generic client account-header behavior remains covered by a regression test.

The branch contains 20 named integrations including Ollama, with the generic client outside that count. Linux CPython 3.11.18, 3.12.16 and 3.13.5 each passed 1,795 tests with current SDKs. The 3.12 lower-bound run also passed 1,795. CPython 3.10.22 passed 1,790 with each SDK set and skipped the five optional Pillow checks. Statement coverage is 92%. Ruff and the full-package mypy check passed. All provider tests are offline. Mistral remains a vendor preview and xAI Chat Completions is legacy. Bedrock covers the documented Mantle path with bearer credentials. Policy and model availability vary by service.

On the same Linux CPython 3.13.5 environment with all SDKs installed, the median fresh-process import was 68.90 ms for `33b0b2c` and 73.56 ms for this candidate over 15 runs each. The candidate imported 147 modules versus 145 on the baseline. Both imported zero vendor SDKs. Cache state and host load were uncontrolled. The reference wheel was 68,837 bytes and the first clean candidate build was 72,058 bytes. Repeat under controlled conditions and add peak-memory and offline dispatch benchmarks in 0.9.

The remote default branch is still at `33b0b2c`. The connected GitHub tooling can read Git refs but cannot create annotated tag objects and refs, and Git HTTPS has no write credential in this workspace. The candidate and its annotated checkpoints are recoverable locally. The next step is to push the baseline checkpoint and feature commits with their annotated checkpoints through the repository owner's authorized Git write path. Run the feature CI matrix and dependency audit. Verify the remote main SHA and exact tag targets again before considering a fast-forward.

### Historical continuation before provider expansion

- Local CPython 3.13.5 passed 1,325 tests with 92% statement coverage, Ruff and mypy with untyped bodies checked (29 modules plus a consumer contract). CPython 3.12.16 with the CI minimum SDK pins and Pillow also passed all 1,325. Warnings cover deprecated `safe_mode` and a Pydantic validator in the older Google SDK. SDK transport tests use controlled HTTP responses. No test establishes live service availability or billing accuracy.
- For the exact commit, confirm [CI](https://github.com/Hosseinghorbani0/ask-ai/actions/workflows/ci.yml) on Linux and Windows, the lower-bound SDK job, the dependency audit and isolated wheel checks. Compare the branch and main trees before continuing. Resume existing work before opening another branch. Keep unreleased changes separate from the package on PyPI.
- Check stream option validation before external dispatch. An opaque synthetic client received a call in all 18 combinations of response_model, validation_retries in AdvancedConfig or image output with sync and async Router, text fallback and event fallback. Compare built-in provider exceptions and typed Error events, explicit overrides and nested routers. Evaluate compatibility for adapters supporting custom output before tightening validation.
- Check new user feedback and provider SDK changes before committing to that order. The product has no background analytics. Treat adoption and performance claims as hypotheses until supported by evidence.
