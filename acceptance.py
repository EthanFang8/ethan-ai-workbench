"""Isolated local HTTP regression. Run python acceptance.py."""
import http.client as http,json,subprocess,sys,tempfile,socket,time,contextlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
root=Path(__file__).resolve().parent
@contextlib.contextmanager
def running(folder,base=root):
    global origin,port,admin
    cmd=[sys.executable,"server.py"]
    p=subprocess.Popen(cmd+['--no-open','--port','0','--data',folder],cwd=base,stdout=subprocess.PIPE,text=True,encoding='utf8',errors='replace')
    try:
        for line in p.stdout:
            if line.startswith('http://127.0.0.1:'):break
        else:raise RuntimeError('startup failed')
        origin,admin=line.strip().split('/#')
        port=int(origin.rsplit(':',1)[1])
        yield p
    finally:
        if p.poll() is None:
            with contextlib.suppress(OSError):api('shutdown',dict(confirmed=True))
        assert p.wait(timeout=8)==0
def api(path,data=None,key=None,status=200,**headers):
    c=http.HTTPConnection('127.0.0.1',port,timeout=5)
    try:
        c.request('GET' if data is None else 'POST','/api/'+path,None if data is None else json.dumps(data),{'Authorization':'Bearer '+(key or admin),'Content-Type':'application/json',**headers})
        r=c.getresponse()
        raw=r.read()
        assert r.status==status,(path,r.status,status)
        if status==200:return json.loads(raw)['data']
    finally:c.close()
def blackbox(p):
    def member(name):
        a=api('agents',dict(name=name))['id']
        return a,api('agent-token',dict(agent_id=a,confirmed=True))['token']
    a,k=member('A')
    b,l=member('B')
    def queue():
        t=api('tasks',dict(title='local',owner=a))
        api('task-action',dict(action='dispatch',task_id=t['id'],version=t['version']))
        return t['id']
    tid=queue()
    with ThreadPoolExecutor(8) as pool:
        c,=[x for x in pool.map(lambda _:api('worker/claim',{},k),range(8)) if x]
    d=dict(task_id=tid,lease=c['lease'])
    print('1 exclusive claim')
    api('worker/ack',d,l,403)
    api('state',None,k,401)
    print('2 scope')
    api('agent-token',dict(agent_id=a,confirmed=True),status=409)
    api('agent-enabled',dict(agent_id=a,enabled=False),status=409)
    print('3 active locks')
    s=json.dumps(api('state'))
    assert all(x not in s for x in (admin,k,l,d['lease'],'lease_hash','token_hash'))
    print('4 snapshot')
    api('worker/renew',d,k,409)
    t=api('worker/ack',d,k)
    api('task-action',dict(action='stop',task_id=tid,version=t['version'],confirmed_unknown_effect=True))
    api('worker/result',dict(d,evidence='late'),k,403)
    print('5 revoked')
    for h in [{'Host':'invalid.invalid'},{'Origin':'https://invalid.invalid'}]:api('state',status=403,**h)
    print('6 host origin')
    time.sleep(.2)
    with contextlib.ExitStack() as stack:
        for i in range(16):
            conn=stack.enter_context(socket.create_connection(('127.0.0.1',port),timeout=3))
            conn.sendall(b'GET / HTTP/1.1\r\n')
        time.sleep(.2)
        api('state',status=503)
    time.sleep(.3)
    api('state')
    print('7 capacity recovery')
    tid=queue()
    def race(i):
        try:
            if i==0:return api('shutdown',dict(confirmed=True))
            return api('worker/claim',{},k)
        except OSError:return None
        except AssertionError as e:
            if e.args[0][1]!=503:raise
    with ThreadPoolExecutor(8) as pool:out=list(pool.map(race,range(8)))
    assert out[0]['held']==sum(x is not None for x in out[1:])
    assert p.wait(timeout=8)==0
    print('8 shutdown race')
if __name__=='__main__':
    with tempfile.TemporaryDirectory() as folder:
        with running(folder) as p:blackbox(p)
        with running(folder):
            assert all(t['state'] in ('blocked','queued') for t in api('state')['tasks'])
            print('restart OK')
