import argparse, json, sqlite3, secrets, sys, os, threading, time, webbrowser, subprocess, socket
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from core import Store,Fault
from workspace_lock import WorkspaceLock,WorkspaceBusy

HERE=Path(__file__).resolve().parent
VERSION='0.23-beta13'
def data_dir():
    if sys.platform=='win32':return Path(os.environ.get('LOCALAPPDATA',Path.home()))/'AI Workbench'
    if sys.platform=='darwin':return Path.home()/'Library'/'Application Support'/'AI Workbench'
    return Path.home()/'.local'/'share'/'ai-workbench'
class Server(ThreadingHTTPServer):
    daemon_threads=True
    allow_reuse_address=False
    def __init__(self,store,port=0,token=None):
        self.store=store;self.admin=token or secrets.token_urlsafe(32);self.slots=threading.BoundedSemaphore(16);self.closing=threading.Event()
        super().__init__(('127.0.0.1',port),Handler)
        self.host=f'127.0.0.1:{self.server_port}';self.origin='http://'+self.host
    def process_request(self,request,client_address):
        if not self.slots.acquire(blocking=False):
            # Windows can reset the socket if closed with unread request bytes.
            # Bound overload handling on the accept thread.
            try:
                request.settimeout(.025)
                request.sendall(b'HTTP/1.0 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\n\r\n')
                request.shutdown(socket.SHUT_WR)
                request.recv(8192)
            except OSError:pass
            self.shutdown_request(request);return
        try:super().process_request(request,client_address)
        except BaseException:self.slots.release();raise
    def process_request_thread(self,request,client_address):
        try:super().process_request_thread(request,client_address)
        finally:self.slots.release()
class Handler(BaseHTTPRequestHandler):
    server_version='AIWorkbench'
    def setup(self):
        super().setup();self.connection.settimeout(12)
    def log_message(self,fmt,*args):pass
    def send_bytes(self,code,body,mime='application/json; charset=utf-8'):
        self.send_response(code);self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
        self.end_headers();self.wfile.write(body)
    def json(self,code,data):self.send_bytes(code,json.dumps(data,ensure_ascii=False).encode())
    def body(self):
        if self.headers.get_all('Transfer-Encoding'):raise Fault('不支持分块请求',400)
        if len(self.headers.get_all('Content-Length') or [])>1:raise Fault('重复请求长度头',400)
        try:n=int(self.headers.get('Content-Length','0'))
        except ValueError:raise Fault('请求长度无效')
        if not 0<=n<=1024*1024:raise Fault('请求过大',413)
        if n==0:return {}
        if self.headers.get_content_type()!='application/json':raise Fault('要求JSON请求',415)
        try:v=json.loads(self.rfile.read(n))
        except (UnicodeError,ValueError,RecursionError):raise Fault('JSON格式无效')
        if not isinstance(v,dict):raise Fault('请求必须是对象')
        return v
    def auth(self):
        if self.headers.get_all('Host')!=[self.server.host]:raise Fault('拒绝非本地或重复Host',403)
        origins=self.headers.get_all('Origin') or []
        if origins and origins!=[self.server.origin]:raise Fault('拒绝跨域或重复Origin',403)
    def token(self):
        headers=self.headers.get_all('Authorization') or []
        if len(headers)!=1:raise Fault('需要单一认证头',401)
        v=headers[0]
        if not v.isascii() or not v.startswith('Bearer ') or not 10<len(v)<200:raise Fault('需要认证',401)
        return v[7:]
    def admin(self):
        if not secrets.compare_digest(self.token(),self.server.admin):raise Fault('管理员认证失败',401)
    def route(self,method):
        self.auth();path=urlsplit(self.path).path
        if method=='GET' and path in ('/','/style.css','/app.js'):
            fn={'/':'index.html','/style.css':'style.css','/app.js':'app.js'}[path]
            mime={'/':'text/html; charset=utf-8','/style.css':'text/css; charset=utf-8','/app.js':'application/javascript; charset=utf-8'}[path]
            return self.send_bytes(200,(HERE/'web'/fn).read_bytes(),mime)
        if not path.startswith('/api/'):raise Fault('未找到',404)
        if path.startswith('/api/worker/'):self.token()
        else:self.admin()
        body=self.body() if method=='POST' else None
        # The shutdown gate and the last mutation share a lock; never hold it during socket IO.
        with self.server.store.lock:
            if self.server.closing.is_set():raise Fault('工作台正在退出',503)
            response=self.route_locked(method,path,body)
        try:self.json(200,response)
        finally:
            if path=='/api/shutdown' and self.server.closing.is_set():
                threading.Thread(target=self.server.shutdown,daemon=True).start()
    def route_locked(self,method,path,body):
        if path.startswith('/api/worker/'):
            if method!='POST':raise Fault('方法不允许',405)
            token=self.token();data=body;action=path.rsplit('/',1)[1]
            if action=='heartbeat':result=self.server.store.heartbeat(token)
            elif action=='claim':result=self.server.store.claim(token,data.get('task_id'))
            elif action in ('ack','renew','result','block'):
                tid=data.get('task_id')
                if not isinstance(tid,str) or len(tid)!=32:raise Fault('任务ID必须是完整字符串')
                result=self.server.store.worker_action(token,tid,action,data)
            else:raise Fault('未知工作接口',404)
            return {'ok':True,'data':result}
        if not path.startswith('/api/'):raise Fault('未找到',404)
        self.admin();s=self.server.store
        if method=='GET' and path=='/api/state':
            s.expire();return {'ok':True,'data':s.snapshot(),'version':VERSION}
        if method!='POST':raise Fault('方法不允许',405)
        data=body
        for key in ('task_id','agent_id','action','owner'):
            if key in data and data[key] is not None and not isinstance(data[key],str):raise Fault(key+'必须为文字')
        if path=='/api/agents':result=s.add_agent(data)
        elif path=='/api/tasks':result=s.add_task(data)
        elif path=='/api/task-action':result=s.action(data.get('task_id',''),data.get('action',''),data)
        elif path=='/api/agent-token':result={'token':s.issue_token(data.get('agent_id',''),data.get('confirmed'))}
        elif path=='/api/agent-enabled':result=s.set_enabled(data.get('agent_id',''),data.get('enabled'))
        elif path=='/api/workspace':result=s.set_workspace(data)
        elif path=='/api/roster':result=s.add_roster()
        elif path=='/api/backup':result=s.backup()
        elif path=='/api/shutdown':
            if data.get('confirmed') is not True:raise Fault('需要确认退出工作台')
            # The store lock excludes competing requests until both steps finish.
            # On rollback leave the API available for inspection and a new attempt.
            try:
                held = s.recover_interrupted()
            except sqlite3.Error:
                raise Fault('退出未完成，服务仍在运行，任务可能继续执行。请检查数据库占用或磁盘空间后重试。', 503) from None
            self.server.closing.set()
            return {'ok':True,'data':{'held':held}}
        elif path=='/api/import-preview':result=s.import_opc(data)
        elif path=='/api/import':
            if data.get('confirmed') is not True:raise Fault('需要确认导入')
            result=s.import_opc(data,True)
        else:raise Fault('未知接口',404)
        return {'ok':True,'data':result}
    def run(self,method):
        try:self.respond(method)
        except (ConnectionError,socket.timeout):pass
    def respond(self,method):
        try:self.route(method)
        except Fault as e:
            self.json(e.status,{'ok':False,'error':str(e)})
            # Early rejections may have unread bytes. Finish the response first.
            if self.command=='POST' and self.close_connection:
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(.025)
                try:self.connection.recv(8192)
                except OSError:pass
        except (ConnectionError,socket.timeout):pass
        except Exception as e:
            # Never print user payloads, token values or tracebacks to clients.
            print('Internal request failure:',type(e).__name__,file=sys.stderr)
            self.json(500,{'ok':False,'error':'本地服务异常，请查看控制台'})
    def do_GET(self):self.run('GET')
    def do_POST(self):self.run('POST')

def client_command(url,profile):
    if sys.platform!='win32':return None
    bases=[os.environ.get('ProgramFiles(x86)',''),os.environ.get('ProgramFiles',''),os.environ.get('LOCALAPPDATA','')]
    for base in bases:
        if not base or not Path(base).is_absolute():continue
        for rel in ('Microsoft/Edge/Application/msedge.exe','Google/Chrome/Application/chrome.exe'):
            exe=Path(base)/rel
            if exe.is_file():
                # Isolated app-only profile: never change the user's main browser settings.
                return [str(exe),'--user-data-dir='+str(profile),'--disable-extensions','--disable-sync','--no-first-run','--no-default-browser-check','--no-proxy-server','--app='+url]
    return None
def open_client(url,profile):
    cmd=client_command(url,profile)
    if cmd:
        subprocess.Popen(cmd,shell=False)
        return True
    print('未发现受支持的 Windows Edge/Chrome 独立运行环境。请先安装官方浏览器，或使用开发测试模式。',file=sys.stderr)
    return False
def main():
    ap=argparse.ArgumentParser(description='AI Workbench local server')
    ap.add_argument('--data',type=Path,default=data_dir());ap.add_argument('--port',type=int,default=18777);ap.add_argument('--no-open',action='store_true')
    args=ap.parse_args()
    try:
        with WorkspaceLock(args.data):
            run_workspace(args)
    except WorkspaceBusy as e:raise SystemExit(str(e))

def run_workspace(args):
    s=Store(args.data/'workbench.sqlite3')
    try:server=Server(s,args.port)
    except OSError:
        s.close();raise SystemExit('端口已被占用。请关闭已有工作台或指定其他端口。')
    stop=threading.Event()
    th=None
    try:
        # Bind first so a failed launch cannot alter task states.
        s.recover_interrupted()
        url=server.origin+'/#'+server.admin
        if args.no_open:print('AI Workbench',VERSION,'\n仅本机访问；此地址包含临时管理员凭据，请勿分享：\n'+url,flush=True)
        else:print('AI Workbench',VERSION,'\n本地服务已启动，请使用独立应用窗口。',flush=True)
        def sweep():
            while not stop.wait(15):
                try:s.expire()
                except Exception as e:print('调度巡检异常',type(e).__name__,file=sys.stderr)
        th=threading.Thread(target=sweep,daemon=True);th.start()
        if not args.no_open and not open_client(url,args.data/'isolated-browser'):raise SystemExit('未能启动独立浏览器窗口，服务已停止。')
        server.serve_forever(poll_interval=.3)
    except KeyboardInterrupt:pass
    finally:
        stop.set()
        if th:th.join(timeout=2)
        server.server_close();s.close()
if __name__=='__main__':main()
