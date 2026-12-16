"""Importing the public API and inspecting the CLI must not initialize a vendor SDK."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_public_api_and_cli_do_not_even_attempt_sdk_imports():
    # Detect attempts even when an optional import is caught or no extras are installed.
    code = """
import sys

class RejectSDKs:
    def find_spec(self, fullname, path, target=None):
        if fullname in ("openai", "anthropic", "groq", "google.genai", "httpx", "httpx2", "pydantic", "PIL"):
            raise AssertionError(f"unexpected import of {fullname}")

sys.meta_path.insert(0, RejectSDKs())
import ask_ai
import ask_ai.cli
import ask_ai.providers
for name in ask_ai.__all__:
    getattr(ask_ai, name)
for name in ask_ai.providers.__all__:
    assert getattr(ask_ai, name) is getattr(ask_ai.providers, name)
sys.argv = ["ask-ai", "--list-providers"]
ask_ai.cli.main()
for flag in ("--version", "--help"):
    sys.argv = ["ask-ai", flag]
    try:
        ask_ai.cli.main()
    except SystemExit as exc:
        assert exc.code == 0
    else:
        raise AssertionError("expected argparse to exit")
"""
    subprocess.run([sys.executable, "-E", "-S", "-c", code], cwd=ROOT, check=True)


def test_all_adapters_name_the_matching_extra_in_a_core_only_install():
    code = """
from ask_ai import Anthropic, Azure, Google, Groq, OpenAI, OpenAICompatibleProvider, OpenRouter, ProviderError

for cls, extra, kwargs in [
    (Anthropic, "anthropic", {}),
    (Google, "google", {}),
    (Groq, "groq", {}),
    (Azure, "openai", dict(endpoint="https://example.test", deployment_name="demo")),
    (OpenRouter, "openai", {}),
    (OpenAI, "openai", {}),
    (OpenAICompatibleProvider, "openai", dict(base_url="http://localhost:8000/v1", model="demo")),
]:
    try:
        cls(api_key="offline", **kwargs)
    except ProviderError as exc:
        assert "askai-python[" + extra + "]" in str(exc), (cls, exc)
        assert isinstance(exc.__cause__, ImportError)
    else:
        raise AssertionError(cls)
"""
    subprocess.run([sys.executable, "-E", "-S", "-c", code], cwd=ROOT, check=True)
