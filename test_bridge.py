import unittest, tempfile,threading,json
from pathlib import Path
from core import Store
from server import Server
from worker import Worker
from mcp_bridge import Bridge
class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.s=Store(Path(self.tmp.name)/'db.sqlite');self.server=Server(self.s);self.th=threading.Thread(target=self.server.serve_forever,daemon=True);self.th.start()
    def tearDown(self):self.server.shutdown();self.th.join();self.server.server_close();self.s.close();self.tmp.cleanup()
    def test_real_stdio_protocol_logic_against_http(self):
        a=self.s.add_agent({'name':'MCP Test'});tok=self.s.issue_token(a['id'],True)
        t=self.s.add_task({'title':'研究示例','owner':a['id']});t=self.s.action(t['id'],'dispatch',{'version':t['version']});b=Bridge(Worker(tok,self.server.origin))
        def rpc(method,params={}):return b.rpc({'jsonrpc':'2.0','id':1,'method':method,'params':params})['result']
        self.assertEqual(rpc('initialize')['protocolVersion'],'2025-11-25')
        self.assertEqual(len(rpc('tools/list')['tools']),6)
        def call(name,arguments={}):return rpc('tools/call',{'name':name,'arguments':arguments})
        c=call('claim_task');self.assertFalse(c['isError']);data=json.loads(c['content'][0]['text']);self.assertEqual(data['id'],t['id']);self.assertNotIn('lease_hash',data)
        self.assertFalse(call('ack_task',{'task_id':t['id']})['isError'])
        self.assertFalse(call('renew_task',{'task_id':t['id']})['isError'])
        self.assertFalse(call('submit_result',{'task_id':t['id'],'evidence':'verified reference'})['isError'])
        self.assertTrue(call('submit_result',{'task_id':t['id'],'evidence':'duplicate'})['isError'])
        self.assertEqual(self.s.snapshot()['tasks'][0]['state'],'review')
    def test_no_nonlocal_target(self):
        with self.assertRaises(ValueError):Worker('eaw_test','https://example.org:18777')
    def test_stdio_transport_process(self):
        import subprocess,os,sys
        a=self.s.add_agent({'name':'stdio-agent'});tok=self.s.issue_token(a['id'],True)
        t=self.s.add_task({'title':'stdio task','owner':a['id']});self.s.action(t['id'],'dispatch',{'version':t['version']})
        env={**os.environ,'EAW_AGENT_TOKEN':tok,'EAW_ORIGIN':self.server.origin,'PYTHONIOENCODING':'utf-8'}
        messages=[{'jsonrpc':'2.0','id':1,'method':'initialize','params':{}},{'jsonrpc':'2.0','method':'notifications/initialized'},{'jsonrpc':'2.0','id':2,'method':'tools/list'},{'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'claim_task','arguments':{}}},{'jsonrpc':'2.0','id':4,'method':'tools/call','params':{'name':'ack_task','arguments':{'task_id':t['id']}}},{'jsonrpc':'2.0','id':5,'method':'tools/call','params':{'name':'submit_result','arguments':{'task_id':t['id'],'evidence':'stdio tested evidence'}}}]
        r=subprocess.run([sys.executable,str(Path(__file__).with_name('mcp_bridge.py'))],input='\n'.join(map(json.dumps,messages))+'\n',text=True,encoding='utf-8',capture_output=True,env=env,timeout=10)
        self.assertEqual(r.returncode,0);self.assertEqual(r.stderr,'');self.assertNotIn(tok,r.stdout)
        replies=[json.loads(x) for x in r.stdout.splitlines()];self.assertEqual(len(replies),5);self.assertTrue(all(not x['result'].get('isError') for x in replies));self.assertEqual(self.s.snapshot()['tasks'][0]['state'],'review')
    def test_malformed_stdio_survives(self):
        import subprocess,sys,os
        tok=self.s.issue_token(self.s.add_agent({'name':'test'})['id'],True)
        calls=[dict(jsonrpc='2.0',method='tools/call',id=i,params=dict(name=name,arguments={})) for i,name in enumerate([[],{},'heartbeat'])]
        payload=b'\xff\n'+b''.join(json.dumps(c).encode()+b'\n' for c in calls)
        r=subprocess.run([sys.executable,str(Path(__file__).with_name('mcp_bridge.py'))],input=payload,capture_output=True,env=os.environ|dict(EAW_AGENT_TOKEN=tok,EAW_ORIGIN=self.server.origin),timeout=8,check=True)
        replies=list(map(json.loads,r.stdout.splitlines()))
        self.assertEqual(replies[0]['error']['code'],-32700)
        self.assertEqual([x['result']['isError'] for x in replies[1:]],[True,True,False])
        self.assertNotIn(tok.encode(),r.stdout+r.stderr)
    def test_bridge_loss_requires_review(self):
        aid=self.s.add_agent({'name':'local'})['id']
        worker=Worker(self.s.issue_token(aid,True),self.server.origin)
        t=self.s.add_task({'title':'local','owner':aid})
        self.s.action(t['id'],'dispatch',{'version':t['version']})
        b=Bridge(worker)
        b.tool('claim_task',{})
        b.tool('ack_task',dict(task_id=t['id']))
        replacement=Bridge(worker)
        with self.assertRaises(RuntimeError):replacement.tool('submit_result',dict(task_id=t['id'],evidence='late'))
        self.s.recover_interrupted()
        self.assertIsNone(replacement.tool('claim_task',{}))
        with self.assertRaises(RuntimeError):b.tool('submit_result',dict(task_id=t['id'],evidence='late'))
        self.assertEqual(self.s.snapshot()['tasks'][0]['state'],'blocked')

    def retry_claim(self):
        aid = self.s.add_agent({'name': 'retry'})['id']
        bridge = Bridge(Worker(self.s.issue_token(aid, True), self.server.origin))
        task = self.s.add_task({'title': 'local retry', 'owner': aid})
        tid = task['id']
        self.s.action(tid, 'dispatch', {'version': task['version']})
        first = bridge.tool('claim_task', {})
        self.assertNotIn('lease', first)
        first_args = {'task_id': tid, 'receipt_id': first['receipt_id']}
        running = bridge.tool('ack_task', first_args)
        held = self.s.action(tid, 'stop', {'version': running['version'], 'confirmed_unknown_effect': True})
        draft = self.s.action(tid, 'resume', {'version': held['version'], 'confirmed_no_external_effect': True})
        self.s.action(tid, 'dispatch', {'version': draft['version']})
        second = bridge.tool('claim_task', {})
        self.assertNotIn('lease', second)
        second_args = {'task_id': tid, 'receipt_id': second['receipt_id']}
        return bridge, first_args, second_args

    def test_retry_rejects_late_ack(self):
        bridge, first, second = self.retry_claim()
        with self.assertRaises((ValueError, RuntimeError)):
            bridge.tool('ack_task', first)
        self.assertEqual(self.s.snapshot()['tasks'][0]['state'], 'claimed')
        self.assertNotEqual(first, second)
        self.assertNotIn(second['receipt_id'], json.dumps(self.s.snapshot()))
        self.assertEqual(bridge.tool('ack_task', second)['state'], 'working')

    def test_retry_rejects_late_result(self):
        bridge, first, second = self.retry_claim()
        bridge.tool('ack_task', second)
        with self.assertRaises((ValueError, RuntimeError)):
            bridge.tool('submit_result', dict(first, evidence='stale'))
        self.assertEqual(self.s.snapshot()['tasks'][0]['evidence'], '')
        result = bridge.tool('submit_result', dict(second, evidence='current'))
        self.assertEqual((result['state'], result['evidence']), ('review', 'current'))

    def test_retry_requires_current_receipt_for_all_actions(self):
        bridge, first, second = self.retry_claim()
        with self.assertRaises((ValueError, RuntimeError)):
            bridge.tool('ack_task', {'task_id': first['task_id']})
        bridge.tool('ack_task', second)
        for name, extra in [('renew_task', {}), ('report_blocker', {'reason': 'late'}),
                            ('submit_result', {'evidence': 'late'})]:
            for args in [first, {'task_id': first['task_id']}]:
                with self.assertRaises((ValueError, RuntimeError)):
                    bridge.tool(name, {**args, **extra})
        self.assertEqual(bridge.tool('renew_task', second)['state'], 'working')
        self.assertEqual(bridge.tool('report_blocker', dict(second, reason='local'))['state'], 'blocked')
