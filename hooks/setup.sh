#!/usr/bin/env bash
# Creates or updates the plug-in's Python environment (.venv in the plug-in directory)
# from its lockfile. --inexact keeps packages that are already there (a developer's
# environment keeps its test tools).
root="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
if ! command -v uv >/dev/null 2>&1; then
  echo "TrustChain needs uv (https://docs.astral.sh/uv/) to set up its environment." >&2
  exit 1
fi
exec uv sync --quiet --frozen --no-dev --inexact --project "$root"
