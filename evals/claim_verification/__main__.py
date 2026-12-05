"""``uv run python -m evals.claim_verification [--free-text anthropic] [--check]``.

Without options: run the ``mock`` and ``baseline`` modes and (re)write the committed
report. ``--check`` only compares the committed report with a fresh run. ``--free-text
anthropic`` runs a real model (``[llm]`` extra + credentials), caching its answers in
``--llm-cache``, and writes a separate report next to the committed one.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from evals.claim_verification.run import REPORT, build_report, evaluate, render_report


def _anthropic_report(cache_path: Path, model: str | None) -> str:  # pragma: no cover
    from core.storage import Database
    from core.verification.llm import CachedLLM, LLMEntailmentVerifier, SqlLLMCache
    from plugins.llm.anthropic import AnthropicProvider

    provider = AnthropicProvider(model) if model else AnthropicProvider()
    with Database.at(str(cache_path)) as db:
        llm = CachedLLM(provider, SqlLLMCache(db))
        run = evaluate("anthropic", free_text=LLMEntailmentVerifier(llm))
        print(f"LLM cache: {llm.hits} hit(s), {llm.misses} call(s) -> {cache_path}")
    return render_report([run])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.claim_verification")
    parser.add_argument("--free-text", choices=["default", "anthropic"], default="default")
    parser.add_argument("--check", action="store_true", help="fail if the report is stale")
    parser.add_argument("--llm-cache", type=Path, default=Path("llm_cache.sqlite"))
    parser.add_argument("--model", default=None, help="model ID for --free-text anthropic")
    args = parser.parse_args(argv)

    if args.free_text == "anthropic":  # pragma: no cover - needs a key and the network
        out = REPORT.with_name("phase3_claim_verification_anthropic.md")
        out.write_text(_anthropic_report(args.llm_cache, args.model), encoding="utf-8")
        print(f"wrote {out}")
        return 0

    fresh = build_report()
    if args.check:
        current = REPORT.read_text(encoding="utf-8") if REPORT.exists() else ""
        if current != fresh:
            print(f"{REPORT} is stale: rerun `python -m evals.claim_verification`")
            return 1
        print(f"{REPORT} is up to date")
        return 0
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(fresh, encoding="utf-8")
    print(f"wrote {REPORT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
