"""Minimal MCP stdio adapter for locally connected clients, protocol 2025-11-25.
No browser automation, vendor requests, command execution or secret output.
"""
import json, secrets, sys
from worker import Worker
RECEIPT = {
    'type': 'string',
    'description': '原样传回本次 claim_task 的 receipt_id。再次领取同一任务时必填。'
}
TASK_ARGS = {'task_id': {'type': 'string'}, 'receipt_id': RECEIPT}
SCHEMAS={
'heartbeat':('报告接单端仍连通；不能证明模型执行任务。',{},[]),
'claim_task':('仅领取属于本成员的下一任务；无任务返回 null。领取后保存 receipt_id，随本轮每次回执传回。领取不等于开始。',{},[]),
'ack_task':('真正收到并准备执行后确认。外部敏感动作仍应遵守确认规则。',TASK_ARGS,['task_id']),
'renew_task':('任务执行期间每60秒内续租，过期必须停止并报告。',TASK_ARGS,['task_id']),
'submit_result':('提交可核实成果或文件位置，工作台将等待人工验收。没有证据不得声称完成。',{**TASK_ARGS,'evidence':{'type':'string'}},['task_id','evidence']),
'report_blocker':('报告实际阻塞，不自动重复执行。',{**TASK_ARGS,'reason':{'type':'string'}},['task_id','reason'])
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
            if not c:
                return None
            task = c['task']
            # Never expose the HTTP lease. A delayed callback must not silently
            # borrow the next lease issued for the same task ID.
            receipt = secrets.token_hex(16)
            self.leases[task['id']] = (c['lease'], receipt, task['attempts'])
            return {**task, 'receipt_id': receipt}
        tid = args['task_id']
        current = self.leases.get(tid)
        if not current:
            raise RuntimeError('此进程没有该任务的租约；禁止猜测或重新领取')
        lease, receipt, attempts = current
        if attempts > 1 or 'receipt_id' in args:
            if args.get('receipt_id') != receipt:
                raise ValueError('回执不属于本轮领取。请使用本次 claim_task 返回的 receipt_id。')
        act={'ack_task':'ack','renew_task':'renew','submit_result':'result','report_blocker':'block'}[name]
        payload = {key: args[key] for key in required}
        r = self.worker.call(act, {**payload, 'lease': lease})
        if act in ('result', 'block') and self.leases.get(tid) == current:
            self.leases.pop(tid, None)
        return r
    def rpc(self,m):
        if not isinstance(m,dict) or m.get('jsonrpc')!='2.0':return {'jsonrpc':'2.0','id':None,'error':{'code':-32600,'message':'Invalid Request'}}
        method=m.get('method');ident=m.get('id')
        if 'id' not in m:return None
        if method=='initialize':result={'protocolVersion':'2025-11-25','capabilities':{'tools':{'listChanged':False}},'serverInfo':{'name':'ai-workbench-local','version':'0.23-beta12'}}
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
