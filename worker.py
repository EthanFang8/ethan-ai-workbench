"""A scoped worker client; does not run tasks or transmit data to AI vendors."""
import os,json,urllib.request,urllib.error,sys,argparse
from urllib.parse import urlsplit

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):return None
class Worker:
    def __init__(self, token=None, origin=None):
        self.origin=origin or os.environ.get('EAW_ORIGIN','http://127.0.0.1:18777')
        u=urlsplit(self.origin)
        if u.scheme!='http' or u.hostname!='127.0.0.1' or not u.port or u.path not in ('','/') or u.username or u.password or u.query or u.fragment:
            raise ValueError('工作台仅允许本机 127.0.0.1 地址')
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect());self.origin=f'http://127.0.0.1:{u.port}';self.token=token or os.environ.get('EAW_AGENT_TOKEN','')
        if not self.token.startswith('eaw_'):raise ValueError('请通过安全环境变量提供自己的成员令牌')
    def call(self,action,data=None):
        req=urllib.request.Request(self.origin+'/api/worker/'+action,
            data=json.dumps(data or {}).encode(),headers={'Authorization':'Bearer '+self.token,'Content-Type':'application/json'},method='POST')
        try:
            with self.opener.open(req,timeout=10) as r:x=json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                try:message=json.loads(e.read()).get('error','请求失败')
                except (ValueError,UnicodeError):message='请求失败'
            raise RuntimeError(message) from None
        if not x['ok']:raise RuntimeError(x['error'])
        return x['data']

def main():
    p=argparse.ArgumentParser(description='工作台成员接单 CLI')
    p.add_argument('action',choices=['heartbeat','claim','ack','renew','result','block']);p.add_argument('--task-id');p.add_argument('--lease');p.add_argument('--evidence');p.add_argument('--reason')
    a=p.parse_args();d={k:v for k,v in vars(a).items() if k!='action' and v is not None}
    try:print(json.dumps(Worker().call(a.action,d),ensure_ascii=False,indent=2))
    except (ValueError,RuntimeError,OSError) as e:print(str(e),file=sys.stderr);raise SystemExit(1)
if __name__=='__main__':main()
