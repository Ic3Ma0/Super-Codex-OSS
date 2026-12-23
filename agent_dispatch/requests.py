"""Bind compatibility operations in the same receipt namespace as the Go writer."""
import hashlib
import json
import os
import uuid
from pathlib import Path


def version(db, key):
    return db.execute('select coalesce(max(rowid),0) from events where id=?', (key,)).fetchone()[0]


def begin(db, ledger, args, key, task, observed):
    explicit = getattr(args, 'request_id', None)
    env = os.getenv('CODEX_REQUEST_ID')
    if env and explicit and explicit != env:
        raise SystemExit('请求号冲突')
    request = explicit or env or str(uuid.uuid4())
    expected = os.getenv('CODEX_EXPECTED_VERSION', '')
    stat = ledger.stat()
    fields = {k: v for k, v in vars(args).items() if k != 'request_id'}
    identity = [str(ledger), stat.st_dev, stat.st_ino, key, os.getenv('CODEX_THREAD_ID'),
                os.getcwd(), fields, observed, expected]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, default=str).encode()).hexdigest()
    before = version(db, key)
    db.execute('create table if not exists request_receipts(request_id text primary key,result text not null)')
    db.execute('''create table if not exists operation_bindings(request_id text primary key,digest text not null,
                  task text,action text,before_version integer,after_version integer)''')
    db.execute('create table if not exists operation_proofs(request_id text primary key,proof text not null)')
    row = db.execute('''select result,digest,after_version from request_receipts
        left join operation_bindings using(request_id) where request_id=?''', (request,)).fetchone()
    if row:
        if not task or row[1] != digest or not row[2] or row[2] > before:
            raise SystemExit('请求归属不符或历史回执待核')
        proof = db.execute("""select e.data,p.proof from events e join operation_proofs p on p.request_id=?
                              where e.id=? and e.rowid=?""", (request,key,row[2])).fetchone()
        if not proof or proof[1] != hashlib.sha256((proof[0]+'\0'+row[0]).encode()).hexdigest():
            raise SystemExit('回执与原事件不一致，须核实恢复点')
        prior = json.loads(row[0])
        if prior.get('id') != key or prior.get('dispatch_id') != task.get('dispatch_id'):
            raise SystemExit('任务轮次已变化')
        for k in ('request', 'continue', 'wake', 'dispatch', 'ticket', 'standby', 'native_token', 'rotation', 'review_token'):
            prior.pop(k, None)
        prior.update(replayed=True, current_state=task['state'], current_version=before, result_version=row[2])
        return None, prior
    if expected and expected != str(before):
        raise SystemExit('任务版本已变化')
    return (request, digest, key, args.action, before), None


def record(db, operation, task):
    if not operation:
        return
    stored = db.execute('select data from events where id=? order by rowid desc limit 1',(operation[2],)).fetchone()[0]
    result = json.dumps(task)
    proof = hashlib.sha256((stored+'\0'+result).encode()).hexdigest()
    db.execute('insert into operation_proofs values(?,?)', (operation[0],proof))
    db.execute('insert into request_receipts values(?,?)', (operation[0],result))
    db.execute('insert into operation_bindings values(?,?,?,?,?,?)', (*operation, version(db, operation[2])))
