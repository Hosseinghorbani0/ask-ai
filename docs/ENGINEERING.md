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
