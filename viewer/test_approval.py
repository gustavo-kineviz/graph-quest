"""Synthetic approvals. No live window access."""
import os
import tempfile
from unittest import TestCase
from unittest.mock import Mock,patch

tmp = tempfile.TemporaryDirectory()
with patch.dict(os.environ,AGENT_HARNESS_DIR=tmp.name,AGENT_HARNESS_CONFIG=tmp.name+'/none'):
    import server as s

PROMPT = """Would you like to run the following command?

  Approval

  Reason: Example request

  $ echo example


› 1. Yes, proceed (y)
  2. Yes, and remember (p)
  3. No, and tell Codex what to do instead (esc)

Press enter to confirm or esc to cancel"""


class Approval(TestCase):
    def setUp(self):
        self.session=dict(sessionId='test',pid=5,startedAt=100,terminal='kitty')
        self.screen=PROMPT
        self.answers=[]
        def command(kpid,kind,*args,stdin=None):
            if kind=='get-text':
                return Mock(returncode=0,stdout=self.screen)
            self.answers.append(stdin)
            return Mock(returncode=0)
        for p in [patch.object(s,'_PROMPTS',{}),patch.object(s,'kitty',command),
                  patch.object(s,'_codex_target',return_value=('kitty',4,'2'))]:
            p.start()
            self.addCleanup(p.stop)
        chat={}
        s._check_approval(self.session,chat)
        self.token=chat['pending']['token']

    def test_once(self):
        self.assertEqual(s.decide_codex(self.session,self.token,'acceptForSession')[0],409)
        self.assertEqual(s.decide_codex(self.session,self.token,'accept')[0],200)
        self.assertEqual(s.decide_codex(self.session,self.token,'accept')[0],409)
        self.assertEqual(self.answers,['y'])

    def test_changed(self):
        self.screen=PROMPT.replace('echo example','echo different')
        self.assertEqual(s.decide_codex(self.session,self.token,'accept')[0],409)
        self.assertFalse(self.answers)

    def test_incomplete(self):
        for screen in (PROMPT.replace('example','…'),PROMPT.replace('› 1.','1.'),PROMPT+'\nnext'):
            self.assertIsNone(s._command_dialog(screen))

    def test_decline(self):
        self.assertEqual(s.decide_codex(self.session,self.token,'decline')[0],200)
        self.assertEqual(self.answers,['\x1b'])
