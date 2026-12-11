#!/usr/bin/env python3
"""summary.py: what happened, read from events.jsonl. The baseline before any UI.

  python3 summary.py              # last 7 days
  python3 summary.py --days 1
  python3 summary.py --tail 30    # last 30 raw events, one line each
  python3 summary.py --red 200000 # what counts as an oversized context
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from collections import Counter, defaultdict
from pathlib import Path

HOME = Path(os.environ.get("AGENT_HARNESS_DIR") or Path.home() / ".local/share/agent-harness")
LOG = HOME / "events.jsonl"


def load(days: float) -> list[dict]:
    if not LOG.exists():
        return []
    since = dt.datetime.now().astimezone() - dt.timedelta(days=days)
    out = []
    for line in LOG.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
            if dt.datetime.fromisoformat(r["ts"]) >= since:
                out.append(r)
        except (ValueError, KeyError):
            continue
    return out


def k(n: int) -> str:
    return f"{n / 1e6:.1f}M" if n >= 1_000_000 else f"{n / 1000:.0f}k" if n >= 1000 else str(n)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=7)
    ap.add_argument("--tail", type=int)
    ap.add_argument("--red", type=int, default=250_000, help="context size that counts as too big (default 250000)")
    a = ap.parse_args()
    ev = load(a.days if not a.tail else 3650)

    if a.tail:
        for r in ev[-a.tail:]:
            who = r.get("agent_type") or "main"
            what = r.get("tool", "") + (" " + r["target"] if r.get("target") else "")
            extra = f" ctx={k(r['ctx'])} out={k(r['out'])}" if "ctx" in r else ""
            print(f"{r['ts'][11:19]} {r['session']} {who:<14} {r['event']:<18} {what}{extra}")
        return

    if not ev:
        print(f"no events in the last {a.days:g} days ({LOG})")
        return

    sessions = defaultdict(lambda: {"turns": 0, "max_ctx": 0, "out": 0, "tools": 0, "compacts": 0, "cwd": "",
                                    "reread": 0, "last_ctx": 0, "red_turns": 0})
    agents = Counter()
    agent_out = Counter()
    tools = Counter()
    fails = Counter()
    errors = Counter()
    for r in ev:
        s = sessions[r["session"]]
        s["cwd"] = s["cwd"] or r.get("cwd", "")
        e = r["event"]
        if e == "Stop":
            s["turns"] += 1
            s["max_ctx"] = max(s["max_ctx"], r.get("ctx", 0))
            s["out"] += r.get("out", 0)
            # Every API call re-sends the whole context (mostly as cache reads). Estimate the turn's
            # re-read as its calls x the context midway between the last turn's end and this one's.
            ctx = r.get("ctx", 0)
            if ctx:
                s["reread"] += r.get("calls", 1) * (ctx + (s["last_ctx"] or ctx)) // 2
                s["last_ctx"] = ctx
                if ctx >= a.red:
                    s["red_turns"] += 1
        elif e == "PreToolUse":
            s["tools"] += 1
            tools[r.get("tool", "?")] += 1
        elif e == "PreCompact":
            s["compacts"] += 1
            s["last_ctx"] = 0
        elif e == "SubagentStart":
            agents[r.get("agent_type", "?")] += 1
        elif e == "SubagentStop":
            agent_out[r.get("agent_type", "?")] += r.get("out", 0)
        elif e == "PostToolUseFailure":
            fails[r.get("tool", "?")] += 1
            errors[(r.get("tool", "?"), " ".join((r.get("error") or "").split())[:70])] += 1

    print(f"== last {a.days:g} days: {len(ev)} events, {len(sessions)} sessions ==\n")
    total = sum(s["reread"] for s in sessions.values())
    late = sum(s["reread"] for s in sessions.values() if s["red_turns"])
    reds = [s for s in sessions.values() if s["red_turns"]]
    print("tokens")
    print(f"  output {k(sum(s['out'] for s in sessions.values()))}, context re-read ~{k(total)} (estimate)")
    if reds:
        print(f"  {len(reds)} sessions went past {k(a.red)} context, {sum(1 for s in reds if not s['compacts'])} of them never compacted;"
              f" they hold {late * 100 // max(total, 1)}% of the re-read")
    print()
    print("sessions (most context re-read first)")
    for sid, s in sorted(sessions.items(), key=lambda x: -x[1]["reread"])[:10]:
        flag = f"  <- {s['red_turns']} turns past {k(a.red)}" if s["red_turns"] else ""
        print(f"  {sid}  turns={s['turns']:<3} tools={s['tools']:<4} max_ctx={k(s['max_ctx']):<5} "
              f"reread={k(s['reread']):<6} out={k(s['out']):<5} compacts={s['compacts']}  {Path(s['cwd']).name}{flag}")
    print("\nagents called")
    for name, n in agents.most_common() or [("(none)", 0)]:
        print(f"  {name:<20} {n:>3}x  out={k(agent_out[name])}")
    print("\ntools used")
    print("  " + ", ".join(f"{t} {n}" for t, n in tools.most_common(10)))
    if fails:
        print("\ntool failures")
        print("  " + ", ".join(f"{t} {n}" for t, n in fails.most_common()))
        rep = [(t, e, n) for (t, e), n in errors.most_common(5) if n > 1]
        if rep:
            print("\nrepeated failures (each one is an extra turn)")
            for t, e, n in rep:
                print(f"  {n:>3}x {t}: {e or '(no message)'}")


if __name__ == "__main__":
    main()
