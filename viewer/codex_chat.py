"""Graph Quest text chat. Read only the selected launch's visible messages on demand."""
from contextlib import closing
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time

CODEX_HOME = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
# A blank launch has no first prompt to match. Retain a keyed fingerprint of
# the phone submission while waiting for Codex's local history to catch up.
_key = secrets.token_bytes(32)
_lock = threading.Lock()
_pending = {}
_links = {}


def _fingerprint(text):
    return hmac.digest(_key, text.encode(), hashlib.sha256)


def sent(session, text):
    with _lock:
        _pending[(session["pid"], session["startedAt"])] = (
            int(time.time()*1000), _fingerprint(text))


def _open(name):
    return sqlite3.connect((CODEX_HOME / name).as_uri() + "?mode=ro", uri=True, timeout=0.2)


def _thread(row, history):
    # A trusted hook is authoritative. Without hooks, require a unique new
    # TUI thread for this launch and proof from the actual Graph Quest prompt.
    identity = row["pid"], row["startedAt"]
    with _lock:
        pending = _pending.get(identity)
        linked = _links.get(identity)
    name = row.get("name")
    if not name and not pending and not linked:
        return None
    with closing(_open("state_5.sqlite")) as state:
        candidates = state.execute("""
            SELECT id, first_user_message = ? FROM threads
            WHERE cwd = ? AND originator = 'codex-tui' AND thread_source = 'user'
              AND (? = 'codex' OR model = ?) AND archived = 0 AND created_at_ms BETWEEN ? AND ?
            LIMIT 2
        """, (name or "", row["cwd"], row["model"], row["model"], identity[1], identity[1]+10000)).fetchall()
    if len(candidates) != 1:
        return None
    tid, named = candidates[0]
    if row.get("thread") and row["thread"] != tid:
        return None
    if linked:
        return linked if linked[0] == tid else None
    if name and named:
        return tid, identity[1]
    if not pending:
        return None
    stamp, fingerprint = pending
    for when, raw in history.execute("""
        SELECT created_at_ms, item_json FROM thread_items
        WHERE thread_id=? AND item_type='userMessage' AND created_at_ms BETWEEN ? AND ?
    """, (tid, stamp-2000, stamp+30000)):
        if hmac.compare_digest(_fingerprint(_user(json.loads(raw))), fingerprint):
            with _lock:
                _links[identity] = tid, when
                _pending.pop(identity, None)
            return tid, when
    return None


def _user(item):
    return "".join(part["text"] for part in item.get("content", [])
                   if part.get("type") == "text" and isinstance(part.get("text"), str))


def chat(row, *, project=None):
    empty = {"items": [], "pending": None, "linked": False}
    if not row and not project:
        return empty
    try:
        with closing(_open("thread_history_1.sqlite")) as db:
            link = (project['thread'], project['startedAt']) if project else _thread(row, db)
            if not link:
                return empty
            tid, since = link
            # Exclude tools, reasoning, developer/system messages and progress.
            records = db.execute("""
                SELECT item_type, created_at_ms, item_json FROM thread_items
                WHERE thread_id=? AND created_at_ms>=? AND
                    (item_type='userMessage' OR (item_type='agentMessage'
                     AND (json_extract(item_json,'$.phase')='final_answer' OR
                     (? AND json_extract(item_json,'$.phase')='commentary'))))
                ORDER BY rollout_ordinal DESC LIMIT 40
            """, (tid, since, bool(project))).fetchall()
            items = []
            for kind, stamp, raw in reversed(records):
                item = json.loads(raw)
                user = kind == "userMessage"
                text = _user(item) if user else item.get("text")
                if not isinstance(text, str) or not text.strip():
                    continue
                if any(folder in text.casefold() for folder in ("private/",)):
                    text = "[Private vault content omitted]"
                if not user and item.get('phase') == 'commentary':
                    text = 'Progress · ' + text
                items.append(dict(who="you" if user else "codex", ts=stamp, text=text))
            return dict(items=items, pending=None, linked=True, **_status(db, tid))
    except (OSError, sqlite3.Error, TypeError, KeyError, ValueError, AttributeError):
        return dict(empty, unavailable=True)


def _status(db, tid):
    # An unfinished turn can be waiting for a human or disconnected for hours.
    # Never display raw error details or tell the client about tool arguments.
    row = db.execute('''SELECT status,error_json,started_at FROM thread_turns
        WHERE thread_id=? ORDER BY rollout_ordinal DESC LIMIT 1''', (tid,)).fetchone()
    if not row:
        return {'working': False}
    state, error, started = row
    if state in ('inProgress', 'in_progress'):
        stamp = db.execute('''SELECT max(created_at_ms) FROM thread_items
            WHERE thread_id=?''', (tid,)).fetchone()[0]
        seconds = max(0, int(time.time()) - max(started or 0, (stamp or 0)//1000))
        if seconds >= 300:
            return {'working': False, 'attention': 'inactive', 'quietSeconds': seconds}
        return {'working': True}
    if state == 'failed' or error:
        message = str(error or '').lower()
        usage = any(marker in message for marker in
                    ('usage limit', 'usage_limit', 'usagelimit', 'quota exceeded'))
        return {'working': False, 'attention': 'usage' if usage else 'failed'}
    if state in ('interrupted', 'cancelled', 'canceled'):
        return {'working': False, 'attention': 'interrupted'}
    return {'working': False}


def _usage(path, tid):
    # Bound I/O on large rollouts. Only project numeric metadata.
    file = Path(path).resolve()
    if not file.is_relative_to((CODEX_HOME/'sessions').resolve()) or not file.name.endswith('-'+tid+'.jsonl'):
        return {}
    with file.open('rb') as f:
        f.seek(max(0, f.seek(0, 2)-512*1024))
        for line in reversed(f.read().splitlines()):
            if b'"token_count"' not in line[:200]:
                continue
            event = json.loads(line)
            p = event.get('payload', {})
            if event.get('type') != 'event_msg' or p.get('type') != 'token_count':
                continue
            info = p.get('info') or {}
            used = (info.get('last_token_usage') or {}).get('total_tokens')
            limit = info.get('model_context_window')
            if type(used) is int and type(limit) is int and used >= 0 and limit > 0:
                return dict(ctx=used, ctxLimit=limit, percent=min(100,round(100*used/limit)))
    return {}


def activity(row):
    """Metadata only. Never use a timestamp match to unlock conversation text."""
    result = {}
    try:
        with closing(_open('state_5.sqlite')) as db:
            tid = row.get('thread')
            where, args = ('id=?', (tid,)) if tid else (
                "(?='codex' OR model=?) AND created_at_ms BETWEEN ? AND ?",
                (row['model'], row['model'], row['startedAt'], row['startedAt']+3000))
            found = db.execute("""SELECT id, rollout_path FROM threads WHERE cwd=?
                AND originator='codex-tui' AND thread_source='user' AND archived=0 AND """
                + where + " LIMIT 2", (row['cwd'],*args)).fetchall()
        if len(found) != 1:
            return result
        tid, path = found[0]
        with closing(_open('thread_history_1.sqlite')) as db:
            status = _status(db,tid)
            result['status'] = 'busy' if status['working'] else 'idle'
            if status.get('attention'):
                result['attention'] = status['attention']
            result['turns'] = db.execute('SELECT count(*) FROM thread_turns WHERE thread_id=?',(tid,)).fetchone()[0]
        index = CODEX_HOME/'session_index.jsonl'
        if index.exists():
            with index.open('rb') as f:
                f.seek(max(0,f.seek(0,2)-256*1024))
                for line in reversed(f.read().splitlines()):
                    if tid.encode() not in line:
                        continue
                    entry = json.loads(line)
                    if entry.get('id') == tid and entry.get('thread_name'):
                        result['name'] = ' '.join(entry['thread_name'].split())[:80]
                        break
        result.update(_usage(path,tid))
    except (sqlite3.Error,OSError,KeyError,ValueError,TypeError,AttributeError):
        pass
    return result


def project_threads(directory, launches):
    """Explicit project opt-in. Enumerate user threads independently of terminals."""
    if not directory:
        return {}
    try:
        with closing(_open('state_5.sqlite')) as db:
            threads = db.execute("""SELECT id,model,created_at_ms FROM threads
                WHERE cwd=? AND thread_source='user' AND originator='codex-tui'
                AND archived=0 AND model IS NOT NULL""", (directory,)).fetchall()
    except sqlite3.Error:
        return {}
    rows = {}
    for tid, model, start in threads:
        if not isinstance(start,int) or not isinstance(tid,str):
            continue
        key = 'history-' + hashlib.sha256(tid.encode()).hexdigest()[:32]
        rows[key] = dict(thread=tid, model=model, startedAt=start, cwd=directory)
    # A launch can claim at most one card. Ambiguous histories remain read-only.
    claimed = {}
    for key, row in launches.items():
        if row.get('cwd') != directory:
            continue
        candidates = [k for k,v in rows.items() if (v['thread']==row['thread'] if row.get('thread')
                      else (row.get('model')=='codex' or v['model']==row.get('model')) and 0 <= v['startedAt']-row['startedAt'] <= 3000)]
        if len(candidates)==1:
            claimed.setdefault(candidates[0], []).append(key)
    for k, matches in claimed.items():
        if len(matches)==1:
            rows[matches[0]]=rows.pop(k)
    return rows


def completed_end(tid, tag):
    """Only a completed turn with the matching request and a final reply may close."""
    with closing(_open("thread_history_1.sqlite")) as db:
        state = db.execute("""SELECT status FROM thread_turns WHERE thread_id=?
            ORDER BY rollout_ordinal DESC LIMIT 1""",(tid,)).fetchone()
        if state != ("completed",):
            return False
        items = db.execute("""SELECT item_type,item_json FROM thread_items WHERE thread_id=?
            AND (item_type='userMessage' OR (item_type='agentMessage' AND
            json_extract(item_json,'$.phase')='final_answer'))
            ORDER BY rollout_ordinal DESC LIMIT 2""",(tid,)).fetchall()
        if len(items)!=2 or items[0][0]!='agentMessage' or items[1][0]!='userMessage':
            return False
        reply = json.loads(items[0][1]).get('text','').strip()
        return bool(reply and not reply.endswith('?') and tag in _user(json.loads(items[1][1])))
