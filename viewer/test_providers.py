"""Offline session and launcher tests. No real accounts, events or terminal calls."""
import json
import os
from pathlib import Path
import tempfile
import subprocess
import sys
import unittest
from unittest.mock import patch, Mock

tmp = tempfile.TemporaryDirectory()
with patch.dict(os.environ, AGENT_HARNESS_DIR=tmp.name, AGENT_HARNESS_CONFIG=tmp.name+"/none"):
    import server
    import codex_sessions as cx


class Providers(unittest.TestCase):
    def setUp(self):
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        for ctx in (patch.object(cx, "ROOT", self.root),
                    patch.multiple(server, HOME=self.root, CLAUDE=self.root, ONLY_CWD=""),
                    patch.dict(os.environ, GRAPH_QUEST_PID=str(os.getpid()))):
            ctx.start()
            self.addCleanup(ctx.stop)
        cx.register(os.getpid(), server.CODEX)

    def event(self, event):
        cx.hook(dict(hook_event_name=event, session_id="12345678-codex",
                     tool_name="shell", prompt="PRIVATE", tool_input={"command":"PRIVATE"}))

    def test_resume_exact_thread(self):
        tid = "01234567-1234-1234-1234-123456789abc"
        sid = "history-" + "a"*32
        row = dict(thread=tid, cwd=str(Path.home().resolve()))
        with patch.object(server.shutil, "which", return_value="/bin/codex"), patch.object(server, "_project_history", return_value={sid:row}), \
             patch.object(server, "_terminal", return_value="kitty"), \
             patch.object(server, "MODELS", [{"id":server.CODEX,"engine":"codex"}]), \
             patch.object(server.codex_chat, "activity", return_value=dict(status="busy", turns=2)) as meta, \
             patch.object(server.subprocess, "Popen") as spawn, patch.object(server, "_resuming", {}):
            self.assertEqual(server.resume_codex(sid)[0],409)
            meta.return_value.update(status="idle",attention="inactive")
            self.assertEqual(server.resume_codex(sid)[0],200)
            self.assertEqual(spawn.call_args.args[0][-3:], ["codex",tid,""])
            self.assertEqual(server.resume_codex(sid)[0],409)
            spawn.assert_called_once()
            cx.register(os.getpid(), server.CODEX, tid)
            self.assertEqual(next(iter(cx.sessions(self.root).values()))["thread"],tid)
            server._resuming.clear()
            self.assertEqual(server.resume_codex(sid)[0],409)

    def test_lifecycle(self):
        self.event("SessionStart")
        self.event("UserPromptSubmit")
        self.event("PreToolUse")
        key, = server.codex_inventory()
        self.assertEqual(server.codex_inventory()[key]["status"], "busy")
        self.event("PermissionRequest")
        self.assertEqual(server.codex_inventory()[key]["status"], "waiting")
        self.event("Stop")
        self.assertFalse(server.codex_inventory()[key]["canSend"])
        self.event("SessionEnd")
        self.assertEqual(server.codex_inventory(), {})
        summary = json.loads((self.root/"codex-summaries"/(key+".json")).read_text())
        self.assertEqual((summary["turns"],summary["calls"]), (1,1))
        cx.register(os.getpid(), server.CODEX)
        self.event("SessionStart")
        self.assertIn(key, server.codex_inventory())
        for p in self.root.rglob("*"):
            if p.is_file():
                self.assertNotIn("PRIVATE", p.read_text())

    def test_coexist(self):
        self.event("SessionStart")
        folder = self.root/"sessions"
        folder.mkdir()
        (folder/"one.json").write_text(json.dumps(dict(sessionId="12345678-claude",
                    kind="bg",pid=os.getpid(),cwd=os.getcwd(),status="busy")))
        rows, failed = server.inventory()
        self.assertFalse(failed)
        self.assertEqual({r["engine"] for r in rows.values()}, {"claude","codex"})
        with patch.object(cx, "birth", return_value="other"):
            self.assertFalse(server.codex_inventory())

    def test_isolation(self):
        with patch.object(server, "claude_sessions", side_effect=OSError()):
            rows, failed = server.inventory()
            self.assertEqual(failed, ["claude"])
            self.assertEqual(len(rows), 1)
        with patch.object(server, "ONLY_CWD", "/unrelated"):
            self.assertFalse(server.codex_inventory())

    def test_read_only(self):
        key, = server.codex_inventory()
        for action in ("send","end","stop","focus","run"):
            handler = Mock(path=f"/{action}/{key}", headers={})
            server.Handler.do_POST(handler)
            self.assertEqual(handler._json.call_args.args[0],409)

    def test_codex_reply_routing(self):
        with patch.object(server, 'terminal_of', return_value=('kitty', 5)), \
             patch.object(server, 'kitty_socket_ok', return_value=True), \
             patch.object(server, 'kitty_window', return_value=3), \
             patch.object(server, '_foreground_codex', return_value=True), \
             patch.object(server, 'kitty') as command, patch.object(server.time, 'sleep'):
            key, = server.codex_inventory()
            s = server.codex_inventory()[key]
            self.assertTrue(s['canSend'])
            empty = Mock(returncode=0, stdout='› Ask Codex to do anything\n\x1b[?25h\x1b[1;3H')
            pasted = Mock(returncode=0, stdout='› hello\n\x1b[?25h\x1b[1;8H')
            ok = Mock(returncode=0)
            command.side_effect = [empty, ok, pasted, ok]
            self.assertEqual(server.send_codex(s, 'hello'), (200, {'ok': True}))
            self.assertEqual(command.call_args_list[-1].kwargs['stdin'], '\r')
            self.assertEqual(command.call_args_list[1].kwargs['stdin'], 'hello')
            self.assertTrue(all('id:3' in c.args for c in command.call_args_list))
            for issue in ['existing draft', 'permission prompt', 'hidden cursor']:
                command.side_effect = [Mock(returncode=0, stdout=issue+'\n\x1b[?25h\x1b[1;3H')]
                self.assertEqual(server.send_codex(s, 'hello')[0], 409)
            command.side_effect = [empty, ok, pasted]
            self.assertEqual(server.send_codex(s, 'different message')[0], 409)
            command.side_effect = [empty, ok, empty]
            self.assertEqual(server.send_codex(s, 'hello')[0], 409)
            command.side_effect = [empty, ok]
            with patch.object(server, 'kitty_window', side_effect=[3, 4]):
                self.assertEqual(server.send_codex(s, 'hello')[0], 409)
            with patch.object(cx, 'birth', return_value='changed'):
                self.assertEqual(server.send_codex(s, 'hello')[0], 409)
            for content in ['/exit','!cmd', 'hi\x1b[201~', 'hi\r', '']:
                self.assertEqual(server.send_codex(s, content)[0], 400)
            command.side_effect = [ok]
            handler = Mock(path=f'/focus/{key}', headers={})
            server.Handler.do_POST(handler)
            self.assertEqual(handler._json.call_args.args[0],200)
            self.assertEqual(command.call_args.args[1:], ('focus-window','--match','id:3'))
            for action in ('end','resume','run','stop'):
                handler = Mock(path=f'/{action}/{key}', headers={})
                server.Handler.do_POST(handler)
                self.assertEqual(handler._json.call_args.args[0],409)

    def test_codex_busy_and_waiting(self):
        with patch.object(server, 'terminal_of', return_value=('tmux', 0)), \
             patch.object(server, 'tmux_pane', return_value='%3'):
            for event in ('UserPromptSubmit', 'PermissionRequest'):
                self.event(event)
                s, = server.codex_inventory().values()
                self.assertFalse(s['canSend'])
                self.assertTrue(s['sendReason'])
                self.assertEqual(server.send_codex(s, 'hello')[0], 409)

    def test_tmux_input(self):
        target = ('tmux', 0, '%2')
        with patch.object(server, 'tmux') as command:
            command.side_effect = [Mock(returncode=0, stdout='2 8 1 1')]
            self.assertFalse(server._codex_ready(target))
            command.side_effect = [Mock(returncode=0, stdout='2 8 0 1'),
                                   Mock(returncode=0, stdout='› Ask Codex to do anything\n')]
            self.assertTrue(server._codex_ready(target))
            command.side_effect = [Mock(returncode=0), Mock(returncode=1), Mock(returncode=0)]
            self.assertFalse(server._paste_codex(target, 'hello'))
            self.assertEqual(command.call_args.args[0], 'delete-buffer')

    def test_save_then_close(self):
        row = dict(sessionId="fixture",status="idle",turns=4,pid=5,startedAt=1,historyKey="attached")
        log = self.root/"2026-12-15-1011.md"
        with patch.object(server.time, "sleep"), patch.object(server,"codex_inventory",return_value={"fixture":dict(row,turns=5)}), patch.object(server,"_project_history",return_value={"fixture":{"thread":"example"}}), patch.object(server.codex_chat,"completed_end",return_value=True) as done, patch.object(server,"close_codex",return_value=(200,{})) as close:
            for tag in ("wrong","correct"):
                log.write_text("---\ngraph_quest_end: "+tag+"\n---\n")
                server._finish_codex(row,self.root,"correct",server.time.time()-2)
                self.assertEqual(close.call_count,int(tag=="correct"))
            done.return_value=False
            server._finish_codex(row,self.root,"correct",server.time.time()-2)
            close.assert_called_once()

    def test_close_saved(self):
        key = "history-" + "a"*32
        row = dict(sessionId=key, terminal="history", canSend=False, status="idle", turns=4)
        with patch.object(server,"send_codex") as send:
            self.assertEqual(server.close_codex(row,"")[0],409)
            self.assertEqual(server.close_codex(dict(row,status="busy"),"close")[0],409)
            self.assertEqual(server.close_codex(row,"close")[0],200)
            self.assertEqual(server.closed_marker(key).read_text(),"4")
            send.assert_not_called()

    def test_launcher_exec(self):
        for model, resume, prompt, expected in (
            ("codex", "", "hello", "-- hello"),
            ("custom", "", "hello", "--model custom -- hello"),
            ("codex", "01234567-1234-1234-1234-123456789abc", "", "resume 01234567-1234-1234-1234-123456789abc"),
        ):
            with subprocess.Popen([sys.executable, str(Path(cx.__file__).resolve()), "launch",
                                   "/bin/echo", model, resume, prompt], cwd=self.root,
                                  env=dict(os.environ, AGENT_HARNESS_DIR=str(self.root)),
                                  stdout=subprocess.PIPE, text=True) as process:
                self.assertEqual(process.communicate(timeout=5)[0].strip(), expected)
                row = json.loads((self.root/"codex-live"/f"{process.pid}.json").read_text())
                self.assertEqual(row["cwd"], str(self.root))
                self.assertEqual(row["model"], model)
                self.assertEqual(row.get("thread", ""), resume)

    def test_claude_launch(self):
        with patch.object(server, "_terminal", return_value="tmux"), \
             patch.object(server.subprocess, "Popen") as popen, \
             patch.object(server, "MODELS", [{"id":"sample"}]):
            code, info = server.new_chat("sample", "", "")
            self.assertEqual((code, info["engine"]), (200, "claude"))
            self.assertEqual(popen.call_args.args[0][-2:], ["--model", "sample"])

    def test_launch(self):
        with patch.object(server, "_terminal", return_value="tmux"), \
             patch.object(server.subprocess, "Popen") as popen, \
             patch.object(server.shutil, "which", return_value="/bin/codex"), \
             patch.object(server, "MODELS", [{"id":server.CODEX,"engine":"codex"}]):
            code, info = server.new_chat(server.CODEX, "", "test")
            self.assertEqual(code, 200)
            self.assertEqual(info["engine"], "codex")
            self.assertEqual(popen.call_args.args[0][-3:], ["codex","","test"])


if __name__ == "__main__":
    unittest.main()
