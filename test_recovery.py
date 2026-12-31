import unittest,tempfile,contextlib
import sqlite3, subprocess, sys
from unittest.mock import patch
from pathlib import Path
from core import Store,Fault,write_checked_copy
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

    def queued_backup(self):
        a = self.s.add_agent({'name': 'local test'})
        token = self.s.issue_token(a['id'], True)
        t = self.s.add_task({'title': 'synthetic', 'owner': a['id']})
        self.s.action(t['id'], 'dispatch', {'version': t['version']})
        return self.s.backup()['path'], token

    def test_crashed_restore_never_exposes_queue(self):
        backup, token = self.queued_backup()
        dst = self.root / 'recovered'
        # Interrupt the child inside the safety transaction before commit.
        code = '''import os,sys
from restore_backup import restore, Store
Store.update = staticmethod(lambda *args: os._exit(27))
restore(sys.argv[1], sys.argv[2])
'''
        child = subprocess.run([sys.executable, '-c', code, backup, str(dst)],
                               cwd=Path(__file__).parent, timeout=10)
        self.assertEqual(child.returncode, 27)
        if (dst / 'workbench.sqlite3').exists():
            with contextlib.closing(Store(dst / 'workbench.sqlite3')) as view:
                self.assertFalse(view.snapshot()['agents'][0]['connected'])
        self.assertFalse(dst.exists())
        with contextlib.closing(Store(restore(backup, dst))) as recovered:
            with self.assertRaises(Fault):
                recovered.claim(token)
            self.assertEqual(recovered.snapshot()['tasks'][0]['state'], 'blocked')

    def test_failed_restore_can_retry_same_destination(self):
        backup, _ = self.queued_backup()
        dst = self.root / 'retry'
        with patch.object(Store, 'event', side_effect=sqlite3.OperationalError('interrupted')):
            with self.assertRaises(sqlite3.OperationalError):
                restore(backup, dst)
        self.assertFalse(dst.exists())
        self.assertTrue(restore(backup, dst).is_file())

    def test_failed_integrity_check_leaves_no_backup(self):
        connect = sqlite3.connect
        class FailedCheck(sqlite3.Connection):
            def execute(self, sql, *args):
                if 'quick_check' in sql.lower():
                    raise sqlite3.OperationalError('simulated check failure')
                return super().execute(sql, *args)
        with patch('core.sqlite3.connect', side_effect=lambda p: connect(p, factory=FailedCheck)):
            with self.assertRaises(sqlite3.OperationalError):
                self.s.backup()
        self.assertEqual(list((self.root / 'backups').glob('*.sqlite3')), [])

    def test_concurrent_destination_is_preserved(self):
        backup, _ = self.queued_backup()
        dst = self.root / 'race'
        other = dst / 'workbench.sqlite3'

        def competing_writer(db, pending):
            write_checked_copy(db, pending)
            dst.mkdir()
            other.write_bytes(b'unrelated')

        with patch('restore_backup.write_checked_copy', side_effect=competing_writer):
            with self.assertRaises(FileExistsError):
                restore(backup, dst)
        self.assertEqual(other.read_bytes(), b'unrelated')

    def test_failed_commit_does_not_leave_open_transaction(self):
        task = self.s.add_task({'title': 'transaction test'})
        with self.assertRaises(sqlite3.IntegrityError):
            with self.s.tx() as db:
                # A deferred constraint fails only when the transaction commits.
                db.execute('PRAGMA defer_foreign_keys=ON')
                db.execute('UPDATE tasks SET owner=? WHERE id=?', ('missing', task['id']))
        self.assertFalse(self.s.db.in_transaction)
        self.assertIsNone(self.s.snapshot()['tasks'][0]['owner'])
        self.assertEqual(self.s.add_agent({'name': 'after rollback'})['name'], 'after rollback')
