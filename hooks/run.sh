#!/usr/bin/env bash
# Runs `trustchain-hook <event>` from the plug-in's own environment, which the
# SessionStart hook (setup.sh) creates. Calling the installed script directly keeps the
# per-call cost low; `uv run` is the fallback if the environment is not there yet.
root="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
for exe in "$root/.venv/bin/trustchain-hook" "$root/.venv/Scripts/trustchain-hook.exe"; do
  if [ -x "$exe" ]; then
    exec "$exe" "$@"
  fi
done
exec uv run --quiet --frozen --no-dev --project "$root" trustchain-hook "$@"
