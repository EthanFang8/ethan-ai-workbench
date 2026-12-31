"""Local, persistent state. Every write is serialized in a SQLite transaction."""
import os, tempfile
import contextlib, sqlite3, threading, time, uuid, hashlib, secrets, json
from pathlib import Path

class Fault(Exception):
    def __init__(self, message, status=400):
        super().__init__(message); self.status=status

STATES=('draft','approval','queued','claimed','working','review','blocked','done','cancelled')
RISK=('normal','publish','payment','delete','account','other_sensitive')
PRIORITY=('high','normal','low')
MAX_TITLE=120

def now(): return int(time.time())
def digest(token): return hashlib.sha256(token.encode()).hexdigest()
def clean(v, key, cap, required=False):
    if not isinstance(v,str): raise Fault(f'{key}必须是文字')
    try:v.encode('utf-8')
    except UnicodeEncodeError:raise Fault(f'{key}包含无效字符') from None
    v=v.strip()
    if required and not v: raise Fault(f'{key}不能为空')
    if len(v)>cap: raise Fault(f'{key}超出{cap}字符')
    return v

def write_checked_copy(source, pending):
    """Write only to private staging space, never to the published filename."""
    with contextlib.closing(sqlite3.connect(pending)) as copy:
        source.backup(copy)
        # Make the published file self-contained even when the source uses WAL.
        if copy.execute('PRAGMA journal_mode=DELETE').fetchone()[0] != 'delete':
            raise Fault('无法完成独立数据库快照', 500)
        if copy.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise Fault('备份完整性检查失败', 500)

def publish_file(pending, target):
    """Same-volume, atomic creation without replacing an existing file."""
    if os.name == 'nt':
        os.rename(pending, target)
    else:
        os.link(pending, target)

class Store:
    def __init__(self,path):
        self.path=Path(path); self.path.parent.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock()
        self.db=sqlite3.connect(self.path,check_same_thread=False,isolation_level=None)
        self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA busy_timeout=5000')
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS agents(id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, role TEXT NOT NULL, capacity INTEGER NOT NULL CHECK(capacity BETWEEN 1 AND 5), enabled INTEGER NOT NULL DEFAULT 1, token_hash TEXT UNIQUE, last_seen INTEGER, created INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, title TEXT NOT NULL, detail TEXT NOT NULL, owner TEXT REFERENCES agents(id), state TEXT NOT NULL, priority TEXT NOT NULL, risk TEXT NOT NULL, approval_required INTEGER NOT NULL, approved INTEGER NOT NULL DEFAULT 0, due INTEGER, created INTEGER NOT NULL, updated INTEGER NOT NULL, version INTEGER NOT NULL DEFAULT 1, external_ref TEXT UNIQUE, source_state TEXT, evidence TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '', lease_hash TEXT, lease_until INTEGER, attempts INTEGER NOT NULL DEFAULT 0, mode TEXT NOT NULL DEFAULT 'agent');
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, task TEXT, detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS workspace_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS by_queue ON tasks(state,owner,priority,created);
        CREATE INDEX IF NOT EXISTS by_event_task ON events(task,id);
        """)
        if 'run_after' not in {r['name'] for r in self.db.execute('PRAGMA table_info(tasks)')}:
            self.db.execute('ALTER TABLE tasks ADD COLUMN run_after INTEGER')
    @contextlib.contextmanager
    def tx(self):
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                yield self.db
                # A failed COMMIT can leave a transaction open on this shared connection.
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise
    def close(self):
        with self.lock:self.db.close()
    @staticmethod
    def event(db,action,task=None,actor='owner',detail=''):
        db.execute('INSERT INTO events(at,actor,action,task,detail) VALUES(?,?,?,?,?)',(now(),actor,action,task,detail))
    @staticmethod
    def get(db,id):
        t=db.execute('SELECT * FROM tasks WHERE id=?',(id,)).fetchone()
        if not t: raise Fault('任务不存在',404)
        return t
    @staticmethod
    def agent(db,id):
        a=db.execute('SELECT * FROM agents WHERE id=?',(id,)).fetchone()
        if not a: raise Fault('成员不存在',404)
        return a
    @staticmethod
    def public_task(t):
        return {k:t[k] for k in t.keys() if k!='lease_hash'}
    @staticmethod
    def public_agent(a):
        z={k:a[k] for k in a.keys() if k!='token_hash'}
        z['connected']=bool(a['token_hash']);z['online']=bool(a['enabled'] and a['last_seen'] is not None and 0<=now()-a['last_seen']<=90)
        return z
    def add_agent(self,data):
        name=clean(data.get('name',''),'成员名',40,True)
        role=clean(data.get('role',''),'角色',250)
        cap=data.get('capacity',1)
        if type(cap) is not int or not 1<=cap<=5:raise Fault('并发数须为1–5的整数')
        aid=uuid.uuid4().hex
        with self.tx() as db:
            try:db.execute('INSERT INTO agents(id,name,role,capacity,created) VALUES(?,?,?,?,?)',(aid,name,role,cap,now()))
            except sqlite3.IntegrityError:raise Fault('成员名已存在',409)
            self.event(db,'agent_added',detail=name)
            return self.public_agent(self.agent(db,aid))
    def add_task(self,data):
        title=clean(data.get('title',''),'任务名',MAX_TITLE,True)
        detail=clean(data.get('detail',''),'说明',4000)
        owner=data.get('owner') or None
        priority=data.get('priority','normal');risk=data.get('risk','normal')
        if priority not in PRIORITY or risk not in RISK:raise Fault('优先级或风险类型无效')
        due=data.get('due')
        if due is not None and (type(due) is not int or not 0<=due<=4102444800):raise Fault('截止时间无效')
        run_after=data.get('run_after')
        if run_after is not None and (type(run_after) is not int or not 0<=run_after<=4102444800):raise Fault('开始时间无效')
        if due is not None and run_after is not None and run_after>due:raise Fault('开始时间不能晚于截止时间')
        mode=data.get('mode','agent')
        if mode not in ('agent','manual'):raise Fault('执行方式无效')
        if type(data.get('approval_required',False)) is not bool:raise Fault('审批标记必须为布尔值')
        req=int(risk!='normal' or data.get('approval_required') is True)
        ext=data.get('external_ref'); source=data.get('source_state')
        if ext is not None:ext=clean(ext,'外部编号',150,True)
        if source is not None:source=clean(source,'源状态',100)
        tid=uuid.uuid4().hex;ts=now()
        with self.tx() as db:
            if owner:self.agent(db,owner)
            try:db.execute('INSERT INTO tasks(id,title,detail,owner,state,priority,risk,approval_required,due,created,updated,external_ref,source_state,mode,run_after) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(tid,title,detail,owner,'draft',priority,risk,req,due,ts,ts,ext,source,mode,run_after))
            except sqlite3.IntegrityError:raise Fault('外部任务编号已存在',409)
            self.event(db,'task_created',tid,detail=title)
            return self.public_task(self.get(db,tid))
    def snapshot(self):
        with self.lock:
            tasks=[self.public_task(t) for t in self.db.execute('SELECT * FROM tasks ORDER BY created DESC,rowid DESC')]
            agents=[self.public_agent(a) for a in self.db.execute('SELECT * FROM agents ORDER BY created,rowid')]
            events=[dict(e) for e in self.db.execute('SELECT * FROM events ORDER BY id DESC LIMIT 500')]
        return {'tasks':tasks,'agents':agents,'events':events,'time':now(),'workspace':self.workspace()}
    @staticmethod
    def update(db,t,fields):
        # Keep column names fixed even if a future transition accepts new inputs.
        keys=('owner','state','approved','reason','evidence','lease_hash','lease_until','attempts')
        if fields.keys()-set(keys):raise ValueError('Internal task transition field not supported')
        db.execute('UPDATE tasks SET owner=?,state=?,approved=?,reason=?,evidence=?,lease_hash=?,lease_until=?,attempts=?,updated=?,version=? WHERE id=?',
                   (*(fields.get(k,t[k]) for k in keys),now(),t['version']+1,t['id']))
    def action(self,tid,action,data):
        with self.tx() as db:
            t=self.get(db,tid)
            if type(data.get('version')) is not int or data.get('version')!=t['version']:raise Fault('任务已变化，请刷新后重试',409)
            st=t['state']; f={}
            if action=='dispatch' and st=='draft':
                if t['mode']=='agent':
                    if not t['owner']:raise Fault('先分配任务负责人')
                    if not self.agent(db,t['owner'])['enabled']:raise Fault('成员已停用')
                f={'state':'approval' if t['approval_required'] and not t['approved'] else 'queued'}
            elif action=='approve' and st=='approval':
                f={'state':'queued','approved':1}
            elif action=='reject' and st=='approval':
                f={'state':'draft','approved':0,'reason':clean(data.get('reason',''),'原因',2000,True)}
            elif action=='manual_start' and st=='queued' and t['mode']=='manual':
                if t['run_after'] is not None and t['run_after']>now():raise Fault('尚未达到计划开始时间')
                f={'state':'working','attempts':t['attempts']+1}
            elif action=='manual_result' and st=='working' and t['mode']=='manual':
                f={'state':'review','evidence':clean(data.get('evidence',''),'交付证据',8000,True)}
            elif action=='accept' and st=='review':
                if not t['evidence']:raise Fault('没有验收证据，不可结案')
                f={'state':'done'}
            elif action=='return' and st=='review':
                f={'state':'draft','evidence':'','reason':clean(data.get('reason',''),'退回原因',2000,True),'approved':0}
            elif action=='cancel' and st in ('draft','queued','approval','blocked','review'):
                f={'state':'cancelled','reason':clean(data.get('reason',''),'取消原因',2000,True)}
            elif action=='stop' and st in ('claimed','working'):
                if data.get('confirmed_unknown_effect') is not True:raise Fault('需要确认：撤销租约不会停止外部已经运行的进程')
                f={'state':'blocked','approved':0,'lease_hash':None,'lease_until':None,'reason':'已撤销本地租约；外部进程是否停止尚未核实'}
            elif action=='resume' and st=='blocked':
                # Unknown prior execution cannot be automatically retried.
                if data.get('confirmed_no_external_effect') is not True:raise Fault('需核实上次执行未留下外部副作用')
                f={'state':'draft','approved':0,'lease_hash':None,'lease_until':None}
            elif action=='reassign' and st=='draft':
                aid=data.get('owner') or None
                if aid:self.agent(db,aid)
                f={'owner':aid,'approved':0}
            else:raise Fault('当前状态不允许此操作',409)
            self.update(db,t,f);self.event(db,action,tid,detail=f.get('state',st))
            return self.public_task(self.get(db,tid))
    def issue_token(self,aid,confirmed):
        if confirmed is not True:raise Fault('需要明确确认签发/轮换成员访问权限',403)
        token='eaw_'+secrets.token_urlsafe(32)
        with self.tx() as db:
            a=self.agent(db,aid)
            if not a['enabled']:raise Fault('成员已停用')
            if db.execute("SELECT 1 FROM tasks WHERE owner=? AND state IN ('claimed','working') AND mode='agent'",(aid,)).fetchone():raise Fault('成员存在进行中任务，暂不能轮换',409)
            db.execute('UPDATE agents SET token_hash=?,last_seen=NULL WHERE id=?',(digest(token),aid))
            self.event(db,'token_issued',actor='owner',detail=a['name'])
        return token
    def set_enabled(self,aid,enabled):
        if type(enabled) is not bool:raise Fault('状态无效')
        with self.tx() as db:
            a=self.agent(db,aid)
            if not enabled and db.execute("SELECT 1 FROM tasks WHERE owner=? AND state IN ('claimed','working') AND mode='agent'",(aid,)).fetchone():raise Fault('存在进行中任务，先处理任务',409)
            # Also protect upgrades from older workspaces with disabled members.
            if not enabled or not a['enabled']:
                pending=db.execute("""SELECT * FROM tasks WHERE owner=? AND mode='agent'
                    AND state IN ('queued','approval')""",(aid,)).fetchall()
                for t in pending:
                    self.update(db,t,{'state':'draft','approved':0,'reason':'成员停用，需重新派单'})
                    self.event(db,'agent_hold',t['id'],detail=a['name'])
            db.execute('UPDATE agents SET enabled=?,last_seen=NULL,token_hash=CASE WHEN ?=0 THEN NULL ELSE token_hash END WHERE id=?',(int(enabled),int(enabled),aid))
            self.event(db,'agent_enabled' if enabled else 'agent_disabled',detail=a['name'])
            return self.public_agent(self.agent(db,aid))
    @staticmethod
    def worker(db,token):
        a=db.execute('SELECT * FROM agents WHERE token_hash=? AND enabled=1',(digest(token),)).fetchone()
        if not a:raise Fault('成员认证失败',401)
        return a
    def recover_interrupted(self):
        """A restarted process cannot know whether an external worker finished."""
        with self.tx() as db:
            active=db.execute("SELECT * FROM tasks WHERE state IN ('claimed','working')").fetchall()
            for t in active:
                self.update(db,t,{'state':'blocked','reason':'工作台重启，原执行结果未知；核实后才可重新调度','lease_hash':None,'lease_until':None,'approved':0})
                self.event(db,'restart_hold',t['id'],actor='recovery',detail='未自动重试')
            db.execute('UPDATE agents SET last_seen=NULL')
            return len(active)
    def expire(self):
        with self.tx() as db:
            expired=db.execute("SELECT * FROM tasks WHERE state IN ('claimed','working') AND mode='agent' AND lease_until<=?",(now(),)).fetchall()
            for t in expired:
                self.update(db,t,{'state':'blocked','reason':'租约过期，执行结果未知；需人工核实后再调度','lease_hash':None,'lease_until':None,'approved':0})
                self.event(db,'lease_expired',t['id'],actor='scheduler',detail='不自动重试')
            return len(expired)
    def heartbeat(self,token):
        with self.tx() as db:
            a=self.worker(db,token);db.execute('UPDATE agents SET last_seen=? WHERE id=?',(now(),a['id']))
            return {'agent':a['name'],'online':True}
    def claim(self,token,task_id=None):
        if task_id is not None:task_id=clean(task_id,'任务ID',32,True)
        self.expire()
        with self.tx() as db:
            a=self.worker(db,token)
            db.execute('UPDATE agents SET last_seen=? WHERE id=?',(now(),a['id']))
            active=db.execute("SELECT COUNT(*) FROM tasks WHERE owner=? AND mode='agent' AND state IN ('claimed','working')",(a['id'],)).fetchone()[0]
            if active>=a['capacity']:return None
            t=db.execute("""SELECT * FROM tasks WHERE owner=? AND mode='agent' AND state='queued' AND (approval_required=0 OR approved=1) AND (run_after IS NULL OR run_after<=?) AND (? IS NULL OR id=?)
                ORDER BY CASE priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END, due IS NULL,due,created,rowid LIMIT 1""",(a['id'],now(),task_id,task_id)).fetchone()
            if not t:return None
            lease=secrets.token_urlsafe(32)
            self.update(db,t,{'state':'claimed','lease_hash':digest(lease),'lease_until':now()+120,'attempts':t['attempts']+1})
            self.event(db,'claimed',t['id'],a['name'],'独占租约已发，尚未收到执行确认')
            return {'task':self.public_task(self.get(db,t['id'])),'lease':lease}
    def worker_action(self,token,tid,action,data):
        with self.tx() as db:
            a=self.worker(db,token);t=db.execute('SELECT * FROM tasks WHERE id=? AND owner=?',(tid,a['id'])).fetchone()
            if not t:raise Fault('任务或租约不匹配',403)
            lease=data.get('lease','')
            if not isinstance(lease,str) or t['owner']!=a['id'] or not t['lease_hash'] or not secrets.compare_digest(t['lease_hash'],digest(lease)):raise Fault('租约或成员不匹配',403)
            if t['lease_until']<=now():raise Fault('租约已过期，禁止继续写入',409)
            st=t['state']
            if action=='ack' and st=='claimed':f={'state':'working','lease_until':now()+120}
            elif action=='renew' and st=='working':f={'lease_until':now()+120}
            elif action=='result' and st=='working':f={'state':'review','evidence':clean(data.get('evidence',''),'证据',8000,True),'lease_hash':None,'lease_until':None}
            elif action=='block' and st in ('claimed','working'):f={'state':'blocked','reason':clean(data.get('reason',''),'卡点',2000,True),'lease_hash':None,'lease_until':None,'approved':0}
            else:raise Fault('此状态不允许该回执',409)
            if action == 'renew':
                # A heartbeat changes the deadline, not the attempt the owner saw.
                # Keep the state version stable for a pending stop confirmation.
                db.execute('UPDATE tasks SET lease_until=? WHERE id=?', (f['lease_until'], tid))
            else:
                self.update(db, t, f)
                self.event(db, action, tid, a['name'], f.get('state', st))
            db.execute('UPDATE agents SET last_seen=? WHERE id=?', (now(), a['id']))
            return self.public_task(self.get(db,tid))
    def import_opc(self,data,commit=False):
        import csv,io
        text=clean(data.get('csv',''),'CSV',500000,True)
        try:
            rows=csv.DictReader(io.StringIO(text.lstrip('\ufeff')),strict=True)
            aliases={'id':('任務編號','任务编号','id'),'title':('任務內容','任务内容','title'),'owner':('指派給','指派给','owner'),'state':('狀態','状态','state'),'result':('結果','结果','result')}
            fields={k:next((a for a in als if a in (rows.fieldnames or [])),None) for k,als in aliases.items()}
            if not fields['id'] or not fields['title']:raise Fault('CSV必须含任务编号和任务内容列')
            parsed=[];seen=set();duplicates=0
            for n,row in enumerate(rows,2):
                if n>1001:raise Fault('每批最多1000行')
                read=lambda k:(row.get(fields[k]) or '').strip() if fields[k] else ''
                ext,title=read('id'),read('title')
                if not ext and not title:continue
                if not ext or not title:raise Fault(f'第{n}行缺编号或内容')
                ext='opc:'+clean(ext,'原编号',100,True)
                if ext in seen:duplicates+=1;continue
                seen.add(ext);raw_title=clean(title,'任务内容',4000,True)
                parsed.append((ext,raw_title,clean(read('owner'),'成员',40),clean(read('state'),'源状态',100),clean(read('result'),'源结果',4000)))
        except csv.Error:raise Fault('CSV格式无效或字段过大')
        with self.tx() as db:
            incoming=[];skipped=duplicates;unassigned=0
            for ext,title,name,source,result in parsed:
                if db.execute('SELECT 1 FROM tasks WHERE external_ref=?',(ext,)).fetchone():skipped+=1;continue
                a=db.execute('SELECT id FROM agents WHERE name=? AND enabled=1',(name,)).fetchone();aid=a['id'] if a else None
                if not aid:unassigned+=1
                incoming.append((ext,title,name,source,result,aid))
            if commit:
                ts=now()
                for ext,title,name,source,result,aid in incoming:
                    tid=uuid.uuid4().hex
                    notes=title+'\n原负责人：'+(name or '未填')+'\n原状态：'+(source or '未填')+'\n源结果（未复核）：'+result
                    db.execute("INSERT INTO tasks(id,title,detail,owner,state,priority,risk,approval_required,due,created,updated,external_ref,source_state,mode) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(tid,title[:MAX_TITLE],notes[:8000],aid,'draft','normal','other_sensitive',1,None,ts,ts,ext,source,'agent'))
                    self.event(db,'import',tid,detail=ext)
            return {'incoming':len(incoming),'duplicates':skipped,'unassigned':unassigned,'committed':bool(commit),'preview':[{'external_ref':x[0],'title':x[1][:MAX_TITLE],'owner':x[2],'source_state':x[3]} for x in incoming[:20]]}

    def add_roster(self):
        roster=[('研究助手','查找来源、研究与汇报'),('内容助手','内容策划、素材整理'),('开发助手','开发与测试'),('审核助手','独立核验与质量审查'),('运营助手','运营任务与数据核对'),('协调助手','任务整理和调度')]
        with self.tx() as db:
            added=0
            for name,role in roster:
                if db.execute('SELECT 1 FROM agents WHERE name=?',(name,)).fetchone():continue
                db.execute('INSERT INTO agents(id,name,role,capacity,created) VALUES(?,?,?,?,?)',(uuid.uuid4().hex,name,role,1,now()))
                self.event(db,'agent_added',detail=name);added+=1
            return {'added':added}
    def backup(self):
        folder=self.path.parent/'backups';folder.mkdir(exist_ok=True)
        target=folder/(time.strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:8]+'.sqlite3')
        with self.lock, tempfile.TemporaryDirectory(dir=folder, prefix='.backup-') as stage:
            pending = Path(stage) / 'pending.tmp'
            write_checked_copy(self.db, pending)
            publish_file(pending, target)
        return {'path':str(target)}

    def workspace(self):
        with self.lock:
            data={r['key']:r['value'] for r in self.db.execute('SELECT * FROM workspace_meta')}
        return {'name':data.get('name','我的 AI 工作台'),'owner':data.get('owner','管理员')}
    def set_workspace(self,data):
        name=clean(data.get('name',''),'工作空间名称',60,True)
        owner=clean(data.get('owner',''),'显示称呼',30,True)
        with self.tx() as db:
            db.executemany('INSERT INTO workspace_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',[('name',name),('owner',owner)])
            self.event(db,'workspace_updated',detail='工作空间名称与称呼更新')
        return self.workspace()
