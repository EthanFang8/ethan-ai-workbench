import tempfile, unittest
from pathlib import Path
from core import Store,Fault
class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=Path(self.temp.name)/'db.sqlite';self.s=Store(self.path)
    def tearDown(self): self.s.close();self.temp.cleanup()
    def test_persistence_and_audit(self):
        a=self.s.add_agent({'name':'研究助手','role':'运营'}); t=self.s.add_task({'title':'测试','owner':a['id']})
        self.s.close();self.s=Store(self.path)
        self.assertEqual(self.s.snapshot()['tasks'][0]['id'],t['id'])
        self.assertEqual(len(self.s.snapshot()['events']),2)
    def test_validation_no_partial_write(self):
        with self.assertRaises(Fault):self.s.add_task({'title':' '})
        with self.assertRaises(Fault):self.s.add_agent({'name':'A','capacity':99})
        self.assertEqual(self.s.snapshot()['tasks'],[])
    def test_duplicate_and_sensitive(self):
        t=self.s.add_task({'title':'拟发布','risk':'publish','external_ref':'opc:351'})
        self.assertEqual(t['approval_required'],1)
        with self.assertRaises(Fault):self.s.add_task({'title':'重复','external_ref':'opc:351'})
        self.assertEqual(len(self.s.snapshot()['tasks']),1)
if __name__=='__main__':unittest.main()

class LifecycleTests(CoreTests):
    def test_manual_and_approval(self):
        t=self.s.add_task({'title':'测试人工','risk':'payment','mode':'manual'})
        def act(a,**kw):
            nonlocal t;t=self.s.action(t['id'],a,{'version':t['version'],**kw});return t['state']
        self.assertEqual(act('dispatch'),'approval')
        with self.assertRaises(Fault):act('manual_start')
        self.assertEqual(act('approve'),'queued')
        self.assertEqual(act('manual_start'),'working')
        with self.assertRaises(Fault):act('manual_result',evidence='')
        self.assertEqual(act('manual_result',evidence='文件/链接或记录'),'review')
        self.assertEqual(act('accept'),'done')
        with self.assertRaises(Fault):act('accept')
    def test_conflict_prevents_double_dispatch(self):
        a=self.s.add_agent({'name':'A'});t=self.s.add_task({'title':'测试','owner':a['id']})
        self.s.action(t['id'],'dispatch',{'version':t['version']})
        with self.assertRaises(Fault) as ctx:self.s.action(t['id'],'dispatch',{'version':t['version']})
        self.assertEqual(ctx.exception.status,409)

class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.s=Store(Path(self.tmp.name)/'db.sqlite');self.a=self.s.add_agent({'name':'A'});self.b=self.s.add_agent({'name':'B'});self.token=self.s.issue_token(self.a['id'],True);self.other=self.s.issue_token(self.b['id'],True)
    def tearDown(self):self.s.close();self.tmp.cleanup()
    def queue(self,title='one',priority='normal'):
        t=self.s.add_task({'title':title,'owner':self.a['id'],'priority':priority});return self.s.action(t['id'],'dispatch',{'version':t['version']})

    def test_renew_does_not_invalidate_stop_confirmation(self):
        from unittest.mock import patch
        tid = self.queue()['id']
        payload = {'lease': self.s.claim(self.token)['lease']}
        running = self.s.worker_action(self.token, tid, 'ack', payload)
        with patch('core.now', return_value=running['lease_until'] - 30):
            renewed = self.s.worker_action(self.token, tid, 'renew', payload)
        self.assertGreater(renewed['lease_until'], running['lease_until'])
        stop = {'version': running['version'], 'confirmed_unknown_effect': True}
        held = self.s.action(tid, 'stop', stop)
        self.assertEqual(held['state'], 'blocked')
        with self.assertRaises(Fault):
            self.s.worker_action(self.token, tid, 'renew', payload)
        draft = self.s.action(tid, 'resume', {'version': held['version'], 'confirmed_no_external_effect': True})
        self.s.action(tid, 'dispatch', {'version': draft['version']})
        new = self.s.claim(self.token)
        self.s.worker_action(self.token, tid, 'ack', {'lease': new['lease']})
        with self.assertRaises(Fault) as stale:
            self.s.action(tid, 'stop', stop)
        self.assertEqual(stale.exception.status, 409)

    def test_no_renew_before_ack(self):
        self.queue()
        c=self.s.claim(self.token)
        with self.assertRaises(Fault):
            self.s.worker_action(self.token,c['task']['id'],'renew',{'lease':c['lease']})
    def test_no_auto_resume(self):
        self.queue()
        aid=self.a['id']
        self.s.set_enabled(aid,False)
        self.s.set_enabled(aid,True)
        self.assertIsNone(self.s.claim(self.s.issue_token(aid,True)))

    def test_disable_resets_approval(self):
        a=self.a['id']
        t=self.s.add_task({'title':'sensitive','owner':a,'risk':'publish'})
        for op in ['dispatch','approve']:
            t=self.s.action(t['id'],op,{'version':t['version']})
        self.s.set_enabled(a,False)
        t=self.s.snapshot()['tasks'][0]
        self.assertEqual((t['state'],t['approved']),('draft',0))
        self.s.set_enabled(a,True)
        self.assertEqual(self.s.action(t['id'],'dispatch',{'version':t['version']})['state'],'approval')
    def test_claim_concurrency_capacity_and_isolation(self):
        from concurrent.futures import ThreadPoolExecutor
        self.queue('normal');high=self.queue('urgent','high')
        with ThreadPoolExecutor(max_workers=8) as e:claims=list(e.map(lambda _:self.s.claim(self.token),range(8)))
        got=[c for c in claims if c];self.assertEqual(len(got),1);self.assertEqual(got[0]['task']['id'],high['id']);self.assertIsNone(self.s.claim(self.other))
        lease=got[0]['lease']
        with self.assertRaises(Fault):self.s.worker_action(self.other,high['id'],'ack',{'lease':lease})
        self.s.worker_action(self.token,high['id'],'ack',{'lease':lease})
        t=self.s.worker_action(self.token,high['id'],'result',{'lease':lease,'evidence':'可复核文件'})
        self.assertEqual(t['state'],'review');self.assertIsNotNone(self.s.claim(self.token))
    def test_expiry_is_blocked_not_retried(self):
        t=self.queue();c=self.s.claim(self.token)
        with self.s.tx() as db:db.execute('UPDATE tasks SET lease_until=0 WHERE id=?',(t['id'],))
        self.assertEqual(self.s.expire(),1);self.assertIsNone(self.s.claim(self.token))
        t=self.s.snapshot()['tasks'][0];self.assertEqual(t['state'],'blocked')
        with self.assertRaises(Fault):self.s.action(t['id'],'resume',{'version':t['version']})
        with self.assertRaises(Fault):self.s.worker_action(self.token,t['id'],'ack',{'lease':c['lease']})
    def test_credentials_never_exposed(self):
        import json
        a=self.s.snapshot()['agents'][0]
        self.assertNotIn('token_hash',a);self.assertNotIn(self.token,json.dumps(self.s.snapshot()))
        with self.assertRaises(Fault):self.s.issue_token(self.a['id'],False)
class ImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.s=Store(Path(self.tmp.name)/'db.sqlite')
    def tearDown(self):self.s.close();self.tmp.cleanup()
    def test_import_preview_atomic_dedupe_and_safety(self):
        a=self.s.add_agent({'name':'研究助手'})
        src='任務編號,任務內容,指派給,狀態,結果\n351,第一条,研究助手,完成,链接\n352,第二条,未知,執行中,无\n351,重复,研究助手,完成,无'
        p=self.s.import_opc({'csv':src});self.assertEqual((p['incoming'],p['duplicates'],p['unassigned']),(2,1,1));self.assertEqual(self.s.snapshot()['tasks'],[])
        self.s.import_opc({'csv':src},True);ts=self.s.snapshot()['tasks'];self.assertEqual(len(ts),2)
        self.assertTrue(all(t['state']=='draft' and t['approval_required']==1 for t in ts));self.assertEqual(self.s.import_opc({'csv':src},True)['incoming'],0)
    def test_invalid_batch_does_not_write(self):
        with self.assertRaises(Fault):self.s.import_opc({'csv':'任务编号,任务内容\n1,可用\n,缺ID'},True)
        self.assertEqual(self.s.snapshot()['tasks'],[])
    def test_import_exact_1000_row_limit(self):
        csv='id,title\n'+'\n'.join(f'{i},synthetic task' for i in range(1000))
        self.assertEqual(self.s.import_opc({'csv':csv})['incoming'],1000)
        with self.assertRaises(Fault):self.s.import_opc({'csv':csv+'\n1000,synthetic overflow'},True)
        self.assertEqual(self.s.snapshot()['tasks'],[])

class SafetyAudit(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.s=Store(Path(self.tmp.name)/'db.sqlite')
    def tearDown(self):self.s.close();self.tmp.cleanup()
    def test_roster_dedupe_offline_and_backup(self):
        self.assertEqual(self.s.add_roster()['added'],6)
        self.assertEqual(self.s.add_roster()['added'],0)
        snap=self.s.snapshot();self.assertFalse(any(a['online'] or a['connected'] for a in snap['agents']))
        path=self.s.backup()['path'];import sqlite3
        with __import__('contextlib').closing(sqlite3.connect(path)) as db:self.assertEqual(db.execute('SELECT count(*) FROM agents').fetchone()[0],6)
    def test_revoke_live_lease_and_stale_writes(self):
        a=self.s.add_agent({'name':'A'});tok=self.s.issue_token(a['id'],True)
        t=self.s.add_task({'title':'测试','owner':a['id']});self.s.action(t['id'],'dispatch',{'version':t['version']})
        c=self.s.claim(tok);t=self.s.worker_action(tok,t['id'],'ack',{'lease':c['lease']})
        with self.assertRaises(Fault):self.s.action(t['id'],'stop',{'version':t['version']})
        t=self.s.action(t['id'],'stop',{'version':t['version'],'confirmed_unknown_effect':True})
        self.assertEqual(t['state'],'blocked')
        with self.assertRaises(Fault):self.s.worker_action(tok,t['id'],'result',{'lease':c['lease'],'evidence':'stale'})
        self.assertIsNone(self.s.claim(tok))
class ScheduledTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.s=Store(Path(self.tmp.name)/'db.sqlite')
    def tearDown(self):self.s.close();self.tmp.cleanup()
    def test_not_before_gate(self):
        from core import now
        a=self.s.add_agent({'name':'A'});tok=self.s.issue_token(a['id'],True)
        t=self.s.add_task({'title':'计划','owner':a['id'],'run_after':now()+3600,'due':now()+7200})
        self.s.action(t['id'],'dispatch',{'version':t['version']});self.assertIsNone(self.s.claim(tok))
        with self.s.tx() as db:db.execute('UPDATE tasks SET run_after=0 WHERE id=?',(t['id'],))
        self.assertIsNotNone(self.s.claim(tok))
        m=self.s.add_task({'title':'人工计划','mode':'manual','run_after':now()+3600})
        m=self.s.action(m['id'],'dispatch',{'version':m['version']})
        with self.assertRaises(Fault):self.s.action(m['id'],'manual_start',{'version':m['version']})
        with self.assertRaises(Fault):self.s.add_task({'title':'期限错误','run_after':100,'due':50})
class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.s=Store(Path(self.tmp.name)/'db.sqlite')
    def tearDown(self):self.s.close();self.tmp.cleanup()
    def test_workspace_defaults_and_persistence(self):
        self.assertEqual(self.s.workspace()['owner'],'管理员')
        self.s.set_workspace({'name':'独立团队','owner':'Tester'})
        path=self.s.path;self.s.close();self.s=Store(path)
        self.assertEqual(self.s.snapshot()['workspace'],{'name':'独立团队','owner':'Tester'})
        self.assertEqual(self.s.snapshot()['agents'],[])
