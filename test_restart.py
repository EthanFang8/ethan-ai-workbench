import contextlib,json,subprocess,sys,tempfile,unittest,urllib.request
from pathlib import Path
from core import Store,Fault
from workspace_lock import WorkspaceLock,WorkspaceBusy

ROOT=Path(__file__).resolve().parent
class RestartTest(unittest.TestCase):
    def test_lock_release_on_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            with WorkspaceLock(tmp):
                with self.assertRaises(WorkspaceBusy):WorkspaceLock(tmp)
            with WorkspaceLock(tmp):pass
    def test_actual_process_crash_then_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            s=Store(p/'workbench.sqlite3')
            a=s.add_agent({'name':'test-agent'});tok=s.issue_token(a['id'],True)
            t=s.add_task({'title':'crash test','owner':a['id']})
            s.action(t['id'],'dispatch',{'version':t['version']})
            s.close()
            def launch():
                child=subprocess.Popen([sys.executable,str(ROOT/'server.py'),'--data',tmp,'--port','0','--no-open'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',env=__import__('os').environ|{'PYTHONUTF8':'1'})
                self.addCleanup(lambda: child.poll() is None and child.kill())
                lines=[child.stdout.readline() for _ in range(3)]
                self.assertTrue(lines[2].startswith('http://127.0.0.1:'))
                return child,lines[2].strip().split('/#')[0]
            def post(origin,action,data):
                req=urllib.request.Request(origin+'/api/worker/'+action,json.dumps(data).encode(),headers={'Authorization':'Bearer '+tok,'Content-Type':'application/json'})
                with urllib.request.urlopen(req,timeout=5) as res:return json.load(res)['data']
            child,origin=launch()
            try:
                task=post(origin,'claim',{})
                lease=task['lease']
                post(origin,'ack',{'task_id':t['id'],'lease':lease})
                other=subprocess.run([sys.executable,str(ROOT/'server.py'),'--data',tmp,'--port','0','--no-open'],capture_output=True,timeout=8)
                self.assertNotEqual(other.returncode,0)
                self.assertEqual(post(origin,'renew',{'task_id':t['id'],'lease':lease})['state'],'working')
            finally:
                child.kill();child.communicate(timeout=5)
            restarted,new_origin=launch()
            try:
                with contextlib.closing(Store(p/'workbench.sqlite3')) as view:
                    snap=view.snapshot()
                    self.assertEqual(snap['tasks'][0]['state'],'blocked')
                    self.assertTrue(any(e['action']=='restart_hold' for e in snap['events']))
                    self.assertFalse(snap['agents'][0]['online'])
                self.assertIsNone(post(new_origin,'claim',{}))
                with self.assertRaises(urllib.error.HTTPError) as e:post(new_origin,'result',{'task_id':t['id'],'lease':lease,'evidence':'late'})
                with e.exception:self.assertEqual(e.exception.code,403)
            finally:restarted.kill();restarted.communicate(timeout=5)
