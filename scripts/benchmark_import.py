"""Measure fresh interpreter imports in the current environment. No API keys or network needed."""

import argparse
import json
import platform
import statistics
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

PROBE = """
import json
import sys
from time import perf_counter_ns

before = set(sys.modules)
start = perf_counter_ns()
from ask_ai import OpenAI
elapsed_ms = (perf_counter_ns() - start) / 1_000_000
modules = set(sys.modules) - before
print(json.dumps({
    "ms": elapsed_ms,
    "modules": len(modules),
    "sdks": sorted(modules & {"openai", "anthropic", "google.genai", "groq"}),
}))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=7)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    if args.runs < 1 or not (args.root / "ask_ai" / "__init__.py").is_file():
        parser.error("Use a positive run count and the root of an AskAI checkout.")
    installed = {}
    for package in ("openai", "anthropic", "google-genai", "groq"):
        try:
            installed[package] = version(package)
        except PackageNotFoundError:
            installed[package] = None
    samples = [
        json.loads(subprocess.check_output([sys.executable, "-E", "-c", PROBE], cwd=args.root))
        for _ in range(args.runs)
    ]
    print(json.dumps({
        "python": platform.python_version(),
        "platform": platform.system(),
        "installed": installed,
        "median_ms": statistics.median(s["ms"] for s in samples),
        "samples": samples,
    }, indent=2))


if __name__ == "__main__":
    main()
