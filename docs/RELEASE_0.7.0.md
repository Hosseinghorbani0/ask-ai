# AskAI 0.7.0 release notes

Release date: 2026-12-16

This release follows [0.6.1](https://pypi.org/project/askai-python/0.6.1/).

## Migration from 0.6.1

- Keep calling `ask`, `ask_async` and their text and event streaming variants.
  Text never runs image or speech tools. Pass `output_type` and `media_model`
  to select an explicit generation endpoint. For Azure, supply a deployment
  name as the media model. For OpenRouter images, an explicit non-default
  `model` is also accepted. Verify access to the intended model first.
- A text model selected by default may have different pricing and sampling
  controls. Pass `model=` to pin an available model. Azure defaults to
  `2024-10-21`, and accepts `api_version` or `AZURE_OPENAI_API_VERSION`.
- Pass `max_attempts=1` for a single generation dispatch. For structured
  output that may require a second prompt, allow at least two attempts.
  `retry=0` disables network retries. It does not disable a separately
  authorized schema resend or a validation retry.
- All streaming entry points reject media or structured validation before
  dispatch. Use the non-streaming methods for `response_model`. Invalid
  response data raises `StructuredValidationError`. A provider refusing a
  schema without budget for a resend produces a provider error instead.
- External JSON Schema references are rejected to avoid implicit network
  fetches. Bundle definitions in the schema and use local references.
- The CLI writes media only with `--output-type`, `--media-model` and
  `--output`. Use a new file name. The explicit Python `Response.save` API
  retains its existing behavior.
- The core still has zero required runtime dependencies. Pillow helpers now
  require Python 3.11+ and Pillow 13. On Python 3.10, `[all]` omits Pillow.
  Use raw bytes there or move to Python 3.11+ for `[media]` and `to_pil()`.

## Provider compatibility

| Adapter | SDK floor | Text default | Media and schema details |
|---|---|---|---|
| OpenAI | openai 1.55.3 | `gpt-5.4-mini` | Explicit image and speech. Strict schema where representable. |
| Azure | openai 1.55.3 | Required deployment | Same adapter, subject to deployment and API version. |
| OpenRouter | openai 1.55.3 and HTTPX | `openai/gpt-5.4-mini` | Explicit image models only. Native schema support varies by route. |
| OpenAICompatibleProvider | openai 1.55.3 | Required model and URL | Prompt and local validation only. No native schema guarantee. |
| Anthropic | anthropic 1.0.0 | `claude-sonnet-5-5` | Text blocks only. Penalties unsupported. |
| Google | google-genai 1.47.0 through tested 3.x | `gemini-3.8-flash` | HTTPX client, JSON schema and explicit stream cleanup. |
| Groq | groq 0.15.0 | `openai/gpt-oss-120b` | Reads usage when supplied. No `stream_options`. |

The six text entry points are covered by real SDK clients with controlled
HTTP responses. These checks exercise request serialization, errors, SSE
decoding, and AskAI behavior. They cannot establish live endpoint availability,
account entitlement, actual token prices or provider-side schema acceptance.
The project does not execute general tools or accept vision input.

## Request limits and deadlines

One attempt is reserved immediately before a built-in provider dispatch,
including the first call to open a stream. Each native-to-prompt resend
reserves another slot. A reservation may be spent even when an SDK rejects
parameters before sending. No slot is refunded. Stream chunks, local parsing
and reading an already generated media URL are not generation attempts.
An external adapter counts as one dispatch. Its own internal network behavior
cannot be bounded by this library.

| Path | Default generation ceiling |
|---|---|
| Plain request or session turn | `1 + retry` |
| Fallback list | `len(providers) + retry` |
| Structured request outside Router | Add `1 + validation_retries` to the applicable ceiling |
| Router | Provider count, or its configured `max_attempts` |

An explicit `max_attempts` caps the whole operation. It does not create extra
retries. Router sets per-provider network retries to zero and applies the
smaller of its ceiling and a request override. Network retries and provider
changes stop once streaming output has begun. SDK-level retries are disabled.
Use `total_timeout` for a shared deadline. A server can request more than
the local 30-second backoff cap. A synchronous call may remain blocked past
the deadline until it returns. Cancellation cannot reverse charges.

## Configuration and validation

The order from lowest to highest priority is provider defaults, `advanced()`,
session defaults and request settings. Within each layer, explicit keywords
override `config=AdvancedConfig(...)`. The system message accepts `prompt`
and `system` aliases. Set `response_model=None` to turn validation off.
A session stays on its provider. Fallback forwards common owner options to the
candidate, leaving credentials, endpoints and persona local to each provider.

```python
from dataclasses import dataclass
from ask_ai import AdvancedConfig, OpenAI

@dataclass
class Answer:
    value: int
    verified: bool = False

settings = AdvancedConfig(retry=1, max_attempts=2, total_timeout=20)
with OpenAI(config=settings) as client:
    reply = client.ask("Return the number 7", response_model=Answer, validation_retries=1)
    print(reply.parsed)
```

An omitted `verified` uses its default. An explicit null is invalid.
Strict native output cannot preserve every omission rule or positional tuple.
The adapter selects the original prompt schema and validates locally in these
cases. For a representable schema, only explicit unsupported-schema responses
with status 400 or 422 permit a budgeted prompt resend.

## Dependency notes and limits

- The SDK floors exercise Groq's completion-token parameter, OpenAI client
  initialization with modern HTTPX, and Google client injection for consistent
  cleanup even when aiohttp is present.
- The standalone structured extra supports Pydantic 1.10.13 or later and
  jsonschema 4.0.1 or later. Google requires Pydantic 2. The standalone download
  extra starts at HTTPX 0.25.1 with httpcore 1.0.9. The minimum Google SDK
  requires HTTPX 0.28.1 when testing all providers together.
- Image data can come from a bounded base64 payload or a guarded URL. Media
  metadata uses the actual model. Missing token counts and cost remain unset.
  A failed image download does not trigger another generation.
- Async clients are bound to an event loop. Use `async with` and close a stream
  explicitly if stopping early. Close clients owned by the application.
- The opt-in [live smoke script](SMOKE_TEST.md) can incur charges. No live
  calls were made when preparing this build.

## Provider references

- [OpenAI model catalog](https://developers.openai.com/api/docs/models) and [deprecations](https://developers.openai.com/api/docs/deprecations)
- [Gemini model catalog](https://ai.google.dev/gemini-api/docs/models)
- [Anthropic models](https://platform.claude.com/docs/en/about-claude/models/overview)
- [Groq models](https://console.groq.com/docs/models)
- [OpenRouter catalog](https://openrouter.ai/models)
- [Azure API versions](https://learn.microsoft.com/azure/ai-services/openai/api-version-deprecation)
- [Pillow 13 release notes](https://pillow.readthedocs.io/en/stable/releasenotes/13.0.0.html)
