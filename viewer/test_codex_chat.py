"""Synthetic chat fixtures."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import codex_chat as chat


class CodexChat(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = Path(folder.name)
        ctx = patch.multiple(chat, CODEX_HOME=home, _pending={}, _links={})
        ctx.start()
        self.addCleanup(ctx.stop)
        self.row = dict(name="Example", startedAt=1000, pid=12, cwd="/test", model="test")
        self.state = sqlite3.connect(home/"state_5.sqlite")
        self.history = sqlite3.connect(home/"thread_history_1.sqlite")
        self.addCleanup(self.history.close)
        self.addCleanup(self.state.close)
        self.state.executescript("""
            CREATE TABLE threads(id,first_user_message,created_at_ms,cwd,model,originator,thread_source,archived);
            INSERT INTO threads VALUES('good','Example',1234,'/test','test','codex-tui','user',0);
            INSERT INTO threads VALUES('other','Example',1234,'/elsewhere','test','codex-tui','user',0);
        """)
        self.history.executescript("""
            CREATE TABLE thread_turns(thread_id,rollout_ordinal,status,error_json,started_at);
            INSERT INTO thread_turns VALUES('good',1,'completed',NULL,1);
            CREATE TABLE thread_items(thread_id,rollout_ordinal,created_at_ms,item_type,item_json);
        """)

    def add(self, seq, role, text, phase=None, thread='good'):
        item = dict(type=role, text=text, phase=phase, content=[dict(type="text",text=text)])
        self.history.execute('INSERT INTO thread_items VALUES(?,?,?,?,?)',
                             (thread,seq,seq*1000,role,json.dumps(item)))
        self.history.commit()

    def test_default_model_without_hooks(self):
        self.state.execute("ALTER TABLE threads ADD COLUMN rollout_path")
        self.state.commit()
        self.history.execute("UPDATE thread_turns SET status='inProgress',started_at=2000")
        self.history.commit()
        row = dict(self.row, model="codex")
        (chat.CODEX_HOME/"session_index.jsonl").write_text(json.dumps(dict(id="good",thread_name="New title")))
        with patch.object(chat.time, "time", return_value=2001):
            meta = chat.activity(row)
            self.assertEqual((meta["status"], meta["name"]), ("busy", "New title"))
            self.assertTrue(chat.chat(row)["linked"])
        self.state.execute("INSERT INTO threads SELECT * FROM threads WHERE id='good'")
        self.state.commit()
        self.assertEqual(chat.activity(row), {})
        self.assertFalse(chat.chat(row)["linked"])

    def test_only_visible_messages(self):
        self.add(0,'userMessage','old')
        self.add(2,'userMessage','Example')
        self.add(3,'commandExecution','tool')
        self.add(4,'agentMessage','progress','commentary')
        self.add(5,'reasoning','hidden')
        self.add(6,'agentMessage','answer','final_answer')
        self.add(7,'agentMessage','unrelated','final_answer','other')
        result = chat.chat(self.row)
        self.assertEqual([(i['who'],i['text']) for i in result['items']],
                         [('you','Example'),('codex','answer')])
        self.assertFalse(result['working'])

    def test_end_receipt(self):
        self.add(2,'userMessage','End this session with tag123')
        self.add(3,'agentMessage','Are you sure?', 'final_answer')
        self.assertFalse(chat.completed_end('good','tag123'))
        self.add(4,'userMessage','End this session with tag456')
        self.add(5,'agentMessage','Log saved.', 'final_answer')
        self.assertTrue(chat.completed_end('good','tag456'))
        self.assertFalse(chat.completed_end('good','tag123'))

    def test_project_opt_in(self):
        self.add(2,'agentMessage','visible','commentary')
        self.add(3,'commandExecution','hidden')
        self.assertEqual(chat.project_threads('',{}),{})
        inventory = chat.project_threads('/test',{'live':self.row})
        self.assertEqual(list(inventory),['live'])
        saved, = chat.project_threads('/test',{}).values()
        self.assertEqual(saved,inventory['live'])
        self.assertEqual(saved['thread'],'good')
        self.assertEqual([i['text'] for i in chat.chat({}, project=saved)['items']],['Progress · visible'])
        self.state.execute("UPDATE threads SET archived=1 WHERE id='good'")
        self.state.commit()
        self.assertEqual(chat.project_threads('/test',{}),{})

    def test_unlinked_or_ambiguous(self):
        for row in [dict(thread="other"),dict(name=''),dict(name='wrong'),dict(model='wrong')]:
            self.assertFalse(chat.chat(dict(self.row,**row))['linked'])
        self.state.execute("INSERT INTO threads SELECT 'copy',first_user_message,created_at_ms,cwd,model,originator,thread_source,archived FROM threads WHERE id='good'")
        self.state.commit()
        self.assertFalse(chat.chat(self.row)['linked'])

    def test_blank_launch_links_on_send_only(self):
        self.row['name']=''
        self.add(2,'userMessage','past')
        self.add(8,'userMessage','sent')
        self.assertFalse(chat.chat(self.row)['linked'])
        with patch.object(chat.time,'time',return_value=8):
            chat.sent(self.row,'different')
            self.assertFalse(chat.chat(self.row)['linked'])
            chat.sent(self.row,'sent')
        self.assertEqual([i['text'] for i in chat.chat(self.row)['items']],['sent'])
        self.add(9,'agentMessage','response','final_answer')
        self.assertEqual(chat.chat(self.row)['items'][-1]['text'],'response')
        self.assertFalse(chat.chat(dict(self.row,pid=99))['linked'])

    def test_private_and_missing(self):
        self.add(2,'agentMessage','private/private.md','final_answer')
        self.assertNotIn('private.md',str(chat.chat(self.row)))
        self.history.execute('DROP TABLE thread_items')
        self.history.commit()
        self.assertTrue(chat.chat(self.row)['unavailable'])


    def test_unfinished_and_failed(self):
        self.add(1,'userMessage','Example')
        self.history.execute("UPDATE thread_turns SET status='inProgress'")
        self.history.commit()
        with patch.object(chat.time,'time',return_value=60):
            self.assertTrue(chat.chat(self.row)['working'])
        result = chat.chat(self.row)
        self.assertEqual(result['attention'],'inactive')
        self.assertFalse(result['working'])
        for err,code in [('usage_limit_reached PRIVATE','usage'),('PRIVATE','failed')]:
            self.history.execute("UPDATE thread_turns SET status='failed',error_json=?",(err,))
            self.history.commit()
            result = chat.chat(self.row)
            self.assertEqual(result['attention'],code)
            self.assertNotIn('PRIVATE',str(result))

class Context(unittest.TestCase):
    def test_latest_not_cumulative(self):
        with tempfile.TemporaryDirectory() as d, patch.object(chat,'CODEX_HOME',Path(d)):
            root=Path(d)/'sessions'
            root.mkdir()
            f=root/'rollout-example.jsonl'
            f.write_text(''.join(json.dumps(dict(type='event_msg',payload=dict(type='token_count',
                info=dict(model_context_window=200,last_token_usage=dict(total_tokens=n),
                          total_token_usage=dict(total_tokens=99999)))))+'\n' for n in (150,50)))
            self.assertEqual(chat._usage(f,'example'),dict(ctx=50,ctxLimit=200,percent=25))
            self.assertEqual(chat._usage(f,'other'),{})
