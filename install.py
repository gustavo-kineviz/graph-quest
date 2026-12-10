#!/usr/bin/env python3
"""install.py: wire hooks/record.py into a Claude Code settings file.

  python3 install.py                       # ~/.claude/settings.json (all projects)
                                           # (Windows: py install.py)
  python3 install.py --project <dir>       # <dir>/.claude/settings.json only
  python3 install.py --uninstall [...]     # remove what this added
  python3 install.py --dry-run [...]       # show the result, change nothing

Idempotent: running it twice adds nothing. Leaves your other hooks alone.
Backs up the settings file next to it (settings.json.bak-YYYYmmdd-HHMMSS).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sys
from pathlib import Path

RECORD = Path(__file__).resolve().parent / "hooks" / "record.py"
# Quoted, absolute interpreter: works with spaces in paths and where "python3" isn't on PATH (Windows).
CMD = f'"{sys.executable}" "{RECORD}"'


def ours(command: str) -> bool:
    """A hook this script added, even from a checkout that was moved or renamed:
    the command runs a hooks/record.py whose header says it is this recorder."""
    c = command.replace("\\", "/")
    if str(RECORD).replace("\\", "/") in c:
        return True
    for part in c.replace('"', " ").split():
        if part.endswith("hooks/record.py"):
            try:
                return "record.py: one Claude Code hook" in Path(part).read_text(errors="replace")[:300]
            except OSError:
                return "agent-harness/hooks/record.py" in part  # file gone: only the old default path
    return False


# matcher None = event has no matcher; "*" = every tool
EVENTS = {
    "SessionStart": None,
    "UserPromptSubmit": None,
    "PreToolUse": "*",
    "PostToolUseFailure": "*",
    "SubagentStart": None,
    "SubagentStop": None,
    "Stop": None,
    "PreCompact": None,
    "SessionEnd": None,
    "TaskCreated": None,
    "TaskCompleted": None,
    "TeammateIdle": None,
}


def strip(hooks: dict) -> dict:
    for ev in list(hooks):
        groups = []
        for g in hooks[ev]:
            g = dict(g)
            g["hooks"] = [h for h in g.get("hooks", []) if not ours(h.get("command", ""))]
            if g["hooks"]:
                groups.append(g)
        if groups:
            hooks[ev] = groups
        else:
            del hooks[ev]
    return hooks


def add(hooks: dict) -> dict:
    for ev, matcher in EVENTS.items():
        group = {"hooks": [{"type": "command", "command": CMD, "timeout": 5}]}
        if matcher:
            group = {"matcher": matcher, **group}
        hooks.setdefault(ev, []).append(group)
    return hooks


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", type=Path)
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    path = (a.project / ".claude" / "settings.json") if a.project else Path.home() / ".claude/settings.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    hooks = strip(data.get("hooks", {}))
    if not a.uninstall:
        hooks = add(hooks)
    data["hooks"] = hooks
    out = json.dumps(data, indent=2, ensure_ascii=False) + "\n"

    if a.dry_run:
        print(out)
        return
    if path.exists():
        bak = path.with_name(f"{path.name}.bak-{dt.datetime.now():%Y%m%d-%H%M%S-%f}")
        shutil.copy2(path, bak)
        print(f"backup: {bak}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(out)
    print(("removed from " if a.uninstall else "installed in ") + str(path))
    if not a.uninstall:
        print("next: start a new Claude Code session, then run: python3 viewer/server.py  (open http://127.0.0.1:47811/)")


if __name__ == "__main__":
    main()
