"""``uv run python -m evals.claim_verification --cases DIR --packs DIR --report PATH``.

``--cases`` holds the labelled cases (``<group>/*.json``), ``--packs`` the verification
packs they are audited with. Without options the ``mock`` and ``baseline`` modes run and
the report is (re)written. ``--check`` only compares an existing report with a fresh
run. ``--free-text anthropic`` runs a real model (``[llm]`` extra + credentials),
caching its answers in ``--llm-cache``, and writes a separate report next to the other.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from core.verification.pack import PackRegistry
from evals.claim_verification.dataset import Case, load_cases
from evals.claim_verification.run import build_report, evaluate, render_report


def _anthropic_report(
    cases: Sequence[Case], packs: PackRegistry, label: str, cache_path: Path, model: str | None
) -> str:  # pragma: no cover - needs a key and the network
    from core.storage import Database
    from core.verification.llm import CachedLLM, LLMEntailmentVerifier, SqlLLMCache
    from plugins.llm.anthropic import AnthropicProvider

    provider = AnthropicProvider(model) if model else AnthropicProvider()
    with Database.at(str(cache_path)) as db:
        llm = CachedLLM(provider, SqlLLMCache(db))
        run = evaluate("anthropic", cases, packs, free_text=LLMEntailmentVerifier(llm))
        print(f"LLM cache: {llm.hits} hit(s), {llm.misses} call(s) -> {cache_path}")
    return render_report([run], label)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.claim_verification")
    parser.add_argument("--cases", type=Path, required=True, help="labelled cases directory")
    parser.add_argument("--packs", type=Path, required=True, help="verification packs directory")
    parser.add_argument("--report", type=Path, required=True, help="report file to write")
    parser.add_argument("--free-text", choices=["default", "anthropic"], default="default")
    parser.add_argument("--check", action="store_true", help="fail if the report is stale")
    parser.add_argument("--llm-cache", type=Path, default=Path("llm_cache.sqlite"))
    parser.add_argument("--model", default=None, help="model ID for --free-text anthropic")
    args = parser.parse_args(argv)

    for flag, path in (("--cases", args.cases), ("--packs", args.packs)):
        if not path.is_dir():
            print(f"error: {flag}: no directory at {path}", file=sys.stderr)
            return 2
    cases = load_cases(args.cases)
    packs = PackRegistry.from_dir(args.packs)
    label = args.cases.as_posix()
    report: Path = args.report

    if args.free_text == "anthropic":  # pragma: no cover - needs a key and the network
        out = report.with_name(f"{report.stem}_anthropic{report.suffix}")
        out.write_text(
            _anthropic_report(cases, packs, label, args.llm_cache, args.model), encoding="utf-8"
        )
        print(f"wrote {out}")
        return 0

    fresh = build_report(cases, packs, label)
    if args.check:
        current = report.read_text(encoding="utf-8") if report.exists() else ""
        if current != fresh:
            print(f"{report} is stale: rerun `python -m evals.claim_verification`")
            return 1
        print(f"{report} is up to date")
        return 0
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(fresh, encoding="utf-8", newline="\n")
    print(f"wrote {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
