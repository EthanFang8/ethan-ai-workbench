"""Opt-in one-task adapter for text-only, OpenAI-compatible chat APIs.

No provider credentials are stored; the caller explicitly authorizes each task
transmission. It does not perform external actions or claim their completion.
"""
import argparse, json, os, sys, urllib.error, urllib.request
from urllib.parse import urlsplit
from worker import Worker,NoRedirect

class ChatAdapter:
    def __init__(self,endpoint,model,key):
        u=urlsplit(endpoint)
        if u.username or u.password or u.fragment or u.query or not u.hostname or (u.scheme!='https' and not (u.scheme=='http' and u.hostname=='127.0.0.1')):
            raise ValueError('Use an HTTPS chat-completions endpoint or local loopback HTTP; no URL secrets.')
        if not model or not key:raise ValueError('Set model and EAW_MODEL_API_KEY explicitly.')
        self.endpoint=endpoint;self.model=model;self.key=key
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    def complete(self,task):
        payload={'model':self.model,'messages':[{'role':'system','content':'Produce a text answer or plan. You cannot perform actions in the outside world. Do not claim to have done so. If requested to act, explain the limitation.'},{'role':'user','content':task['title']+'\n'+task['detail']}],'stream':False,'max_tokens':1800}
        request=urllib.request.Request(self.endpoint,json.dumps(payload).encode(),headers={'Authorization':'Bearer '+self.key,'Content-Type':'application/json'},method='POST')
        try:
            with self.opener.open(request,timeout=45) as response:
                raw=response.read(256*1024+1)
                if len(raw)>256*1024:raise ValueError('Provider response too large.')
                result=json.loads(raw)['choices'][0]['message']['content']
        except urllib.error.HTTPError as e:
            with e:pass
            raise RuntimeError('Provider HTTP error '+str(e.code)) from None
        if not isinstance(result,str) or not result.strip():raise ValueError('Provider returned no text.')
        evidence='模型文本输出（未执行外部操作，需人工验收）:\n'+result.strip()
        if len(evidence)>8000:raise ValueError('Provider output exceeds evidence limit.')
        return evidence
    def run_one(self,worker,task_id,authorize=False):
        if authorize is not True:raise ValueError('Explicit per-run approval required before sending task text to a provider.')
        if not isinstance(task_id,str) or len(task_id)!=32 or any(c not in '0123456789abcdef' for c in task_id):raise ValueError('Specify the exact authorized task ID from the workbench.')
        claimed=worker.call('claim',{'task_id':task_id})
        if claimed is None:return {'status':'no_task'}
        task=claimed['task'];payload={'task_id':task['id'],'lease':claimed['lease']}
        if task['risk']!='normal':
            worker.call('block',{**payload,'reason':'文本模型不能执行敏感外部动作；未向模型提交任务。'})
            return {'status':'blocked','task_id':task['id']}
        worker.call('ack',payload)
        try:evidence=self.complete(task)
        except (RuntimeError,ValueError,KeyError,IndexError,OSError,TypeError) as e:
            worker.call('block',{**payload,'reason':'模型请求失败；未自动重试。类型：'+type(e).__name__})
            return {'status':'blocked','task_id':task['id']}
        worker.call('result',{**payload,'evidence':evidence})
        return {'status':'review','task_id':task['id']}

def main():
    p=argparse.ArgumentParser(description='Explicit single-task text API adapter; provider is not built into Workbench.')
    p.add_argument('--endpoint',required=True);p.add_argument('--model',required=True);p.add_argument('--task-id',required=True);p.add_argument('--authorize-send-task-text',action='store_true')
    args=p.parse_args()
    try:
        a=ChatAdapter(args.endpoint,args.model,os.environ.get('EAW_MODEL_API_KEY',''))
        print(json.dumps(a.run_one(Worker(),args.task_id,args.authorize_send_task_text),ensure_ascii=False))
    except (ValueError,RuntimeError,OSError) as e:
        print(str(e),file=sys.stderr);raise SystemExit(1)
if __name__=='__main__':main()
