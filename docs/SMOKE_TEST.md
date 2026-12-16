# Real-provider smoke test

The smoke test is an optional integration check and is intentionally not run by
the test suite. It sends small requests to real provider APIs and can incur
charges. Use only keys and accounts you are authorized to use.

## Configure keys

Set one or more environment variables. Providers without a key are skipped:

- `OPENAI_API_KEY`
- `ANTHROPIC_API_KEY`
- `GOOGLE_API_KEY`
- `GROQ_API_KEY`
- `OPENROUTER_API_KEY`

For example, in PowerShell:

```powershell
$env:OPENAI_API_KEY = "..."
$env:GROQ_API_KEY = "..."
```

Install the optional SDKs for the providers you want to test, plus Pydantic for
the structured-output check:

```powershell
python -m pip install "askai-python[all]"
```

## Run

From the repository root:

```powershell
python scripts/smoke_real.py
```

The script prints a PASS/FAIL/SKIP table and writes `smoke_report.json` in the
current directory. It never prints API keys and replaces key-shaped values in
reported exception text. The JSON report contains check names, status, and
sanitized details only.

For each configured provider, the script checks a text request, sync streaming,
async request and streaming (including first-chunk latency), structured output
with validation retries, token usage and missing-cost behavior, fallback from
a locally simulated transient error to a live provider, two-turn session context,
and a one-second deadline. A fast response does not exercise timeout mapping. Router routing with static reliability profiles is checked when at least
two providers are configured.
The async request and async stream checks share one event loop so they can safely
reuse the provider's cached async client.
This script uses the package defaults from `ask_ai/model_defaults.py`. Review provider pricing first. A small token limit may yield empty output on reasoning models.

The script itself has unit coverage for the no-key skip path. Provider results
from this script are real API evidence; mock-based unit tests do not guarantee
that a live provider accepts a model or request option.
