#!/usr/bin/env python3
"""server.py: serve the live agent map for events.jsonl.

  python3 viewer/server.py [--port 47811] [--titles DIR]

GET /            the page (index.html)
GET /static/...  the kineviz.gl map bundle (build: cd viewer/map && npm run build)
GET /stream      Server-Sent Events: recent history, then each new line as it lands
GET /agents?cwd= agent definitions (.claude/agents/*.md) for a project + ~/.claude/agents
GET /title/<id>  optional session title, read from --titles DIR (one file per
                 full session id; the 8-char prefix in the log is matched)

GET /config      what the page needs from config.json (models, end command, extra tabs)
GET /cards       side-panel cards from the extras add-on, if any
GET /sprites/... your characters (config "sprites_dir")
GET /extras/<tab id>.js  an extra tab's bundle (config "extras_dir")
GET /sessions    live Claude Code sessions from ~/.claude/sessions/*.json
                 (name, pid, status busy|idle|waiting, terminal it runs in)
GET /chat/<id>   recent messages of one session, read from its transcript on demand
POST /focus/<id> raise the terminal window of a session (wmctrl)
POST /send/<id>  type a reply into the session's kitty window (kitty remote control) or tmux pane;
                 while it works Claude Code queues it for when it can read it
POST /stop/<id>  press Esc in it: interrupts the current turn
POST /new        open a new kitty window (minimized) running claude {model, cwd, name}
POST /end/<id>   type the end command (config "end_command", e.g. /exit) into it, then /exit once it finishes
                 (body {"close": false} keeps the window open)
POST /upload/<id> save a dropped/pasted file (raw body, X-Filename) under
                 uploads/YYYY-MM-DD/ and return its path for the reply
messages.jsonl   {ts, from, to, via, text} lines: messages between sessions, streamed as PeerMessage

Binds to 127.0.0.1 only. Stdlib only. events.jsonl holds metadata only; /chat
reads conversation text on demand and never stores it. /chat shows
conversations and /send types into them. POST and /chat need the local token (HOME/local_token, 0600, kept across restarts)
embedded in the page, and a matching Host/Origin, so another web page cannot
drive it.

Remote (phone) access, opt-in: --remote-host HOST:PORT names the address a
reverse proxy (tailscale serve) forwards as Host. Requests with that Host get
the page without the token; the page asks for a PIN, POST /unlock trades it for
a key kept in the phone's localStorage, and every other route except /static
needs that key (X-Swarm-Token header, or ?k= for the EventSource). Set the PIN
with --set-pin (asked on the terminal, stored hashed); setting a new PIN
revokes every key. 5 wrong PINs lock /unlock for 15 minutes. Optional
--remote-login: also require this Tailscale-User-Login header.
Without --remote-host nothing beyond localhost is accepted.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import html
import threading
import datetime as dt
import json
import os
import secrets
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOME = Path(os.environ.get("AGENT_HARNESS_DIR") or Path.home() / ".local/share/agent-harness")
LOG = HOME / "events.jsonl"
PEERS = HOME / "messages.jsonl"   # {ts, from, to, via, text}: messages between sessions
BACKFILL_BYTES = 3 * 1024 * 1024
BACKFILL_HOURS = 6
TITLES: Path | None = None


def _local_token() -> str:
    """Token for the local page, kept across restarts (an open tab keeps working). 0600 file."""
    f = HOME / "local_token"
    try:
        t = f.read_text().strip()
        if len(t) == 32:
            return t
    except OSError:
        pass
    t = secrets.token_hex(16)
    HOME.mkdir(parents=True, exist_ok=True)
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(t)
    return t


TOKEN = _local_token()
END_COMMAND = ""   # e.g. "/session-end": what the End session button types
PORT = 47811
REMOTE_HOST = ""   # e.g. "box.tailnet.ts.net:8462": Host header the proxy forwards
REMOTE_LOGIN = ""  # optional Tailscale-User-Login that must match
PIN_FILE = HOME / "remote_pin"        # "salt_hex$hash_hex" (pbkdf2-sha256)
SECRET_FILE = HOME / "remote_secret"  # random bytes; key = HMAC(secret, pin record)
LOCK = threading.Lock()
FAILS: list[float] = []                # times of recent wrong PINs
CLAUDE = Path.home() / ".claude"

# ------------------------------------------------------------ personal config
# Everything that differs between users lives in one JSON file outside the repo
# (README: "Make it yours"). Command-line flags win over it.
CONFIG_FILE = Path(os.environ.get("AGENT_HARNESS_CONFIG") or Path.home() / ".config/agent-harness/config.json")
DEFAULT_MODELS = [
    {"id": "claude-opus-5-5", "label": "Opus 5.5"},
    {"id": "claude-sonnet-5-5", "label": "Sonnet 5.5"},
    {"id": "claude-haiku-5-5", "label": "Haiku 5.5"},
]


def _load_config() -> dict:
    try:
        d = json.loads(CONFIG_FILE.read_text())
        return d if isinstance(d, dict) else {}
    except FileNotFoundError:
        return {}
    except ValueError as e:
        print(f"warning: {CONFIG_FILE} is not valid JSON ({e}); using defaults", flush=True)
        return {}


def _pack_ids() -> list[str]:
    ids = sorted(d.name for d in PACKS_DIR.iterdir() if (d / "manifest.json").is_file()) if PACKS_DIR.is_dir() else []
    return sorted(ids, key=lambda i: i != "ninja-adventure")   # the full cast first


def _sprite_packs() -> dict:
    """Character packs for the page menu: your own folder first (if any), the bundled ones, then all mixed."""
    packs = []
    if SPRITES_DIR and (SPRITES_DIR / "manifest.json").is_file():
        packs.append({"id": "custom", "title": "My sprites (sprites_dir)"})
    for pid in _pack_ids():
        c = PACKS_DIR / pid / "CREDITS.md"
        first = c.read_text().splitlines()[0].lstrip("# ").strip() if c.is_file() else pid
        packs.append({"id": pid, "title": first})
    if len(_pack_ids()) > 1:
        packs.append({"id": "mixed", "title": "All packs (mixed)"})
    ids = [p["id"] for p in packs]
    default = SPRITE_PACK if SPRITE_PACK in ids else ("custom" if "custom" in ids else ("ninja-adventure" if "ninja-adventure" in ids else (ids[0] if ids else "")))
    return {"packs": packs, "default": default}


def _mixed_manifest() -> dict:
    """Every bundled pack in one manifest; each entry carries its own url (names can repeat across packs)."""
    from urllib.parse import quote
    out = {}
    for pid in _pack_ids():
        try:
            man = json.loads((PACKS_DIR / pid / "manifest.json").read_text())
        except (OSError, ValueError):
            continue
        for name, e in man.items():
            if isinstance(e, dict) and name != "SummonFx":
                out[name if name not in out else f"{name} ({pid})"] = {**e, "url": f"/sprites/{pid}/{quote(name)}.png"}
    return out


def _dir(v) -> Path | None:
    return Path(os.path.expanduser(v)) if isinstance(v, str) and v.strip() else None


CFG = _load_config()
MODELS = [m for m in (CFG.get("models") or DEFAULT_MODELS) if isinstance(m, dict) and m.get("id")]
SPRITES_DIR = _dir(CFG.get("sprites_dir")) or Path.home() / ".config/agent-harness/sprites"
PACKS_DIR = HERE.parent / "sprites"   # bundled CC0 character packs, one folder each (manifest.json + strips)
SPRITE_PACK = CFG.get("sprite_pack") or ""   # default pack id; empty = your sprites_dir if it has a manifest, else ninja-adventure
EXTRAS_DIR = _dir(CFG.get("extras_dir"))
CTX_WARN = int(CFG.get("ctx_warn") or 150_000)   # context (tokens) where the map's gauge turns amber
CTX_RED = int(CFG.get("ctx_red") or 250_000)     # ...and red, with Compact suggested
TERMINAL_CFG = CFG.get("terminal") or ""   # kitty | tmux | wt; empty = first one installed (new_chat)
EXTRA_ROUTES: dict = {}
EXTRA_TABS: list[dict] = []
_EXTRAS = None


def load_extras() -> None:
    """Optional add-ons: a folder with extras.py exposing ROUTES, TABS, cards(), start().
    Tabs are browser bundles served from that folder at /extras/<script>."""
    global _EXTRAS
    if not EXTRAS_DIR or not (EXTRAS_DIR / "extras.py").is_file():
        return
    import importlib.util
    spec = importlib.util.spec_from_file_location("agent_swarm_extras", EXTRAS_DIR / "extras.py")
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception as e:  # noqa: BLE001
        print(f"warning: extras failed to load: {e}", flush=True)
        return
    _EXTRAS = mod
    EXTRA_ROUTES.update(getattr(mod, "ROUTES", {}))
    EXTRA_TABS.extend(t for t in getattr(mod, "TABS", []) if (EXTRAS_DIR / t.get("script", "")).is_file())
    if hasattr(mod, "start"):
        try:
            mod.start()
        except Exception as e:  # noqa: BLE001 - a broken add-on must not stop the viewer
            print(f"warning: extras start() failed: {e}", flush=True)


def _extras_cards() -> list[dict]:
    try:
        return _EXTRAS.cards() if _EXTRAS and hasattr(_EXTRAS, "cards") else []
    except Exception:  # noqa: BLE001
        return []
UPLOADS = HOME / "uploads"
MAX_UPLOAD = 50 * 1024 * 1024


# Only show sessions whose folder is inside this path (demos: hides every other session).
ONLY_CWD = os.environ.get("AGENT_HARNESS_ONLY_CWD", "").rstrip("/")


def _shown(ev: str) -> bool:
    if not ONLY_CWD:
        return True
    try:
        d = json.loads(ev)
    except ValueError:
        return False
    if d.get("cwd"):
        return d["cwd"] == ONLY_CWD or d["cwd"].startswith(ONLY_CWD + "/")
    return d.get("session") in live_sessions()   # peer messages carry no cwd


def _alive(pid: int) -> bool:
    """Is this process running? Never signals it: on Windows os.kill(pid, 0) is not a probe,
    it sends CTRL_C_EVENT / terminates, which would kill the user's sessions."""
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except PermissionError:
            return True
        except OSError:
            return False
    import ctypes
    k = ctypes.windll.kernel32  # type: ignore[attr-defined]
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    ok = k.GetExitCodeProcess(h, ctypes.byref(code))
    k.CloseHandle(h)
    return bool(ok) and code.value == 259  # STILL_ACTIVE


def live_sessions() -> dict[str, dict]:
    """sid8 -> live session info, from Claude Code's own session files."""
    out = {}
    for f in (CLAUDE / "sessions").glob("*.json"):
        try:
            d = json.loads(f.read_text())
            pid = int(d["pid"])
            if not _alive(pid):
                continue
        except (ValueError, KeyError, OSError):
            continue
        term, kitty = ("background", 0) if d.get("kind") == "bg" else terminal_of(pid)
        if ONLY_CWD and not (d.get("cwd", "") == ONLY_CWD or d.get("cwd", "").startswith(ONLY_CWD + "/")):
            continue
        out[d["sessionId"][:8]] = {
            "sessionId": d["sessionId"], "pid": pid, "name": d.get("name", ""), "status": d.get("status", ""),
            "cwd": d.get("cwd", ""), "kind": d.get("kind", ""), "terminal": term, "kittyPid": kitty,
            "startedAt": d.get("startedAt", 0),
            # `claude --bg` session nobody is attached to: its window was closed, the daemon keeps it running
            "detached": d.get("kind") == "bg" and bool(d.get("unwatched")), "jobId": d.get("jobId", ""),
            "canSend": (bool(kitty) and kitty_socket_ok(kitty)) or (term == "tmux" and tmux_pane(pid) is not None),
        }
    return out


IS_LINUX = sys.platform.startswith("linux")
IS_MAC = sys.platform == "darwin"
IS_WIN = os.name == "nt"


def _parent(pid: int) -> tuple[int, str]:
    """(parent pid, process name). Linux reads /proc; macOS asks ps; Windows: unknown."""
    if IS_LINUX:
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            comm = stat[stat.index("(") + 1: stat.rindex(")")]
            return int(stat[stat.rindex(")") + 2:].split()[1]), comm
        except (OSError, ValueError, IndexError):
            return 0, ""
    if IS_WIN:
        return 0, ""
    try:
        out = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True, timeout=3).stdout.strip()
        ppid, _, comm = out.partition(" ")
        return int(ppid), os.path.basename(comm.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0, ""


def _name(pid: int) -> str:
    if IS_LINUX:
        try:
            return Path(f"/proc/{pid}/comm").read_text().strip()
        except OSError:
            return ""
    return _parent(pid)[1]


def terminal_of(pid: int) -> tuple[str, int]:
    """Walk up from the claude process to the terminal that hosts it -> (kind, kitty pid)."""
    p, shells = pid, ("bash", "zsh", "fish", "sh", "dash", "node", "claude", "login", "sudo", "su")
    first = ""   # nearest non-shell ancestor: the terminal app when it isn't one we drive
    for _ in range(12):
        p, _ = _parent(p)
        if p <= 1:
            break
        comm = _name(p)
        if comm == "kitty":
            return "kitty", p
        if comm.startswith("tmux"):  # "tmux: server"; also reached from ssh, the server is detached
            return "tmux", 0
        if comm == "sshd":
            return "ssh", 0
        if comm and not first and comm not in shells:
            first = comm
    return first or "other", 0


def tmux(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["tmux", *args], input=stdin, capture_output=True, text=True, timeout=5)


def tmux_pane(pid: int) -> str | None:
    """The tmux pane (%N) whose shell is an ancestor of the claude pid."""
    try:
        r = tmux("list-panes", "-a", "-F", "#{pane_pid} #{pane_id}")
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode:
        return None
    panes = dict(line.split(" ", 1) for line in r.stdout.split("\n") if " " in line)
    p = pid
    for _ in range(12):
        if str(p) in panes:
            return panes[str(p)]
        p, _ = _parent(p)
        if p <= 1:
            break
    return None


def kitty_addr(kpid: int) -> str:
    """Where kitty listens. Linux: abstract socket; macOS/BSD: a file in /tmp (README "kitty")."""
    return f"unix:@kitty-{kpid}" if IS_LINUX else f"unix:/tmp/kitty-{kpid}"


def kitty_socket_ok(kpid: int) -> bool:
    if not IS_LINUX:
        return Path(f"/tmp/kitty-{kpid}").exists()
    try:
        with open("/proc/net/unix") as f:
            return f"@kitty-{kpid}" in f.read()
    except OSError:
        return False


def kitty(kpid: int, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["kitty", "@", "--to", kitty_addr(kpid), *args], input=stdin,
                          capture_output=True, text=True, timeout=5)


def kitty_window(kpid: int, pid: int) -> int | None:
    """The kitty window id whose processes include the claude pid."""
    r = kitty(kpid, "ls")
    if r.returncode:
        return None
    for osw in json.loads(r.stdout):
        for tab in osw.get("tabs", []):
            for w in tab.get("windows", []):
                pids = {w.get("pid")} | {fp.get("pid") for fp in w.get("foreground_processes", [])}
                if pid in pids:
                    return w["id"]
    return None


def chat_items(session_id: str, limit: int = 40) -> dict:
    """Recent typed prompts and Claude's text replies, plus what is pending."""
    files = list((CLAUDE / "projects").glob(f"*/{session_id}.jsonl"))
    if not files:
        return {"items": [], "pending": None}
    with files[0].open("rb") as f:
        size = f.seek(0, 2)
        f.seek(max(0, size - 2_000_000))
        lines = f.read().decode("utf-8", "replace").splitlines()[1:]
    items, open_tools = [], {}
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("isSidechain"):
            continue
        m = d.get("message") or {}
        c = m.get("content")
        ts = d.get("timestamp", "")
        if d.get("type") == "user" and not d.get("isMeta"):
            if isinstance(c, list):
                for b in c:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        open_tools.pop(b.get("tool_use_id"), None)
                c = " ".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
            if isinstance(c, str) and c.strip() and not c.lstrip().startswith(("<command-", "<local-command", "<system-reminder", "<task-notification")):
                items.append({"who": "you", "text": c.strip()[:4000], "ts": ts})
        elif d.get("type") == "assistant" and isinstance(c, list):
            for b in c:
                if b.get("type") == "text" and b.get("text", "").strip():
                    items.append({"who": "claude", "text": b["text"].strip()[:6000], "ts": ts})
                elif b.get("type") == "tool_use":
                    open_tools[b.get("id")] = {"name": b.get("name"), "input": json.dumps(b.get("input"), ensure_ascii=False)[:1500]}
    pending = list(open_tools.values())[-1] if open_tools else None
    return {"items": items[-limit:], "pending": pending}


def _as_event(line: str, peer: bool) -> str:
    """Peer-message lines become events the page can apply like any other."""
    if not peer:
        return line
    m = json.loads(line)
    return json.dumps({"ts": m["ts"], "event": "PeerMessage", "session": m["from"], "to": m["to"],
                       "via": m.get("via", ""), "text": m.get("text", "")}, ensure_ascii=False)


def _tail(path: Path, nbytes: int) -> tuple[list[str], int]:
    if not path.is_file():
        return [], 0
    with path.open("rb") as f:
        size = f.seek(0, 2)
        start = max(0, size - nbytes)
        f.seek(start)
        data = f.read()
    end = data.rfind(b"\n") + 1
    lines = data[:end].decode("utf-8", "replace").splitlines()
    return (lines[1:] if start else lines), start + end


def recent_lines() -> tuple[list[str], dict]:
    """Events and peer messages from the last BACKFILL_HOURS, oldest first, and where to tail from."""
    cutoff = dt.datetime.now().astimezone() - dt.timedelta(hours=BACKFILL_HOURS)
    keep, offsets = [], {}
    for path, peer, nbytes in ((LOG, False, BACKFILL_BYTES), (PEERS, True, 256 * 1024)):
        lines, offsets[path] = _tail(path, nbytes)
        for line in lines:
            try:
                ev = _as_event(line, peer)
                t = dt.datetime.fromisoformat(json.loads(ev)["ts"])
                if t >= cutoff and _shown(ev):
                    keep.append((t, ev))
            except (ValueError, KeyError):
                continue
    keep.sort(key=lambda x: x[0])
    return [ev for _, ev in keep], offsets


def _private_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def remote_key() -> str:
    """The key a phone holds after the PIN. Empty when no PIN is set."""
    if not PIN_FILE.is_file():
        return ""
    if not SECRET_FILE.is_file():
        _private_write(SECRET_FILE, secrets.token_bytes(32))
    return hmac.new(SECRET_FILE.read_bytes(), PIN_FILE.read_bytes(), hashlib.sha256).hexdigest()


def pin_matches(pin: str) -> bool:
    try:
        salt, digest = PIN_FILE.read_text().strip().split("$")
    except (OSError, ValueError):
        return False
    got = hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 200_000).hex()
    return hmac.compare_digest(got, digest)


def set_pin() -> None:
    import getpass
    pin = getpass.getpass("New PIN (at least 6 digits): ")
    if len(pin) < 6 or not pin.isdigit():
        raise SystemExit("PIN must be at least 6 digits")
    if getpass.getpass("Again: ") != pin:
        raise SystemExit("PINs differ, nothing changed")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, 200_000).hex()
    _private_write(PIN_FILE, f"{salt.hex()}${digest}".encode())
    print(f"PIN saved in {PIN_FILE}. Old phone keys no longer work.")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _remote(self) -> bool:
        return bool(REMOTE_HOST) and self.headers.get("Host", "") == REMOTE_HOST

    def _host_ok(self) -> bool:
        if self._remote():
            return not REMOTE_LOGIN or self.headers.get("Tailscale-User-Login", "") == REMOTE_LOGIN
        return self.headers.get("Host", "") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def _token_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if self._remote():
            if origin and origin != f"https://{REMOTE_HOST}":
                return False
            key = remote_key()
            got = self.headers.get("X-Swarm-Token", "") or getattr(self, "_query_key", "")
            return bool(key) and hmac.compare_digest(got, key)
        if origin and origin not in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
            return False
        return secrets.compare_digest(self.headers.get("X-Swarm-Token", ""), TOKEN)

    def _split_key(self) -> None:
        """Take ?k= (EventSource cannot send headers) off the path before routing."""
        from urllib.parse import parse_qsl, urlencode, urlsplit
        u = urlsplit(self.path)
        q = parse_qsl(u.query, keep_blank_values=True)
        self._query_key = next((v for k, v in q if k == "k"), "")
        rest = urlencode([(k, v) for k, v in q if k != "k"])
        self.path = u.path + ("?" + rest if rest else "")

    def _unlock(self) -> None:
        origin = self.headers.get("Origin")
        if origin and origin != f"https://{REMOTE_HOST}":
            return self._json(403, {"error": "forbidden"})
        now = time.time()
        with LOCK:
            FAILS[:] = [t for t in FAILS if now - t < 900]
            if len(FAILS) >= 5:
                return self._json(429, {"error": "locked, try again in 15 minutes"})
        n = int(self.headers.get("Content-Length") or 0)
        try:
            pin = str(json.loads(self.rfile.read(min(n, 1024)) or b"{}").get("pin", ""))
        except ValueError:
            pin = ""
        if remote_key() and pin_matches(pin):
            with LOCK:
                FAILS.clear()
            return self._json(200, {"key": remote_key()})
        with LOCK:
            FAILS.append(now)
            left = 5 - len(FAILS)
        time.sleep(1)
        self._json(401, {"error": "wrong PIN", "left": left})

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json")

    def do_POST(self):
        self._split_key()
        if self._remote() and self._host_ok() and self.path == "/unlock":
            return self._unlock()
        if not self._host_ok() or not self._token_ok():
            return self._json(403, {"error": "forbidden"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._json(400, {"error": "bad Content-Length"})
        kind, _, sid = self.path.strip("/").partition("/")
        if kind == "upload":
            if n <= 0 or n > MAX_UPLOAD:
                return self._json(413, {"error": f"file must be 1 byte to {MAX_UPLOAD // 1048576} MB"})
            return self._json(*save_upload(self.headers.get("X-Filename", ""), self.rfile.read(n)))
        try:
            body = json.loads(self.rfile.read(n) or b"{}") if n > 0 else {}
        except ValueError:
            return self._json(400, {"error": "body must be JSON"})
        if not isinstance(body, dict):
            return self._json(400, {"error": "body must be a JSON object"})
        txt = lambda k: body.get(k) if isinstance(body.get(k), str) else ""  # noqa: E731 - null/number -> ""
        if kind == "new":
            return self._json(*new_chat(txt("model"), txt("cwd"), txt("name")))
        s = live_sessions().get(sid)
        if not s:
            return self._json(404, {"error": "session not running"})
        if kind == "focus":
            return self._json(*focus(s))
        if kind == "send":
            return self._json(*send(s, txt("text")))
        if kind == "stop":
            return self._json(*stop(s))
        if kind == "end":
            if not END_COMMAND:
                return self._json(409, {"error": "no --end-command configured"})
            if sid in ENDING:
                return self._json(409, {"error": "already ending"})
            code, out = send(s, END_COMMAND)
            if code == 200 and body.get("close", True) is not False:
                threading.Thread(target=close_after_end, args=(sid,), daemon=True).start()
                out["closing"] = True
            return self._json(code, out)
        self._json(404, {"error": "unknown"})

    def do_GET(self):
        self._split_key()
        if not self._host_ok():
            return self._send(403, b"forbidden", "text/plain")
        # Page assets (images and scripts load without the key header): same as before for /static.
        public = self.path in ("/", "/index.html") or self.path.startswith(("/static/", "/sprites/", "/extras/"))
        if self._remote() and not public and not self._token_ok():
            return self._json(401, {"error": "PIN required"})
        if self.path in ("/", "/index.html"):
            meta = '<meta name="swarm-remote" content="1">' if self._remote() else f'<meta name="swarm-token" content="{TOKEN}">'
            meta += f'<meta name="swarm-home" content="{html.escape(str(Path.home()))}">'  # shown as ~ in paths
            page = (HERE / "index.html").read_text().replace("</head>", meta + "\n</head>", 1)
            self._send(200, page.encode(), "text/html; charset=utf-8")
        elif self.path == "/config":
            self._json(200, {"endCommand": END_COMMAND, "models": MODELS,
                             "tabs": [{"id": t["id"], "label": t["label"]} for t in EXTRA_TABS],
                             "agentSprites": CFG.get("agent_sprites") or {},
                             "ctxWarn": CTX_WARN, "ctxRed": CTX_RED})
        elif self.path == "/cards":
            self._json(200, _extras_cards())
        elif self.path.startswith("/extras/"):
            name = self.path[len("/extras/"):].split("?")[0]
            scripts = {t["id"] + ".js": t["script"] for t in EXTRA_TABS}  # only tab bundles, never extras.py
            self._file(EXTRAS_DIR if name in scripts else None, scripts.get(name, ""))
        elif self.path.split("?")[0] == "/sprites/packs.json":
            self._json(200, _sprite_packs())
        elif self.path.split("?")[0] == "/sprites/mixed/manifest.json":
            self._json(200, _mixed_manifest())
        elif self.path.startswith("/sprites/"):
            rest = self.path[len("/sprites/"):].split("?")[0]
            pack, _, name = rest.partition("/")
            if name and pack == "custom":
                self._file(SPRITES_DIR, name)
            elif name and (PACKS_DIR / pack / "manifest.json").is_file():
                self._file(PACKS_DIR / pack, name)
            else:
                self._file(SPRITES_DIR, rest)   # you.png and older pages
        elif self.path.split("?")[0] in EXTRA_ROUTES:
            from urllib.parse import parse_qs, urlparse
            u = urlparse(self.path)
            try:
                self._json(*EXTRA_ROUTES[u.path](parse_qs(u.query)))
            except Exception as e:  # noqa: BLE001 - an add-on must not take the server down
                self._json(500, {"error": f"extras: {e}"})
        elif self.path == "/sessions":
            self._json(200, live_sessions())
        elif self.path.startswith("/chat/"):
            if not self._token_ok():
                return self._json(403, {"error": "forbidden"})
            s = live_sessions().get(self.path[len("/chat/"):])
            self._json(200, chat_items(s["sessionId"]) if s else {"items": [], "pending": None})
        elif self.path.startswith("/static/"):
            self._static(self.path[len("/static/"):].split("?")[0])
        elif self.path == "/stream":
            self._stream()
        elif self.path.startswith("/agents"):
            self._agents()
        elif self.path.startswith("/title/"):
            self._title(self.path[len("/title/"):])
        else:
            self._send(404, b"not found", "text/plain")

    def _static(self, name: str) -> None:
        self._file(HERE / "static", name)

    def _file(self, root: Path | None, name: str) -> None:
        from urllib.parse import unquote
        if not root:
            return self._send(404, b"not found", "text/plain")
        name = unquote(name)
        root = root.resolve()
        f = (root / name).resolve()
        if not str(f).startswith(str(root) + os.sep) or not f.is_file():
            return self._send(404, b"not found", "text/plain")
        types = {".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2", ".map": "application/json",
                 ".json": "application/json", ".png": "image/png", ".gif": "image/gif", ".svg": "image/svg+xml"}
        self._send(200, f.read_bytes(), types.get(f.suffix, "application/octet-stream"))

    def _agents(self) -> None:
        from urllib.parse import parse_qs, urlparse
        cwd = (parse_qs(urlparse(self.path).query).get("cwd") or [""])[0]
        dirs = [Path.home() / ".claude/agents"]
        p = Path(cwd).expanduser()
        if cwd and p.is_absolute() and p.is_dir() and (p.resolve() == Path.home().resolve() or Path.home().resolve() in p.resolve().parents):
            dirs.insert(0, p / ".claude/agents")
        out, seen = [], set()
        for d in dirs:
            if not d.is_dir():
                continue
            for f in sorted(d.glob("*.md")):
                meta = {}
                lines = f.read_text(errors="replace").splitlines()
                if lines and lines[0].strip() == "---":
                    for line in lines[1:40]:
                        if line.strip() == "---":
                            break
                        k, _, v = line.partition(":")
                        meta[k.strip()] = v.strip().strip('"')
                name = meta.get("name") or f.stem
                if name in seen:
                    continue
                seen.add(name)
                out.append({"name": name, "description": meta.get("description", "")[:300],
                            "model": meta.get("model", ""), "scope": "project" if d != dirs[-1] else "user"})
        self._send(200, json.dumps(out).encode(), "application/json")

    def _title(self, sid: str) -> None:
        title = ""
        if TITLES and TITLES.is_dir() and sid.isalnum():
            for p in TITLES.iterdir():
                if p.name.startswith(sid):
                    title = p.read_text(errors="replace").strip()[:120]
                    break
        self._send(200, json.dumps({"title": title}).encode(), "application/json")

    def _stream(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        lines, offsets = recent_lines()
        try:
            self.wfile.write(b"event: backfill\ndata: " + json.dumps(lines).encode() + b"\n\n")
            self.wfile.flush()
            last_beat = time.time()
            while True:
                time.sleep(0.4)
                for path, peer in ((LOG, False), (PEERS, True)):
                    size = path.stat().st_size if path.is_file() else 0
                    off = offsets.get(path, 0)
                    if size < off:
                        off = 0  # truncated or rotated
                    if size > off:
                        with path.open("rb") as f:
                            f.seek(off)
                            data = f.read(size - off)
                        end = data.rfind(b"\n") + 1
                        if end:
                            off += end
                            for line in data[:end].decode("utf-8", "replace").splitlines():
                                try:
                                    ev = _as_event(line, peer) if line else ""
                                except (ValueError, KeyError):
                                    ev = ""
                                if ev and _shown(ev):
                                    self.wfile.write(b"data: " + ev.encode() + b"\n\n")
                            self.wfile.flush()
                    offsets[path] = off
                if time.time() - last_beat > 15:  # keeps the tab from thinking we died
                    self.wfile.write(b": beat\n\n")
                    self.wfile.flush()
                    last_beat = time.time()
        except (BrokenPipeError, ConnectionResetError):
            return


def focus(s: dict) -> tuple[int, dict]:
    """Bring the session's terminal window to the front (kitty only)."""
    import shutil
    if s["terminal"] != "kitty":
        return 409, {"error": f"runs in {s['terminal']}, no window to raise from here"}
    if s["canSend"]:
        w = kitty_window(s["kittyPid"], s["pid"])
        if w is not None:
            kitty(s["kittyPid"], "focus-window", "--match", f"id:{w}")
    if IS_MAC:
        subprocess.run(["osascript", "-e", 'tell application "kitty" to activate'], capture_output=True)
        return 200, {"ok": True}
    if not shutil.which("wmctrl"):
        return (200, {"ok": True}) if s["canSend"] else (404, {"error": "install wmctrl to raise windows"})
    r = subprocess.run(["wmctrl", "-lp"], capture_output=True, text=True)
    for line in r.stdout.splitlines():
        parts = line.split(None, 4)
        if len(parts) >= 3 and parts[2] == str(s["kittyPid"]):
            subprocess.run(["wmctrl", "-ia", parts[0]])
            return 200, {"ok": True}
    return 404, {"error": "window not found"}


def _terminal() -> str:
    """config "terminal", else the first one found: kitty, tmux, Windows Terminal."""
    import shutil
    if TERMINAL_CFG:
        return TERMINAL_CFG
    for t, exe in (("kitty", "kitty"), ("tmux", "tmux"), ("wt", "wt")):
        if shutil.which(exe):
            return t
    return ""


def new_chat(model: str, cwd: str, name: str) -> tuple[int, dict]:
    """Start Claude Code with the chosen model in a folder under $HOME, in the background:
    kitty (minimized window), tmux (detached session) or Windows Terminal (new tab)."""
    import shutil
    if model not in {m["id"] for m in MODELS}:
        return 400, {"error": "unknown model"}
    home = Path.home().resolve()
    d = Path(os.path.expanduser(cwd.strip() or str(home))).resolve()
    if not d.is_dir() or (d != home and home not in d.parents):
        return 400, {"error": "folder must exist and be inside your home folder"}
    exe = shutil.which("claude") or str(Path.home() / ".local/bin/claude")
    name = " ".join(name.split())[:60]
    claude = [exe, "--model", model] + (["--name", name] if name else [])
    term = _terminal()
    if term == "kitty":
        cmd = (["open", "-na", "kitty", "--args"] if IS_MAC else ["kitty", "--detach"]) + \
              ["--start-as=minimized", "--directory", str(d)] + claude
    elif term == "tmux":
        cmd = ["tmux", "new-session", "-d", "-c", str(d)] + claude
    elif term == "wt":
        cmd = ["wt", "-w", "0", "new-tab", "-d", str(d)] + claude
    else:
        return 409, {"error": "no terminal found: install kitty or tmux, or set \"terminal\" in config.json"}
    # Linux: own systemd scope, so restarting a viewer service doesn't take the new window with it.
    if IS_LINUX and term == "kitty" and shutil.which("systemd-run"):
        cmd = ["systemd-run", "--user", "--scope", "--quiet", "--collect"] + cmd
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         **({} if IS_WIN else {"start_new_session": True}))
    except OSError as e:
        return 500, {"error": f"could not open {term}: {e}"}
    return 200, {"ok": True, "cwd": str(d), "terminal": term}


def save_upload(name: str, data: bytes) -> tuple[int, dict]:
    """Keep a file sent from the page so the session can read it by path."""
    from urllib.parse import unquote
    name = Path(unquote(name)).name or "file"
    safe = "".join(c if c.isalnum() or c in "._- " else "_" for c in name).strip(" .")[:80] or "file"
    now = dt.datetime.now()
    d = UPLOADS / now.strftime("%Y-%m-%d")
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{now.strftime('%H%M%S')}-{safe}"
    k = 1
    while path.exists():
        path = d / f"{now.strftime('%H%M%S')}-{k}-{safe}"; k += 1
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return 200, {"path": str(path)}


def send(s: dict, text: str) -> tuple[int, dict]:
    text = text.strip()
    if not text:
        return 400, {"error": "empty"}
    # Busy is fine: Claude Code queues what is typed during a turn and reads it when it can.
    if s["terminal"] == "tmux":
        pane = tmux_pane(s["pid"])
        if pane is None:
            return 404, {"error": "tmux pane not found"}
        r = tmux("load-buffer", "-b", "agentswarm", "-", stdin=text)
        if not r.returncode:
            r = tmux("paste-buffer", "-p", "-d", "-b", "agentswarm", "-t", pane)
        if r.returncode:
            return 500, {"error": r.stderr.strip()[:300]}
        time.sleep(0.15)
        tmux("send-keys", "-t", pane, "Enter")
        return 200, {"ok": True}
    if s["terminal"] != "kitty":
        return 409, {"error": f"runs in {s['terminal']}: reply there"}
    if not s["canSend"]:
        return 409, {"error": "this terminal was opened before remote control was on; use Open chat"}
    w = kitty_window(s["kittyPid"], s["pid"])
    if w is None:
        return 404, {"error": "kitty window not found"}
    r = kitty(s["kittyPid"], "send-text", "--match", f"id:{w}", "--bracketed-paste", "enable", "--stdin", stdin=text)
    if r.returncode:
        return 500, {"error": r.stderr.strip()[:300]}
    time.sleep(0.15)
    kitty(s["kittyPid"], "send-text", "--match", f"id:{w}", "--stdin", stdin="\r")
    return 200, {"ok": True}


ENDING: set[str] = set()   # sid8s whose End session is running; closed once it finishes


def close_after_end(sid: str, limit: float = 1800) -> None:
    """After End session: wait until the session ran the end command and is idle again, then
    type /exit so its window closes. If the last reply asks something ("...?") it waits for the
    next turn instead, and a permission prompt (status waiting) is never answered."""
    if sid in ENDING:
        return
    ENDING.add(sid)
    try:
        # Done = idle, and the newest reply is newer than the last one we judged. Read from the
        # transcript, so a turn that starts and ends between two polls is not missed.
        t0 = time.time()
        after = dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        while time.time() - t0 < limit:
            time.sleep(2)
            s = live_sessions().get(sid)
            if not s:
                return  # closed some other way
            if s["status"] != "idle":
                continue
            chat = chat_items(s["sessionId"], limit=1)
            last = (chat["items"] or [{}])[-1]
            if chat["pending"] or last.get("who") != "claude" or last.get("ts", "") <= after:
                continue
            if last.get("text", "").rstrip().endswith("?"):
                after = last["ts"]  # it asked you something: close after the next reply
                continue
            send(s, "/exit")
            return
    finally:
        ENDING.discard(sid)


def _clear_keys(s: dict) -> str:
    """Ctrl+U (kill line) + Backspace (join the line above), once per line of the last prompt:
    after Esc Claude Code puts the interrupted prompt back in the input box, and whatever is
    sent next would be glued to it."""
    items = chat_items(s["sessionId"], limit=10)["items"]
    last = next((m["text"] for m in reversed(items) if m["who"] == "you"), "")
    return "\x15\x7f" * (last.count("\n") + 2)


def stop(s: dict) -> tuple[int, dict]:
    """Press Esc in the session: Claude Code interrupts the current turn. Then empty the input box."""
    if s["terminal"] == "tmux":
        pane = tmux_pane(s["pid"])
        if pane is None:
            return 404, {"error": "tmux pane not found"}
        r = tmux("send-keys", "-t", pane, "Escape")
        if not r.returncode:
            time.sleep(0.8)
            for _ in range(_clear_keys(s).count("\x15")):
                tmux("send-keys", "-t", pane, "C-u", "BSpace")
        return (500, {"error": r.stderr.strip()[:300]}) if r.returncode else (200, {"ok": True})
    if s["terminal"] != "kitty" or not s["canSend"]:
        return 409, {"error": f"runs in {s['terminal']}: stop it there (Esc)"}
    w = kitty_window(s["kittyPid"], s["pid"])
    if w is None:
        return 404, {"error": "kitty window not found"}
    r = kitty(s["kittyPid"], "send-text", "--match", f"id:{w}", "--stdin", stdin="\x1b")
    if not r.returncode:
        time.sleep(0.8)
        kitty(s["kittyPid"], "send-text", "--match", f"id:{w}", "--stdin", stdin=_clear_keys(s))
    return (500, {"error": r.stderr.strip()[:300]}) if r.returncode else (200, {"ok": True})


def main() -> None:
    global TITLES, PORT, END_COMMAND, REMOTE_HOST, REMOTE_LOGIN
    remote = CFG.get("remote") or {}
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=int(CFG.get("port") or 47811))
    ap.add_argument("--titles", default=CFG.get("titles_dir") or "", help="folder with one title file per session id (optional)")
    ap.add_argument("--end-command", default=CFG.get("end_command") or "", help='typed by the End session button, e.g. "/exit"')
    ap.add_argument("--remote-host", default=remote.get("host") or "", help="Host header of the PIN-gated proxy, e.g. box.tailnet.ts.net:8462")
    ap.add_argument("--remote-login", default=remote.get("login") or "", help="optional Tailscale-User-Login the proxy must forward")
    ap.add_argument("--set-pin", action="store_true", help="set the remote PIN (asked on the terminal) and exit")
    a = ap.parse_args()
    if a.set_pin:
        return set_pin()
    REMOTE_HOST, REMOTE_LOGIN = a.remote_host, a.remote_login
    if REMOTE_HOST and not PIN_FILE.is_file():
        print("warning: remote host set without a PIN: remote access stays closed (run --set-pin)", flush=True)
    TITLES = Path(a.titles).expanduser() if a.titles else None
    PORT = a.port
    END_COMMAND = a.end_command
    load_extras()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    srv.daemon_threads = True
    print(f"Graph Quest on http://127.0.0.1:{a.port}/  (events: {LOG}, config: {CONFIG_FILE if CONFIG_FILE.is_file() else 'none'})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
