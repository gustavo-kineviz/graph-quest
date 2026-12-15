"""Linux launcher registry and Codex project hook. Only persist event metadata."""
import datetime as dt
import json
import os
from pathlib import Path
import sys
import time
import uuid

ROOT = Path(os.environ.get("AGENT_HARNESS_DIR") or Path.home()/".local/share/agent-harness")
STATES = {"SessionStart": "idle", "UserPromptSubmit": "busy", "PreToolUse": "busy",
          "PermissionRequest": "waiting", "Stop": "idle", "Interrupt": "idle",
          "SessionEnd": "ended"}


def birth(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return None if fields[0] == "Z" else fields[19]
    except (OSError, IndexError):
        return None


def save(path, row):
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(row))
    tmp.replace(path)


def register(pid, model, resume_id=""):
    folder = ROOT/"codex-live"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Reap old launcher records only after the owning process has exited.
    for old in folder.glob("*.json"):
        try:
            if time.time() - old.stat().st_mtime > 86400 and not birth(int(old.stem)):
                old.unlink(missing_ok=True)
        except (OSError, ValueError):
            continue
    token = birth(pid)
    if not token:
        return
    key = "codex-" + uuid.uuid4().hex
    # Exact resume launches have no newly created thread to match by timestamp.
    link = {}
    try:
        if resume_id and str(uuid.UUID(resume_id)) == resume_id:
            link["thread"] = resume_id
    except ValueError:
        pass
    save(folder/f"{pid}.json", dict(**link, pid=pid, birth=token, key=key, model=model,
         cwd=os.getcwd(), launchId=os.environ.get("GRAPH_QUEST_LAUNCH",""), name=os.environ.get("GRAPH_QUEST_NAME", "")[:60],
         startedAt=int(time.time()*1000), status="unknown", events=[]))


def hook(payload):
    import fcntl
    event = payload.get("hook_event_name")
    if event not in STATES:
        return
    pid = int(os.environ.get("GRAPH_QUEST_PID", "0"))
    path = ROOT/"codex-live"/f"{pid}.json"
    if not pid or not path.exists():
        return
    with (path.parent/"registry.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        row = json.loads(path.read_text())
        if birth(pid) != row["birth"]:
            return
        thread = payload.get("session_id")
        if not thread or row.get("thread", thread) != thread:
            return
        # A resumed thread keeps its map identity, independent of the new PID.
        row["key"] = "codex-" + uuid.uuid5(uuid.NAMESPACE_URL, "codex:" + thread).hex
        if not row["events"]:
            prior = ROOT/"codex-summaries"/(row["key"]+".json")
            if prior.exists():
                saved = json.loads(prior.read_text())
                for field in ("events", "turns", "calls"):
                    row[field] = saved[field]
        row["thread"] = thread
        row["status"] = STATES[event]
        row["turns"] = row.get("turns", 0) + int(event == "UserPromptSubmit")
        row["calls"] = row.get("calls", 0) + int(event == "PreToolUse")
        stamp = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        item = dict(ts=stamp, session=row["key"], cwd=row["cwd"], model=row["model"],
                    event="Stop" if event == "Interrupt" else event, provider="codex")
        if event == "PreToolUse":
            item["tool"] = str(payload.get("tool_name") or "Tool")[:80]
        row["events"] = (row["events"] + [dict(ts=stamp, who="codex",
                         text=event + (" · " + item["tool"] if "tool" in item else ""))])[-40:]
        if event == "SessionEnd" and row["turns"]:
            summary = ROOT/"codex-summaries"
            summary.mkdir(exist_ok=True, mode=0o700)
            save(summary/(row["key"]+".json"), {
                k:row[k] for k in ("key", "model", "startedAt", "turns", "calls", "events")
            })
        save(path, row)
        with (ROOT/"events.jsonl").open("a") as log:
            log.write(json.dumps(item)+"\n")


def sessions(root, only_cwd=""):
    out = {}
    folder = root/"codex-live"
    if not folder.exists():
        return out
    for path in folder.iterdir():
        if path.suffix != ".json":
            continue
        try:
            row = json.loads(path.read_text())
        except FileNotFoundError:
            continue
        if birth(row["pid"]) != row["birth"] or row["status"] == "ended":
            continue
        if only_cwd and not (row["cwd"] == only_cwd or row["cwd"].startswith(only_cwd+"/")):
            continue
        out[row["key"]] = row
    return out


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == ["launch"]:
            binary, model, resume, prompt = sys.argv[2:]
            os.environ["GRAPH_QUEST_PID"] = str(os.getpid())
            register(os.getpid(), model, resume)
            args = [] if model == "codex" else ["--model", model]
            if resume:
                args = ["resume", resume]
            elif prompt:
                args += ["--", prompt]
            os.execv(binary, [binary, *args])
        elif sys.argv[1:] and sys.argv[1] == "register":
            register(int(sys.argv[2]), sys.argv[3], sys.argv[4] if len(sys.argv)>4 else "")
        else:
            hook(json.load(sys.stdin))
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        print("Graph Quest: session metadata unavailable", file=sys.stderr)
