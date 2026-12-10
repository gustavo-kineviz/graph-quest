#!/usr/bin/env bash
# Open Agent Swarm in its own app window (Linux, macOS). Starts the server if it isn't up.
# Settings come from ~/.config/agent-harness/config.json (README "Make it yours").
#   AGENT_HARNESS_PORT     default 47811 (match "port" in config.json if you changed it)
#   AGENT_HARNESS_BROWSER  a Chromium-family browser to use for the app window
# Windows: run `py viewer\server.py` and open http://127.0.0.1:47811/ in your browser.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
port="${AGENT_HARNESS_PORT:-47811}"
url="http://127.0.0.1:$port/"

if ! curl -fs -o /dev/null --max-time 1 "$url"; then
  logdir="${AGENT_HARNESS_DIR:-$HOME/.local/share/agent-harness}"
  mkdir -p "$logdir"
  nohup python3 "$here/server.py" --port "$port" >>"$logdir/viewer.log" 2>&1 &
  for _ in $(seq 20); do curl -fs -o /dev/null --max-time 1 "$url" && break; sleep 0.2; done
fi

if [ "$(uname)" = "Darwin" ]; then
  for app in "Google Chrome" "Chromium" "Brave Browser" "Microsoft Edge"; do
    if open -Ra "$app" 2>/dev/null; then exec open -na "$app" --args --app="$url" --window-size=1100,850; fi
  done
  exec open "$url"
fi

browser="${AGENT_HARNESS_BROWSER:-$(command -v google-chrome || command -v chromium || command -v chromium-browser || command -v brave-browser || true)}"
if [ -n "$browser" ]; then
  exec "$browser" --app="$url" --window-size=1100,850 >/dev/null 2>&1
fi
exec xdg-open "$url"
