# Contributing to AskAI

You can improve an example, correct a translation, reproduce an issue or change a provider adapter. For a new provider or a change to the public API, [describe the use case](https://github.com/Hosseinghorbani0/ask-ai/issues/new?template=feature_request.yml) so others can discuss compatibility.

## Report a bug

[Search existing issues](https://github.com/Hosseinghorbani0/ask-ai/issues?q=is%3Aissue) or [open a bug report](https://github.com/Hosseinghorbani0/ask-ai/issues/new?template=bug_report.yml). Include the installed versions and the smallest example that shows the problem. Keep credentials, private prompts and personal information out of issues, logs and screenshots.

## Run the checks

Fork and clone the repository. From its root, create a virtual environment with Python 3.10 or newer.

```sh
python -m venv .venv
```

Activate it with `source .venv/bin/activate` on macOS or Linux, or `.\\.venv\\Scripts\\Activate.ps1` in PowerShell. Then run the following commands.

```sh
python -m pip install -e ".[all]" pytest ruff mypy
python -m pytest -q
ruff check .
mypy ask_ai tests/typing_contracts.py --ignore-missing-imports --check-untyped-defs
```

The standard tests work without provider credentials. [Live checks](docs/SMOKE_TEST.md) are optional and may incur charges.

## Choose a focused test

| Change | Starting point |
| --- | --- |
| Request parameters, HTTP errors or streaming | [SDK transport tests](tests/test_sdk_transport.py) |
| Common behavior across providers | [Provider contract](tests/test_provider_contract.py) |
| Fallback or routing | [Core](tests/test_core.py) and [router](tests/test_router.py) |
| Schema validation | [Structured responses](tests/test_structured.py) |
| Installation instructions and release docs | [Documentation tests](tests/test_release_docs.py) |

Run a single file with `python -m pytest -q tests/test_sdk_transport.py`, for example. Use synthetic responses to reproduce provider behavior without making paid calls.

## Open a pull request

Work on a branch in your fork and target `main`. Describe the user-visible change, link any related issue and list the checks you ran. For a bug fix, include a regression test. If usage changes, update the relevant [README section](README.md) or [example](examples/). Keep provider-specific imports optional so the core can still load without provider SDKs.
