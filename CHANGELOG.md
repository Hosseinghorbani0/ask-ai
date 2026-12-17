# Changelog

## Unreleased

- Add named DeepSeek, Together AI, Fireworks AI, Cerebras, NVIDIA NIM, SambaNova, Cloudflare Workers AI, Hugging Face Inference, Cohere, Amazon Bedrock, DeepInfra and xAI text-chat clients and offline CLI discovery using the existing OpenAI extra. Select the model explicitly.

- Avoid reopening single-pass streams in the default sync event adapter and after Google prefetch. Close the Google response if async iterator acquisition fails.
- Keep borrowed providers open when they are their own stream iterators. Close separate async iterators in the default event adapter when the wrapper has no cleanup method.
- Close sync-only custom streams in the default event adapter. Preserve cancellation and prevent cleanup errors from replaying a generation through the async worker, including in sessions.
- Keep explicit SDK stream cleanup failures from replacing a successful response, read error or cancellation in OpenAI-compatible, Groq, Google and Anthropic adapters. Close Google streams once on early exit.
- Prevent async stream cleanup from masking a custom provider's failure or cancellation and causing a replay. Reject native coroutine stream methods before creating an unawaited coroutine.
- Return a typed stream error containing `StreamNotSupportedError` when a selected fallback lacks the requested event method. Preserve exceptions raised inside supported adapters.
- Preserve the last reported usage snapshot in failure metadata when a typed stream ends with an error. No cost is inferred for incomplete output.
- Report token usage for structured validation failures and refusals when available. Keep earlier rejected responses in `ResponseMetadata.prior_validation_usage`. Existing cost estimates still cover only the final successful response.
- Keep calculated attempt timeouts and retry waits within `total_timeout` when a monotonic clock reading rounds up during deadline calculation.
- Keep Azure streaming text, usage and finish reasons intact when filter annotations arrive without a delta.
- Stop structured requests on explicit refusals, content blocks and tool-only replies. Preserve validation retries for ordinary invalid JSON.
- Expose the native `response.finish_reason` on text results and completed typed streams. Keep it unknown when the provider supplies no reason.
- Include session queue time and message preparation in `total_timeout`. Discard structured results that finish validation after the deadline.
- Carry the generation deadline through image downloads, stop cancelled workers between reads and keep signed URLs out of AskAI HTTP download errors.
- Use WAV frame counts for duration. Exclude headers and padding, preserve short clips and leave uncertain values unknown.
- Verify image headers before reporting dimensions. Read lossy, lossless and extended WebP dimensions without Pillow.
- Respect millisecond retry hints across requests and streams. Use the longest valid server delay within the existing call deadline.
- Deliver queued async cancellation before resending a schema, correcting invalid output or switching providers.
- Complete short binary writes, reject stalled media streams and clean up temporary files when writing or launching a viewer fails.
- Both JSON readers now reject repeated object keys and non-finite numbers. Previously a repeated key kept the last value. Use `response.raw` for custom decoding. Mixed-type `Literal` and enum choices generate a schema for each scalar type.
- Limit prompt-based schema resends to explicit rejection of the native output feature. Unrelated parameter errors and invalid schema keywords no longer trigger extra requests.
- Prevent pending or queued turns from restoring conversation history after `session.clear()`. Clearing no longer waits on network I/O.
- Compare declared capabilities without credentials or vendor packages via `ask-ai --list-providers` or `OpenAI.declared_capabilities`.
- Defer vendor imports until client construction. Importing AskAI and inspecting the CLI work without loading installed SDKs.
- Enforce async deadlines during generation and stream reads. Close owned fallback clients and streams on completion, early exit, failure and cancellation.
- Count dispatched network retries per request. Prevent context growth when short-lived clients are repeatedly created.
- Expose `StreamEvent` and typed completion responses. Preserve provider types through context managers and observability hooks. Check the entire SDK with mypy in CI.
- Attach usage and metadata to completed event streams. Treat missing pricing as unknown, isolate hook failures and prevent duplicate terminal events.

## 0.7.0 - 2026-12-16

### Fixed

- Await Google GenAI streams and close HTTP responses on early exit or cancellation. Read Groq usage from its stream extension without sending unsupported parameters.
- Enforce a shared generation budget and deadline across network retries, structured validation, schema fallback, sessions, fallback providers and routing. Preserve SDK retry hints and prevent automatic redirect replays.
- Apply constructor, advanced, session and call options consistently. Initialize Azure and OpenRouter with the common provider state and middleware.
- Preserve defaults, nullability and tuple arity in structured results. Validate nested models, reject malformed JSON and fail unsupported streaming options before dispatch.

### Changed

- Text requests never trigger media tools. Media requires explicit selection. Handle image bytes or guarded URL downloads and prevent CLI overwrites.
- Update OpenAI and OpenRouter text defaults, retain the reviewed Anthropic, Google and Groq defaults, and update the Azure API version.
- Test SDK clients over controlled HTTP transports. Raise incompatible dependency floors. Pillow helpers require Python 3.11+.

See [release notes and migration](docs/RELEASE_0.7.0.md) before upgrading.

## 0.6.1 - 2026-11-09

- Redact provider exception messages from fallback logs, aggregate errors, and failure observability events while preserving the original exception as the aggregate cause.
- Stop provider fallback on non-retryable request, authentication, and configuration errors across text and streaming APIs.
- Stream synchronous custom-provider chunks incrementally through the async adapter and close the source on early exit or cancellation.
- Add request-wide `total_timeout`, honor bounded provider `Retry-After` hints, and cap Router calls with `max_attempts` to prevent retry multiplication.
- Serialize sync and async operations independently per conversation session to keep concurrent request history coherent.
- Forward Anthropic stop sequences, align Google structured-output capabilities, and reject unsupported image inputs and output types explicitly.
- Align `Response.json` with JSON scalar/container values, validate `to_model()` through the structured parser, and accept empty JSON Schemas.
- Add provider sync/async close and context-manager APIs and reject reuse of cached async clients across event loops.
- Add `OpenAICompatibleProvider` for configured OpenAI Chat Completions-compatible endpoints with conservative capabilities.
- Add a parametrized provider contract suite for all built-in providers and `OpenAICompatibleProvider`, covering imports, normalized responses, error mapping/redaction, streaming lifecycle, option forwarding, structured output, capabilities, client cleanup, and event-loop ownership.
- Extend structured dataclass parsing for nested models, optional/union fields, enums, and provider contract coverage for Pydantic v1/v2 and bounded malformed/fenced JSON retries.
- Forward Google stop sequences through generation config.
- Expand CI to Windows and add a Python 3.13 coverage report, a focused mypy check for the OpenAI-compatible provider, and a clean-environment pip-audit job.
- Add table-driven media URL checks for embedded credentials, IDNA allowlists, IPv4-mapped and alternate numeric IP forms, changing DNS answers, and invalid or mismatched Content-Length values; reject URL userinfo and malformed lengths.

### Fixed

- Add validated structured responses to non-streaming conversation sessions and preserve configured system prompts in session history.
- Isolate retry counters across concurrent request contexts, reject negative retry counts, redact response content from repr/JSON parse errors, and expose media category through `MediaObject.type`.

### Documentation

- Refresh the English README as the canonical project guide and synchronize all existing translations with current APIs and capabilities.
- Align the PyPI README with package extras, provider support, request behavior, and troubleshooting guidance.

## 0.6.0 - 2026-11-02

### Breaking changes

- The minimum supported Python version is now 3.10.
- The Anthropic optional SDK dependency now requires version 1.0.0 or newer.
- The Google provider now uses `google-genai` instead of `google-generativeai`.
- Provider SDK-level automatic retries are disabled; ask-ai owns retry behavior.

### Changed

- Ask-ai retries transient timeout/network, 429, and 5xx failures by default (`retry=2`, up to three total attempts); non-retryable errors are not retried. Set `retry=0` to disable retries.

### Added

- Normalize provider-reported token usage on responses and streaming `UsageUpdate` events; estimated cost remains unavailable when usage is missing.
- Migrate the Google provider to the `google-genai` SDK with native async requests and incremental async streaming.
- Native JSON Schema requests for structured responses across supported providers, with narrowly scoped prompt-only fallback and continued local validation.
- Warn on unknown option names with spelling suggestions; opt-in `strict_options=True` raises an error. `safe_mode` emits a deprecation warning because it has no defined behavior.
- Emit observability failure events with `failure_reason`; usage extraction, structured output, and streaming usage events are mock-tested but have not been verified against live provider APIs.
- Retry transient streaming failures only before the first chunk/event; classify network connection failures separately from timeouts.

## 0.5.0 - 2026-10-30

### Added

- Validated structured responses for Pydantic, dataclasses, `TypedDict`, and JSON Schema.
- Automatic validation retries with separate raw and parsed response access.
- Typed sync and async streaming events: `TextDelta`, `Completed`, and `Error`; `ToolCall` and `UsageUpdate` are reserved for future provider adapters.
- Optional observability middleware with provider, model, latency, and retry metadata. In v0.5.0, provider usage extraction and failure-reason reporting were not supported yet; these were added in v0.6.0.
- Provider capability registry through `capabilities()`.
- Policy-based Smart Router for cheapest, fastest, and most reliable routing.
- Secure media downloads with HTTPS, host, MIME, size, and timeout policies.
- Optional in-memory conversation sessions with sync, async, and streaming APIs.

### Not supported yet

- Structured `response_model` validation in conversation sessions.

### Compatibility

- Existing provider and legacy text streaming APIs remain available.
- New features are opt-in and do not require changes to existing `ask()` calls.

See [the v0.5.0 migration guide](docs/MIGRATION_v0.5.0.md) for details.
