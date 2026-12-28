import json,tempfile,threading,unittest
from pathlib import Path
from http.server import BaseHTTPRequestHandler,HTTPServer
from core import Store
from server import Server
from worker import Worker
from model_adapter import ChatAdapter
class Provider(BaseHTTPRequestHandler):
    def log_message(self,*_):pass
    def do_POST(self):
        self.server.calls+=1
        d=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.last=d
        if self.server.fail:
            self.send_response(503);self.end_headers();return
        r=json.dumps({'choices':[{'message':{'content':'synthetic response only'}}]}).encode()
        self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(r)));self.end_headers();self.wfile.write(r)
class ModelAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=Store(Path(self.tmp.name)/'test.db');self.server=Server(self.store)
        self.provider=HTTPServer(('127.0.0.1',0),Provider);self.provider.calls=0;self.provider.fail=False
        self.threads=[threading.Thread(target=x.serve_forever,daemon=True) for x in (self.server,self.provider)]
        for t in self.threads:t.start()
        a=self.store.add_agent({'name':'mock'});self.agent=a['id'];tok=self.store.issue_token(self.agent,True)
        self.worker=Worker(tok,self.server.origin)
        self.adapter=ChatAdapter('http://127.0.0.1:'+str(self.provider.server_port)+'/v1/chat/completions','mock-model','mock-key')
    def tearDown(self):
        for s in (self.provider,self.server):s.shutdown();s.server_close()
        for t in self.threads:t.join()
        self.store.close();self.tmp.cleanup()
    def task(self,risk='normal'):
        t=self.store.add_task({'title':'Synthetic task','detail':'Test only','owner':self.agent,'risk':risk})
        t=self.store.action(t['id'],'dispatch',{'version':t['version']})
        if t['state']=='approval':t=self.store.action(t['id'],'approve',{'version':t['version']})
        return t
    def test_explicit_send_and_real_local_http_loop(self):
        first=self.task();second=self.task()
        with self.assertRaises(ValueError):self.adapter.run_one(self.worker,second['id'])
        self.assertEqual(self.provider.calls,0)
        self.assertEqual(self.adapter.run_one(self.worker,second['id'],True)['status'],'review')
        self.assertEqual(self.provider.calls,1)
        self.assertEqual(self.provider.last['model'],'mock-model')
        rows={t['id']:t for t in self.store.snapshot()['tasks']};self.assertIn('synthetic response',rows[second['id']]['evidence']);self.assertEqual(rows[first['id']]['state'],'queued')
        self.assertEqual(self.adapter.run_one(self.worker,second['id'],True)['status'],'no_task')
    def test_sensitive_tasks_not_transmitted(self):
        t=self.task('payment')
        self.assertEqual(self.adapter.run_one(self.worker,t['id'],True)['status'],'blocked')
        self.assertEqual(self.provider.calls,0)
    def test_provider_failure_blocks_without_retry(self):
        t=self.task();self.provider.fail=True
        self.assertEqual(self.adapter.run_one(self.worker,t['id'],True)['status'],'blocked')
        self.assertEqual(self.provider.calls,1)
        self.assertEqual(self.adapter.run_one(self.worker,t['id'],True)['status'],'no_task')
    def test_reject_plain_remote_or_credentials_in_url(self):
        for u in ['http://example.com/v1','https://user:key@example.com/v1','https://example.com/v1?key=x']:
            with self.assertRaises(ValueError):ChatAdapter(u,'mock','mock-key')

    def test_exact_task_id_prevents_wrong_member_and_cli(self):
        other=self.store.add_agent({'name':'other'})['id']
        t=self.store.add_task({'title':'Other private task','owner':other})
        self.store.action(t['id'],'dispatch',{'version':t['version']})
        mine=self.task()
        self.assertEqual(self.adapter.run_one(self.worker,t['id'],True)['status'],'no_task')
        self.assertEqual(self.provider.calls,0)
        import subprocess,sys,os
        env=os.environ|{'EAW_AGENT_TOKEN':self.worker.token,'EAW_ORIGIN':self.server.origin,'EAW_MODEL_API_KEY':'mock-key'}
        result=subprocess.run([sys.executable,str(Path(__file__).with_name('model_adapter.py')),'--endpoint',self.adapter.endpoint,'--model','mock-model','--task-id',mine['id'],'--authorize-send-task-text'],env=env,capture_output=True,text=True,encoding='utf-8',timeout=10)
        self.assertEqual(result.returncode,0,result.stderr);self.assertEqual(json.loads(result.stdout)['status'],'review')
        self.assertEqual(self.provider.calls,1);self.assertNotIn('mock-key',result.stdout)
    def test_boolean_permission_only(self):
        t=self.task()
        for flag in ('false',1,{},None):
            with self.assertRaises(ValueError):self.adapter.run_one(self.worker,t['id'],flag)
        self.assertEqual(self.provider.calls,0)
        self.assertEqual(self.store.snapshot()['tasks'][0]['state'],'queued')
