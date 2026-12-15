#!/usr/bin/env python3
"""record.py: one Claude Code hook for every event, one line per event.

Wire it to any hook event (see install.py). It reads the hook JSON on stdin
and appends a small, content-free record to events.jsonl:

  {"ts", "event", "session", "agent_id", "agent_type", "tool", "target", ...}

What it never stores: file contents, prompts, tool output, model answers.
Only names, paths, short command heads (secrets masked) and token counts.
That keeps the log safe to show on a screen, and small.

Token counts come from the transcript on Stop and SubagentStop:
  ctx    = tokens the model read on its last call (input + cache), i.e.
           how big the context is right now.
  out    = output tokens written during the turn / subagent run.
  calls  = model calls in the turn / subagent run.

It never blocks and never fails the session: any error is swallowed, exit 0.

Where the log goes: $AGENT_HARNESS_DIR, default ~/.local/share/agent-harness/.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

HOME = Path(os.environ.get("AGENT_HARNESS_DIR") or Path.home() / ".local/share/agent-harness")
LOG = HOME / "events.jsonl"
TAIL_BYTES = 4 * 1024 * 1024  # enough for one long turn; transcripts can be huge

SECRET_RE = re.compile(
    r"(?i)((?:token|key|secret|passw(?:or)?d|auth|bearer)[\w-]*\s*[=:]\s*(?:(?:bearer|basic|token)\s+)?|bearer\s+)\S+"
    r"|\b(?:sk|xox[abp]|ghp|gho|ntn)[-_][A-Za-z0-9_-]{8,}"
)


def mask(s: str, n: int = 90) -> str:
    s = " ".join((s or "").split())
    s = SECRET_RE.sub(lambda m: (m.group(1) or "") + "***", s)
    return s[:n]


def bash_dir(cmd: str) -> str:
    """Where a shell command works: its leading `cd`, else the first home path in it. A path only."""
    m = re.match(r"""\s*cd\s+("[^"]+"|'[^']+'|[^\s;&|)]+)""", cmd or "") or \
        re.search(r"""(?:^|[\s="'(])((?:~|/home/[^/\s]+|/Users/[^/\s]+)/[^\s;&|)"'<>]+)""", cmd or "")
    return mask(m.group(1).strip("\"'").rstrip("\\"), 160) if m else ""


def target(tool: str, ti: dict) -> str:
    """The one thing a human needs to see about a tool call."""
    if not isinstance(ti, dict):
        return ""
    if tool == "Bash":
        return mask(ti.get("description") or ti.get("command", ""))
    if tool in ("Agent", "Task"):
        return mask(f"{ti.get('subagent_type') or 'general-purpose'}: {ti.get('description', '')}")
    if tool == "SendMessage":  # session-to-session message: who, never the text
        return mask(f"to {ti.get('to', '')}")
    if tool == "Skill":
        return mask(ti.get("skill", ""))
    for k in ("file_path", "notebook_path", "path", "url", "pattern", "query"):
        if ti.get(k):
            return mask(str(ti[k]), 140)
    return ""


def usage_since_last_prompt(transcript: str | None) -> dict:
    """Token use of the current turn, read from the end of a transcript."""
    if not transcript:
        return {}
    p = Path(transcript)
    if not p.is_file():
        return {}
    with p.open("rb") as f:
        size = f.seek(0, 2)
        f.seek(max(0, size - TAIL_BYTES))
        lines = f.read().decode("utf-8", "replace").splitlines()
    out = calls = 0
    ctx = 0
    model = ""
    seen: set[str] = set()
    for line in reversed(lines):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") == "user" and not d.get("isMeta"):
            c = (d.get("message") or {}).get("content")
            # a typed prompt (string, or blocks without tool_result) ends the turn
            if isinstance(c, str) or (isinstance(c, list) and not any(
                    isinstance(b, dict) and b.get("type") == "tool_result" for b in c)):
                break
        if d.get("type") != "assistant":
            continue
        m = d.get("message") or {}
        mid = m.get("id") or d.get("uuid", "")
        if mid in seen:  # one API call can be split over several lines
            continue
        seen.add(mid)
        u = m.get("usage") or {}
        calls += 1
        out += u.get("output_tokens", 0) or 0
        if not ctx:  # the newest call holds the current context size
            ctx = sum(u.get(k, 0) or 0 for k in
                      ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            model = m.get("model", "")
    return {"ctx": ctx, "out": out, "calls": calls, "model": model} if calls else {}


def build(d: dict) -> dict:
    ev = d.get("hook_event_name", "?")
    rec = {
        "ts": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "event": ev,
        "session": (d.get("session_id") or "")[:8],
        "cwd": d.get("cwd", ""),
    }
    if d.get("agent_id"):
        rec["agent_id"] = d["agent_id"]
    if d.get("agent_type"):
        rec["agent_type"] = d["agent_type"]
    if ev in ("PreToolUse", "PostToolUseFailure"):
        tool = d.get("tool_name", "")
        rec["tool"] = tool
        rec["target"] = target(tool, d.get("tool_input") or {})
        if tool == "Bash" and (where := bash_dir((d.get("tool_input") or {}).get("command", ""))):
            rec["dir"] = where   # the folder a shell call works in, so the map can tell projects apart
        if ev == "PostToolUseFailure":
            rec["error"] = mask(str(d.get("error", "")), 160)
    elif ev in ("TaskCreated", "TaskCompleted"):
        rec["task_id"] = d.get("task_id")
        rec["task"] = mask(d.get("task_subject", ""), 120)
        rec["teammate"] = d.get("teammate_name")
    elif ev == "TeammateIdle":
        rec["teammate"] = d.get("teammate_name")
    elif ev == "SessionStart":
        rec["source"] = d.get("source")
        rec["model"] = d.get("model")
    elif ev == "SessionEnd":
        rec["reason"] = d.get("reason")
    elif ev == "PreCompact":
        rec["trigger"] = d.get("trigger")
    elif ev == "UserPromptSubmit":
        rec["chars"] = len(d.get("prompt") or "")  # size only, never the text
    if ev == "Stop":
        rec.update(usage_since_last_prompt(d.get("transcript_path")))
    elif ev == "SubagentStop":
        rec.update(usage_since_last_prompt(d.get("agent_transcript_path")))
    return {k: v for k, v in rec.items() if v not in (None, "")}


def main() -> None:
    try:
        d = json.loads(sys.stdin.read() or "{}")
        rec = build(d)
        HOME.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:  # never break the session
        try:
            HOME.mkdir(parents=True, exist_ok=True)
            with (HOME / "record_errors.log").open("a") as f:
                f.write(f"{dt.datetime.now():%F %T} {type(e).__name__}: {e}\n")
        except Exception:
            pass
    sys.exit(0)


if __name__ == "__main__":
    main()
