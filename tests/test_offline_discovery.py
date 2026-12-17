"""A core-only install must be enough to choose an integration."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ask_ai import OpenAI, OpenAICompatibleProvider
from ask_ai.cli import PROVIDER_MAP

ROOT = Path(__file__).resolve().parents[1]


def offline(*args, expected=0):
    result = subprocess.run(
        [sys.executable, "-E", "-S", "-m", "ask_ai", "--list-providers", *args],
        cwd=ROOT, capture_output=True, text=True,
        env={**os.environ, "OPENAI_API_KEY": "test-key-must-never-appear"},
    )
    assert "test-key-must-never-appear" not in result.stdout + result.stderr
    assert result.returncode == expected, result.stderr
    return result.stdout


def test_core_only_cli_lists_every_selectable_provider_and_correct_extras():
    inventory = json.loads(offline("--json"))
    assert set(inventory) == set(PROVIDER_MAP)
    openai_extra = {
        "openai", "azure", "openrouter", "deepseek", "together", "fireworks", "cerebras", "nvidia", "sambanova",
        "cloudflare", "huggingface", "cohere", "bedrock", "deepinfra", "xai", "mistral", "ollama",
    }
    for name, cls in PROVIDER_MAP.items():
        item = inventory[name]
        assert item["extra"] == ("openai" if name in openai_extra else name)
        if name == "ollama":
            assert item["api_key_env"] == ""
        else:
            assert item["api_key_env"] == cls._get_api_key_env_var(object.__new__(cls))
        assert item["capabilities"] == cls.declared_capabilities.to_dict()
        assert item["capabilities"]["text"] is True
    assert inventory["azure"]["api_key_env"] == "AZURE_OPENAI_API_KEY"
    assert inventory["google"]["capabilities"]["vision"] is False
    assert inventory["openrouter"]["capabilities"]["image_generation"] is True


def test_offline_table_supports_choosing_one_provider():
    output = offline("--provider", "groq")
    assert "GROQ_API_KEY" in output and "askai-python[groq]" in output
    assert "OPENAI_API_KEY" not in output
    assert "AZURE_OPENAI_ENDPOINT" in offline("--provider", "azure")
    assert "CLOUDFLARE_ACCOUNT_ID" in offline("--provider", "cloudflare")
    assert "AWS_REGION" in offline("--provider", "bedrock")
    assert "no API key" in offline("--provider", "ollama")


@pytest.mark.parametrize("options", [["hello"], ["--stream"], ["--temp", "0"], ["--output", "unused"]])
def test_offline_listing_rejects_request_options(options):
    assert offline(*options, expected=2) == ""


def test_compatible_endpoint_has_distinct_conservative_declaration():
    assert OpenAI.declared_capabilities.audio_generation
    assert OpenAICompatibleProvider.declared_capabilities.streaming
    assert not OpenAICompatibleProvider.declared_capabilities.audio_generation
    assert not OpenAICompatibleProvider.declared_capabilities.structured_output
