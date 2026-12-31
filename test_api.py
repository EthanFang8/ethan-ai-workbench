import json, sqlite3, tempfile, threading, unittest, urllib.request, urllib.error
from pathlib import Path
from core import Store
from server import Server
class APITests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=Store(Path(self.tmp.name)/'db.sqlite');self.srv=Server(self.store);self.thread=threading.Thread(target=self.srv.serve_forever,daemon=True);self.thread.start()
    def tearDown(self):
        self.srv.shutdown();self.thread.join();self.srv.server_close();self.store.close();self.tmp.cleanup()
    def req(self,path,body=None,token=None,headers=None):
        h=dict(headers or {})
        if token:h['Authorization']='Bearer '+token
        if body is not None:h['Content-Type']='application/json'
        r=urllib.request.Request(self.srv.origin+path,data=json.dumps(body).encode() if body is not None else None,headers=h)
        try:
            with urllib.request.urlopen(r,timeout=3) as x:return x.status,json.loads(x.read())
        except urllib.error.HTTPError as e:
            with e:return e.code,json.loads(e.read())
    def test_admin_auth_and_csrf(self):
        self.assertEqual(self.req('/api/state')[0],401)
        self.assertEqual(self.req('/api/state',token=self.srv.admin)[0],200)
        self.assertEqual(self.req('/api/tasks',{'title':'X'},self.srv.admin,{'Origin':'https://evil.invalid'})[0],403)
        self.assertEqual(self.req('/api/state',token=self.srv.admin,headers={'Host':'evil.invalid'})[0],403)
    def test_worker_not_admin_and_end_to_end(self):
        a=self.req('/api/agents',{'name':'Demo'},self.srv.admin)[1]['data']
        tok=self.req('/api/agent-token',{'agent_id':a['id'],'confirmed':True},self.srv.admin)[1]['data']['token']
        self.assertEqual(self.req('/api/tasks',{'title':'bad'},tok)[0],401)
        t=self.req('/api/tasks',{'title':'测试','owner':a['id']},self.srv.admin)[1]['data']
        t=self.req('/api/task-action',{'task_id':t['id'],'action':'dispatch','version':t['version']},self.srv.admin)[1]['data']
        self.assertEqual(t['state'],'queued')
        c=self.req('/api/worker/claim',{},tok)[1]['data'];self.assertIsNotNone(c)
        payload={'task_id':c['task']['id'],'lease':c['lease']}
        self.assertEqual(self.req('/api/worker/ack',payload,tok)[0],200)
        payload['evidence']='结果与凭证'
        t=self.req('/api/worker/result',payload,tok)[1]['data'];self.assertEqual(t['state'],'review')
        t=self.req('/api/task-action',{'task_id':t['id'],'action':'accept','version':t['version']},self.srv.admin)[1]['data'];self.assertEqual(t['state'],'done')
    def test_shutdown_requires_owner_and_freezes_claims(self):
        a=self.req('/api/agents',{'name':'Demo'},self.srv.admin)[1]['data']
        tok=self.req('/api/agent-token',{'agent_id':a['id'],'confirmed':True},self.srv.admin)[1]['data']['token']
        t=self.req('/api/tasks',{'title':'Shutdown','owner':a['id']},self.srv.admin)[1]['data']
        self.req('/api/task-action',{'task_id':t['id'],'action':'dispatch','version':t['version']},self.srv.admin)
        self.req('/api/worker/claim',{},tok)
        self.assertEqual(self.req('/api/shutdown',{'confirmed':True},tok)[0],401)
        self.assertEqual(self.req('/api/shutdown',{},self.srv.admin)[0],400)
        self.assertEqual(self.req('/api/shutdown',{'confirmed':True},self.srv.admin)[1]['data']['held'],1)
        self.thread.join(timeout=3)
        self.assertFalse(self.thread.is_alive())
        self.assertEqual(self.store.snapshot()['tasks'][0]['state'],'blocked')
    def test_invalid_worker_id_and_oversize_csv_controlled_error(self):
        a=self.req('/api/agents',{'name':'Malformed test'},self.srv.admin)[1]['data']
        tok=self.req('/api/agent-token',{'agent_id':a['id'],'confirmed':True},self.srv.admin)[1]['data']['token']
        for bad in ([],{},None,True,'short'):
            self.assertEqual(self.req('/api/worker/ack',{'task_id':bad,'lease':'bogus'},tok)[0],400)
        self.assertEqual(self.req('/api/import-preview',{'csv':'id,title\n1,'+'x'*140000},self.srv.admin)[0],400)
        self.assertEqual(self.store.snapshot()['tasks'],[])
    def test_duplicate_http_headers_rejected(self):
        import http.client
        def send(headers):
            c=http.client.HTTPConnection('127.0.0.1',self.srv.server_port,timeout=4)
            try:
                c.putrequest('POST','/api/tasks',skip_host=True)
                for k,v in headers:c.putheader(k,v)
                c.endheaders()
                response=c.getresponse();status=response.status;response.read();return status
            finally:c.close()
        h=[('Host',self.srv.host),('Authorization','Bearer '+self.srv.admin)]
        self.assertEqual(send(h+[('Host','evil.invalid'),('Content-Length','0')]),403)
        self.assertEqual(send(h+[('Origin',self.srv.origin),('Origin','https://evil.invalid'),('Content-Length','0')]),403)
        self.assertEqual(send(h+[('Content-Length','0'),('Content-Length','1')]),400)
        self.assertEqual(send(h+[('Authorization','Bearer invalid'),('Content-Length','0')]),401)
        self.assertEqual(self.store.snapshot()['tasks'],[])
    def test_approval_flag_type(self):
        for flag in ('true',1,None):
            self.assertEqual(self.req('/api/tasks',dict(title='review',approval_required=flag),self.srv.admin)[0],400)
        self.assertFalse(self.store.snapshot()['tasks'])
    def test_integer_version_only(self):
        t=self.store.add_task(dict(title='version',mode='manual'))
        for version in (True,1.0):
            self.assertEqual(self.req('/api/task-action',dict(task_id=t['id'],action='dispatch',version=version),self.srv.admin)[0],409)
        self.assertEqual(self.store.snapshot()['tasks'][0]['state'],'draft')
    def test_member_submission_is_scoped(self):
        a,b=[self.store.add_agent(dict(name=name))['id'] for name in ['A','B']]
        ka,kb=[self.store.issue_token(i,True) for i in (a,b)]
        t=self.store.add_task(dict(title='隔离',owner=a))
        self.store.action(t['id'],'dispatch',dict(version=t['version']))
        c=self.store.claim(ka)
        d=dict(task_id=t['id'],lease=c['lease'])
        self.store.worker_action(ka,t['id'],'ack',d)
        self.assertEqual(self.req('/api/worker/result',dict(d,evidence='test'),kb)[0],403)
        self.assertEqual(self.store.snapshot()['tasks'][0]['state'],'working')
    def test_text_validation(self):
        self.assertEqual(self.req('/api/tasks',dict(title='invalid'+chr(0xd800)),self.srv.admin)[0],400)
        self.assertFalse(self.store.snapshot()['tasks'])

    def test_retry_shutdown_after_writer_releases_database(self):
        admin = self.srv.admin
        member = self.store.add_agent({'name': 'local worker'})
        key = self.store.issue_token(member['id'], True)
        t = self.store.add_task({'owner': member['id'], 'title': 'shutdown retry'})
        self.store.action(t['id'], 'dispatch', {'version': t['version']})
        claim = self.store.claim(key)
        payload = {'task_id': t['id'], 'lease': claim['lease']}
        self.store.worker_action(key, t['id'], 'ack', payload)
        self.store.db.execute('PRAGMA busy_timeout=50')
        other = sqlite3.connect(self.store.path)
        try:
            other.execute('BEGIN IMMEDIATE')
            status, body = self.req('/api/shutdown', {'confirmed': True}, admin)
        finally:
            other.close()
        self.assertFalse(self.srv.closing.is_set())
        self.assertEqual(status, 503)
        self.assertNotIn(str(self.store.path), body['error'])
        self.assertEqual(self.req('/api/state', token=admin)[0], 200)
        self.assertEqual(self.req('/api/worker/renew', payload, key)[0], 200)
        status, body = self.req('/api/shutdown', {'confirmed': True}, admin)
        self.assertEqual((status, body['data']['held']), (200, 1))
        self.thread.join(timeout=3)
        self.assertFalse(self.thread.is_alive())
        self.assertEqual(self.store.snapshot()['tasks'][0]['state'], 'blocked')
