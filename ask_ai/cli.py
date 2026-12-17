import argparse
import json
import sys
from pathlib import Path
from typing import Optional, TypedDict

from . import (
    NVIDIA,
    XAI,
    Anthropic,
    AskAIError,
    Azure,
    Bedrock,
    Cerebras,
    Cloudflare,
    Cohere,
    DeepInfra,
    DeepSeek,
    Fireworks,
    Google,
    Groq,
    HuggingFace,
    Mistral,
    Ollama,
    OpenAI,
    OpenRouter,
    SambaNova,
    Together,
    __version__,
)
from .base import BaseProvider

PROVIDER_MAP: dict[str, type[BaseProvider]] = {
    "openai": OpenAI,
    "groq": Groq,
    "google": Google,
    "openrouter": OpenRouter,
    "azure": Azure,
    "anthropic": Anthropic,
    "deepseek": DeepSeek,
    "together": Together,
    "fireworks": Fireworks,
    "cerebras": Cerebras,
    "nvidia": NVIDIA,
    "sambanova": SambaNova,
    "cloudflare": Cloudflare,
    "huggingface": HuggingFace,
    "cohere": Cohere,
    "bedrock": Bedrock,
    "deepinfra": DeepInfra,
    "xai": XAI,
    "mistral": Mistral,
    "ollama": Ollama,
}


class _ProviderInfo(TypedDict):
    extra: str
    api_key_env: str
    capabilities: dict[str, bool]


def _list_providers(selected: Optional[str], as_json: bool) -> None:
    providers: dict[str, _ProviderInfo] = {
        name: {
            "extra": provider._sdk_extra,
            "api_key_env": provider._api_key_env,
            "capabilities": provider.declared_capabilities.to_dict(),
        }
        for name, provider in sorted(PROVIDER_MAP.items())
        if selected is None or selected == name
    }
    if as_json:
        print(json.dumps(providers, indent=2))
        return
    print("CLI providers and declared features (offline)")
    for name, data in providers.items():
        credential = data["api_key_env"] or "no API key"
        print(f"{name:<11} askai-python[{data['extra']}]  {credential}")
        features = data["capabilities"]
        print(" " * 12 + ", ".join(k for k, enabled in features.items() if enabled))
        if name == "azure":
            print(" " * 12 + "Set AZURE_OPENAI_ENDPOINT. Choose the deployment with")
            print(" " * 12 + "AZURE_OPENAI_DEPLOYMENT_NAME or --model.")
        if name == "cloudflare":
            print(" " * 12 + "Set CLOUDFLARE_ACCOUNT_ID and choose a model with --model.")
        if name == "bedrock":
            print(" " * 12 + "Set AWS_REGION or AWS_DEFAULT_REGION and choose a model with --model.")
        if name == "ollama":
            print(" " * 12 + "Use a local Ollama server and choose an installed model with --model.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="ask-ai CLI: Ask AI anything directly from your terminal."
    )
    parser.add_argument("query", nargs="?", help="The text query to ask the AI.")
    parser.add_argument(
        "--provider", "-p",
        default=None,
        choices=list(PROVIDER_MAP.keys()),
        help="The AI provider to use (default: openai)."
    )
    parser.add_argument(
        "--list-providers", action="store_true",
        help="Show available CLI integrations, installation extras and key variable names offline.",
    )
    parser.add_argument("--model", "-m", help="Model ID or deployment. Required when the provider has no default.")
    parser.add_argument("--output-type", choices=("image", "audio"), help="Explicitly generate media.")
    parser.add_argument("--media-model", help="Model or deployment for explicit media generation.")
    parser.add_argument("--output", type=Path, help="New media file. Existing files are never replaced.")
    parser.add_argument("--temp", type=float, help="Temperature setting.")
    parser.add_argument("--system", "-s", help="System prompt.")
    parser.add_argument("--json", action="store_true", help="Request JSON output or print the provider list as JSON.")
    parser.add_argument("--stream", action="store_true", help="Enable streaming output.")
    parser.add_argument("--version", "-v", action="version", version=f"ask-ai {__version__}")

    args = parser.parse_args()

    if args.list_providers:
        options = (args.query, args.model, args.temp, args.system, args.output_type, args.media_model, args.output)
        if args.stream or any(value is not None for value in options):
            parser.error("--list-providers only accepts --provider and --json.")
        _list_providers(args.provider, args.json)
        return

    args.provider = args.provider or "openai"
    if not args.query:
        parser.print_help()
        sys.exit(0)

    if args.output_type or args.media_model or args.output:
        if not (args.output_type and args.media_model and args.output) or args.stream or args.json:
            parser.error("Use --output-type, --media-model and --output together without --stream or --json.")
        if args.output.exists():
            parser.error(f"File already exists: {args.output}")

    provider_class = PROVIDER_MAP.get(args.provider.lower())
    if not provider_class:
        print(f"Error: Provider '{args.provider}' not found.")
        sys.exit(1)

    ai = None
    try:
        # Init provider
        init_kwargs = {}
        if args.model:
            init_kwargs["model"] = args.model

        ai = provider_class(**init_kwargs)

        # Build ask kwargs
        ask_kwargs: dict[str, object] = {}
        if args.output_type:
            ask_kwargs.update(output_type=args.output_type, media_model=args.media_model)
        if args.temp is not None:
            ask_kwargs["temperature"] = args.temp
        if args.system:
            ask_kwargs["system_message"] = args.system
        if args.json:
            ask_kwargs["json"] = True

        # Stream or regular
        if args.stream:
            for chunk in ai.ask_stream(args.query, **ask_kwargs):
                print(chunk, end="", flush=True)
            print()  # newline at end
        else:
            response = ai.ask(args.query, **ask_kwargs)

            if response.media:
                if args.output is None:
                    raise AskAIError("Received unexpected media. No file was written.")
                with args.output.open("xb") as output:
                    output.write(response.media.bytes)
                print(f"Saved to {args.output}")
            elif args.json:
                print(json.dumps(response.json, indent=2, ensure_ascii=False))
            else:
                print(response.text)

    except AskAIError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nInterrupted.")
        sys.exit(130)
    except Exception as e:
        print(f"Unexpected Error: {e}", file=sys.stderr)
        sys.exit(1)
    finally:
        close = getattr(ai, "close", None)
        if callable(close):
            close()


if __name__ == "__main__":
    main()
