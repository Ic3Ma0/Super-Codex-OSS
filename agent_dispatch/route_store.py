"""A reservation is not a delivery. Keep route state and its projection atomic."""
from contextlib import contextmanager,closing
from pathlib import Path
from unicodedata import normalize
import json, os, hashlib, sqlite3, time, uuid

from .route_policy import decide
from . import requests


def check(ok, message):
    if not ok:
        raise ValueError(message)


def dump(v):
    return json.dumps(v,ensure_ascii=False,separators=(',',':'),sort_keys=True)


def digest(v):
    return hashlib.sha256(dump(v).encode()).hexdigest()


def identity(p):
    check(p.resolve(strict=True)==p,'路径身份变化')
    info=p.stat()
    return digest([str(p),info.st_dev,info.st_ino])


def actor():
    return os.getenv('CODEX_THREAD_ID','')


def authorized(db):
    r=db.execute('SELECT data FROM coordinator WHERE id=1').fetchone()
    check(r and actor(),'当前项目没有已核实的负责人')
    role=json.loads(r[0])
    check(role['current']==actor() and not role.get('pending') and actor() not in role.get('retired',[]),
          '未获当前负责人授权或正在换班')
    return digest(role)


def latest(db,key):
    row=db.execute('SELECT data FROM events WHERE id=? ORDER BY rowid DESC LIMIT 1',(key,)).fetchone()
    if row:
        v=json.loads(row[0])
        check(v['id']==key,'任务身份不符')
        return v


def current(db):
    return [json.loads(row[0]) for row in db.execute(
        'SELECT data FROM events WHERE rowid IN (SELECT max(rowid) FROM events GROUP BY id)')]


def exists(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='smart_routes'").fetchone())


def record(db,key):
    row=exists(db) and db.execute('SELECT data FROM smart_routes WHERE id=?',(key,)).fetchone()
    return json.loads(row[0]) if row else None


def repair_allowed(item):
    check(item and item['state']=='blocked' and not item.get('needs_user')
          and decide(item)['next'] not in ('decision','investigate')
          and not item.get('smart_id') and not item.get('rescue'),
          '修复来源待决策、缺少授权或必须单独核实')


def create_tables(db):
    db.execute('''CREATE TABLE IF NOT EXISTS smart_routes(
        id TEXT PRIMARY KEY, request TEXT UNIQUE, data TEXT NOT NULL, editing INTEGER NOT NULL DEFAULT 0)''')
    db.execute('''CREATE TABLE IF NOT EXISTS smart_plans(
        id TEXT PRIMARY KEY, data TEXT NOT NULL, editing INTEGER NOT NULL DEFAULT 0)''')
    db.execute('''CREATE TRIGGER IF NOT EXISTS smart_plan_guard BEFORE INSERT ON events
        WHEN EXISTS(SELECT 1 FROM smart_plans WHERE id=NEW.id AND editing=0)
          AND NOT EXISTS(SELECT 1 FROM smart_routes WHERE id=NEW.id)
        BEGIN SELECT RAISE(ABORT,'智能计划须显式发送或撤销'); END''')
    db.execute('''CREATE TABLE IF NOT EXISTS smart_history(
        id TEXT, sequence INTEGER, at INTEGER, phase TEXT, binding TEXT, PRIMARY KEY(id,sequence))''')
    # A legacy launcher must not manufacture a review, a new owner or a second
    # delivery. Only the existing project acceptance path gets the verified task.
    db.execute("""CREATE TRIGGER IF NOT EXISTS smart_guard BEFORE INSERT ON events
        WHEN EXISTS(SELECT 1 FROM smart_routes WHERE id=NEW.id AND editing=0)
        BEGIN SELECT RAISE(ABORT,'智能任务须经已核验的项目验收入口'); END""")
    db.execute("CREATE TABLE IF NOT EXISTS integration_plans(id TEXT PRIMARY KEY,data TEXT NOT NULL)")
    db.execute("""CREATE TRIGGER IF NOT EXISTS smart_integration BEFORE INSERT ON integration_plans
        WHEN EXISTS(SELECT 1 FROM smart_routes WHERE id=NEW.id)
        BEGIN SELECT RAISE(ABORT,'智能任务须在验收锁内 deliver'); END""")
    db.execute("CREATE TABLE IF NOT EXISTS request_receipts(request_id TEXT PRIMARY KEY,result TEXT NOT NULL)")
    db.execute("""CREATE TRIGGER IF NOT EXISTS smart_request BEFORE INSERT ON request_receipts
        WHEN EXISTS(SELECT 1 FROM smart_routes WHERE request=NEW.request_id)
        BEGIN SELECT RAISE(ABORT,'重复请求编号'); END""")


class Store:
    def __init__(self,common,prefix,policy):
        self.common=common
        self.root=common.parent
        self.prefix=prefix
        self.ledger=common/(prefix+'-dispatch.sqlite3')
        self.generation=identity(self.ledger)
        self.policy=policy
        self.write_guard=None

    @contextmanager
    def connect(self,write=False):
        check(identity(self.ledger)==self.generation,'台账已更换')
        mode='rw' if write else 'ro'
        with closing(sqlite3.connect(self.ledger.as_uri()+'?mode='+mode,uri=True,timeout=1)) as db,db:
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            check(identity(self.ledger)==self.generation,'台账代际变化')
            if write and self.write_guard:
                self.write_guard()
            yield db
            if write and self.write_guard:
                self.write_guard()
            check(identity(self.ledger)==self.generation,'台账代际变化')

    def dependencies(self,db,t):
        keys=set(t.get('after',[])+t.get('behind',[]))
        for edge in t.get('dependencies',[]):
            check(edge.get('kind')!='external','外部依赖待核')
            keys.add(edge['id'])
        result={}
        for key,pin in t.get('repair',{}).get('targets',{}).items():
            from .coordination import block_pin
            item=latest(db,key)
            repair_allowed(item)
            check(block_pin(item)==pin, '原始修复目标已变化')
        for key in keys:
            item=latest(db,key)
            check(item and item['state']=='done','依赖未完成')
            if item.get('scope'):
                from .route_tree import integrated
                integrated(self,item)
            result[key]=digest(item)
        return result

    @staticmethod
    def check_scope(task,tasks):
        # Compare aliases as the same write surface, without changing the
        # case-sensitive Git paths bound to this task or its review.
        def canonical(name):
            return Path(normalize('NFC', name.casefold()))

        requested={canonical(name) for name in task['scope']}
        if not requested:
            return
        parents={parent for path in requested for parent in path.parents}
        for other in tasks:
            if other['id']==task['id'] or other['state'] in ('done','cancel','waiting'):
                continue
            for name in other.get('scope') or []:
                path=canonical(name)
                check(path not in requested and path not in parents and requested.isdisjoint(path.parents),
                      '写入范围正在使用')

    def validate(self,db,r):
        check(r['generation']==self.generation and r['policy']==self.policy() and r['owner']==actor()
              and r['authority']==authorized(db),'版本、授权或台账已变化')
        now=int(time.time())
        check(r['last']<=now<r['expires'],'授权已过期或系统时间回退')
        check(self.dependencies(db,r['task'])==r['dependencies'],'依赖变化')
        tasks=current(db)
        self.check_scope(r['task'],tasks)
        if r.get('worker'):
            role=json.loads(db.execute('SELECT data FROM coordinator WHERE id=1').fetchone()[0])
            check(r['worker'] not in [actor(),*role.get('retired',[])], '执行者不能是指挥')
            for t in tasks:
                if t['id']!=r['id'] and t['state'] not in ('done','cancel'):
                    if t.get('reuse') and t.get('standby'):
                        other=latest(db,t['reuse'])
                        check(other and other.get('thread')!=r['worker'],'原会话有预留')
                    check(t.get('thread')!=r['worker'] and t.get('directory')!=r['directory'],'执行者已占用')
        check(record(db,r['id'])==r,'状态已变，请重新核实')

    def fence(self,r):
        with self.connect() as db:
            self.validate(db,r)

    def save(self,db,r,phase,project=None,**data):
        value=dict(r,**data)
        value.update(phase=phase,last=int(time.time()),seq=r['seq']+1)
        stamp={k:value.get(k) for k in ('dispatch_id','step','nonce','target','turn','head','proof','reason','round')}
        db.execute('INSERT INTO smart_history VALUES(?,?,?,?,?)',(value['id'],value['seq'],value['last'],phase,dump(stamp)))
        db.execute('UPDATE smart_routes SET data=?, editing=? WHERE id=?',(dump(value),int(project is not None),value['id']))
        if project is not None:
            if phase=='accepted':
                project['review_revision']=db.execute('SELECT coalesce(max(rowid),0)+1 FROM events').fetchone()[0]
            db.execute('INSERT INTO events(id,data) VALUES(?,?)',(value['id'],dump(project)))
            db.execute('UPDATE smart_routes SET editing=0 WHERE id=?',(value['id'],))
        return value

    def advance(self,r,phase,project=None,**data):
        with self.connect(True) as db:
            self.validate(db,r)
            return self.save(db,r,phase,project,**data)

    def queue_request(self, db, args, prior, *, lookup=False):
        # The numbered plan and the eventual send are distinct operations.
        if lookup and (not args.request_id or not db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='request_receipts' AND type='table'").fetchone()
                or not db.execute('SELECT 1 FROM request_receipts WHERE request_id=?',
                                  (args.request_id,)).fetchone()):
            return None, None
        check(not prior or not prior.get('smart_id'), '任务已经进入派发轮次')
        return requests.begin(db, self.ledger, args, args.id, prior, [self.policy(), authorized(db)])

    def queue(self,task,prior,args):
        with self.connect(True) as db:
            authorized(db)
            create_tables(db)
            key=task['id']
            current_task=latest(db,key)
            op, replay=self.queue_request(db,args,current_task)
            if replay is not None:
                return replay
            check(not record(db,key) and current_task==prior,'原计划变化')
            check(self.policy(),'项目未启用')
            if prior:
                self.dependencies(db,task)
            db.execute('INSERT OR REPLACE INTO smart_plans VALUES(?,?,1)',(key,dump(task)))
            db.execute('INSERT INTO events(id,data) VALUES(?,?)',(key,dump(task)))
            db.execute('UPDATE smart_plans SET editing=0 WHERE id=?',(key,))
            requests.record(db,op,task)
        return task

    def reserve(self,task,request,prior=None,reuse=None):
        key=task['id']
        fingerprint=digest([task,actor(),request])
        with self.connect(True) as db:
            authority=authorized(db)
            create_tables(db)
            r=record(db,key)
            if r:
                check(r['input']==fingerprint and r['generation']==self.generation,'同名任务或请求参数冲突')
                return r,False
            check(not db.execute('SELECT 1 FROM smart_routes WHERE request=?',(request,)).fetchone(),'同号请求已使用')
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='request_receipts'").fetchone():
                check(not db.execute('SELECT 1 FROM request_receipts WHERE request_id=?',(request,)).fetchone(),'同号旧回执待核')
            expected=os.getenv('CODEX_EXPECTED_VERSION','')
            check(not expected or expected==str(requests.version(db,key)),'任务版本已变化')
            check(latest(db,key)==prior,'已有任务或原计划已变')
            check(not db.execute('SELECT 1 FROM integration_plans WHERE id=?',(key,)).fetchone(),'已有整合计划')
            deps=self.dependencies(db,task)
            tasks=current(db)
            self.check_scope(task,tasks)
            if reuse:
                check(reuse==record(db,reuse['id']) and latest(db,reuse['id'])['state']=='done','复用来源变化')
                for existing in tasks:
                    if existing['state'] not in ('done','cancel'):
                        check(existing.get('thread')!=reuse['worker'] and existing.get('directory')!=reuse['directory'],'目标已占用')
            now=int(time.time())
            r=dict(id=key,owner=actor(),authority=authority,task=task,decision=decide(task),input=fingerprint,
                   dependencies=deps,policy=self.policy(),generation=self.generation,round=1,seq=0,issued=now,
                   dispatch_id=str(uuid.uuid4()),expires=now+1800,reviewers=[],receipts=[])
            placeholder=dict(task,state='planned',route='smart',delivery='reserved',smart_id=r['dispatch_id'])
            if reuse:
                for k in ('worker','worker_turn','directory','tree_id','branch'):
                    r[k]=reuse[k]
                r['reused']=reuse['id']
                placeholder.update(directory=r['directory'],thread=r['worker'])
            db.execute('INSERT INTO smart_routes(id,request,data) VALUES(?,?,?)',(key,request,'{}'))
            return self.save(db,r,'reserved',placeholder),True

    def revoke(self,key):
        # Withdrawal remains possible after timeout, policy removal and handoff.
        with self.connect(True) as db:
            authorized(db)
            r=record(db,key)
            if not r and exists(db):
                item=latest(db,key)
                check(item and item.get('route')=='smart' and item['state'] in ('planned','waiting')
                      and not item.get('smart_id'), '没有可撤回的计划')
                revised=dict(item,state='cancel',cancel='未投递，已撤回')
                db.execute('UPDATE smart_plans SET editing=1 WHERE id=?',(key,))
                db.execute('INSERT INTO events(id,data) VALUES(?,?)',(key,dump(revised)))
                db.execute('UPDATE smart_plans SET editing=0 WHERE id=?',(key,))
                return dict(id=key,phase='closed',receipts=[])
            check(r and r['generation']==self.generation,'路由代际不匹配')
            if r['phase'] in ('revoked','closed'):
                return r
            t=latest(db,key)
            check(t and t.get('smart_id')==r['dispatch_id'] and t['state'] not in ('done','cancel'),'原交付已结束或代际变化')
            hold=dict(r['task'],state='blocked',route='smart',blocked='已撤权，保留执行现场，核对后再处理',
                      smart_id=r['dispatch_id'],delivery='uncertain')
            if r.get('worker'):
                hold.update(thread=r['worker'],directory=r['directory'])
            return self.save(db,r,'revoked',hold,reason='已撤权，不重发')
