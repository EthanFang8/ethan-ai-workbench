"""Minimal MCP stdio adapter for locally connected clients, protocol 2025-11-25.
No browser automation, vendor requests, command execution or secret output.
"""
import json,sys
from worker import Worker
SCHEMAS={
'heartbeat':('报告接单端仍连通；不能证明模型执行任务。',{},[]),
'claim_task':('仅领取属于本成员的下一任务；无任务返回 null。领取不等于开始。',{},[]),
'ack_task':('真正收到并准备执行后确认。外部敏感动作仍应遵守确认规则。',{'task_id':{'type':'string'}},['task_id']),
'renew_task':('任务执行期间每60秒内续租，过期必须停止并报告。',{'task_id':{'type':'string'}},['task_id']),
'submit_result':('提交可核实成果或文件位置，工作台将等待人工验收。没有证据不得声称完成。',{'task_id':{'type':'string'},'evidence':{'type':'string'}},['task_id','evidence']),
'report_blocker':('报告实际阻塞，不自动重复执行。',{'task_id':{'type':'string'},'reason':{'type':'string'}},['task_id','reason'])
}
class Bridge:
    def __init__(self,worker):self.worker=worker;self.leases={}
    def tool(self,name,args):
        if not isinstance(name,str) or name not in SCHEMAS:raise ValueError('未知工具')
        if not isinstance(args,dict):raise ValueError('参数必须是对象')
        _,props,required=SCHEMAS[name]
        if any(k not in props for k in args) or any(not isinstance(args.get(k),str) or not args[k].strip() for k in required):raise ValueError('缺少有效参数')
        if name=='heartbeat':return self.worker.call('heartbeat')
        if name=='claim_task':
            c=self.worker.call('claim')
            if c:self.leases[c['task']['id']]=c['lease'];return c['task']
            return None
        tid=args['task_id'];lease=self.leases.get(tid)
        if not lease:raise RuntimeError('此进程没有该任务的租约；禁止猜测或重新领取')
        act={'ack_task':'ack','renew_task':'renew','submit_result':'result','report_blocker':'block'}[name]
        r=self.worker.call(act,{**args,'lease':lease})
        if act in ('result','block'):self.leases.pop(tid,None)
        return r
    def rpc(self,m):
        if not isinstance(m,dict) or m.get('jsonrpc')!='2.0':return {'jsonrpc':'2.0','id':None,'error':{'code':-32600,'message':'Invalid Request'}}
        method=m.get('method');ident=m.get('id')
        if 'id' not in m:return None
        if method=='initialize':result={'protocolVersion':'2025-11-25','capabilities':{'tools':{'listChanged':False}},'serverInfo':{'name':'ai-workbench-local','version':'0.23-beta11'}}
        elif method=='ping':result={}
        elif method=='tools/list':result={'tools':[{'name':n,'description':d,'inputSchema':{'type':'object','properties':p,'required':r,'additionalProperties':False}} for n,(d,p,r) in SCHEMAS.items()]}
        elif method=='tools/call':
            try:
                p=m.get('params',{});data=self.tool(p.get('name'),p.get('arguments',{}));result={'content':[{'type':'text','text':json.dumps(data,ensure_ascii=False)}],'isError':False}
            except (ValueError,RuntimeError,OSError,AttributeError) as e:result={'content':[{'type':'text','text':str(e)}],'isError':True}
        else:return {'jsonrpc':'2.0','id':ident,'error':{'code':-32601,'message':'Method not found'}}
        return {'jsonrpc':'2.0','id':ident,'result':result}
def main():
    try:bridge=Bridge(Worker())
    except ValueError as e:print(str(e),file=sys.stderr);return 1
    sys.stdin.reconfigure(encoding='utf-8',errors='surrogateescape')
    sys.stdout.reconfigure(encoding='utf-8')
    for line in sys.stdin:
        try:
            line.encode('utf-8')
            response=bridge.rpc(json.loads(line))
        except (ValueError,UnicodeError,RecursionError):response={'jsonrpc':'2.0','id':None,'error':{'code':-32700,'message':'Parse error'}}
        if response is not None:print(json.dumps(response,ensure_ascii=True),flush=True)
    return 0
if __name__=='__main__':raise SystemExit(main())
