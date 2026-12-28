import unittest,tempfile,contextlib
from pathlib import Path
from core import Store,Fault
from restore_backup import restore
class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name);self.s=Store(self.root/'main.db')
    def tearDown(self): self.s.close(); self.tmp.cleanup()
    def test_disable_revokes_not_reenable_old_token(self):
        a=self.s.add_agent({'name':'A'});tok=self.s.issue_token(a['id'],True)
        self.s.set_enabled(a['id'],False);self.s.set_enabled(a['id'],True)
        with self.assertRaises(Fault):self.s.claim(tok)
        self.assertFalse(self.s.snapshot()['agents'][0]['connected'])
    def test_recovery_holds_tasks_and_revokes_credentials(self):
        a=self.s.add_agent({'name':'A'});tok=self.s.issue_token(a['id'],True)
        t=self.s.add_task({'title':'Recover','owner':a['id']});self.s.action(t['id'],'dispatch',{'version':t['version']})
        b=self.s.backup()['path'];dst=self.root/'recovery';out=restore(b,dst)
        c=Store(out)
        try:
            self.assertFalse(c.snapshot()['agents'][0]['connected']);self.assertEqual(c.snapshot()['tasks'][0]['state'],'blocked')
            with self.assertRaises(Fault):c.claim(tok)
            with self.assertRaises(ValueError):restore(b,dst)
        finally:c.close()
        self.assertEqual(self.s.snapshot()['tasks'][0]['state'],'queued')
