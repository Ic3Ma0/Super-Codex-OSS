"""Selected local reports. No lifecycle writes, auto-dispatch or maintenance."""
from collections import Counter
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time

from .evaluation import unique_object

FAILURES = (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError,
            sqlite3.Error, subprocess.SubprocessError, ImportError)
HIGH = re.compile(r'(?<![a-z])(?:lock(?:ed|s|ing)?|flock|state|transaction|atomic)(?![a-z])|'
                  r'data|storage|sql|migration|persist|ledger|write|permission|auth|credential|concurr|mutex|'
                  r'dispatch|delivery|fork|receipt|workflow|restore|recover|rollback|resume|backup|cleanup|prune|delete|remove|'
                  r'数据|写入|迁移|存储|权限|授权|并发|互斥|事务|状态机|状态写|投递|派单|换班|回执|恢复|备份|回滚|清理|删除|回收')
DAY = 86400


def advice(task):
    paths = (task.get('scope') or []) + (task.get('paths') or [])
    risk = task.get('risk','')
    text = ' '.join([*paths,task.get('goal',''),risk]).lower()
    failed = task.get('failed_rounds') or 0
    if task.get('needs_user') or risk in ('outside','decision'):
        next_step = 'decision'
    elif failed >= 2:
        next_step = 'investigate'
    elif risk == 'high' or HIGH.search(text):
        next_step = 'independent_review'
    elif failed or risk == 'scenario' or len(task.get('scope') or [])>1 or len(task.get('paths') or [])>1:
        next_step = 'scenario_check'
    else:
        next_step = 'project_acceptance'
    return dict(id=task['id'], state=task['state'], next=next_step,
                max_reviewers=int(next_step=='independent_review'), authorized=False,
                dispatch=False, review_verified=None, evidence='scope_and_reported_paths')


def common_dir():
    return Path(subprocess.check_output(['git','rev-parse','--path-format=absolute','--git-common-dir'],
                                      text=True,timeout=3).strip()).resolve(strict=True)


def gate(common, key):
    import readonly_release as rr
    if not rr.RELEASES.is_dir() or common != common.resolve():
        return None
    _, project, cfg = rr.selected(key, common=common)
    if project['prefix']!='mobile':
        return None
    return project


def enabled(root, key):
    try:
        return gate(Path(root)/'.git',key) is not None
    except FAILURES:
        return False


def read_events(common):
    path=common/'mobile-dispatch.sqlite3'
    st=path.stat()
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        db.execute('pragma query_only=on')
        rows=db.execute('select rowid,id,data from events order by rowid').fetchall()
    new=path.stat()
    if (st.st_ino,st.st_size,st.st_mtime_ns)!=(new.st_ino,new.st_size,new.st_mtime_ns):
        raise ValueError('台账正在变化')
    return rows


def marker(generation, rows, until):
    h=hashlib.sha256(f'{generation}/{until}/'.encode())
    last=0
    for n,key,data in rows:
        if n>until:
            break
        a,b=key.encode(),data.encode()
        h.update(f'{n}/{len(a)}/'.encode()+a+str(len(b)).encode()+b'/'+b)
        last=n
    return h.hexdigest() if last==until else ''


def routes(rows, ident=None):
    latest={key:data for _,key,data in rows}
    result=[]
    for key,data in latest.items():
        if ident is not None and key!=ident:
            continue
        t=json.loads(data,object_pairs_hook=unique_object)
        if t['id']!=key:
            raise ValueError('任务归属变化')
        if ident is not None or t['state'] not in ('done','cancel','cancelled'):
            result.append(advice(t))
    if ident is not None and not result:
        raise ValueError('未知任务')
    return result


def annotate(result,common,task=None):
    """Add advisory fields only to the selected project's existing read commands."""
    try:
        project=gate(common,'route-check')
        if not project:
            return
        if task is not None:
            result['v2_advice']=advice(task)
            return
        rows=read_events(common)
        if (rows[-1][0] if rows else 0)!=result['cursor']:
            return
        report=dict(mode='advisory',routes=routes(rows),marker=marker(project['generation'],rows,result['cursor']))
        if gate(common,'route-check')==project:
            result['v2']=report
    except FAILURES:
        return


def inventory(common):
    # No registered reclaimable class is enabled on this pilot. Unknown objects stay protected.
    path=common/'super-codex-artifacts'
    stat=os.statvfs(common)
    return dict(volume=common.stat().st_dev,free_bytes=stat.f_bavail*stat.f_frsize,
                available_reservations=None, registered_candidates=0, selected=0,
                estimated_bytes=None, released_bytes=0, protected=True,
                reason='unverified_inventory' if os.path.lexists(path) else 'no_registered_candidates')


def eligible(t, n):
    if t.get('state')!='done' or t.get('event_id')!=n or t.get('exempt') or t.get('viewed') is not True:
        return False
    receipt=t.get('simulators') or {}
    captures=receipt.get('captures') or {}
    return bool(t.get('head') and receipt.get('run') and all(captures.get(k) for k in ('ios','experience','android')))


def journal(project):
    import readonly_release as rr
    token=project['observation_id']
    if not re.fullmatch('[0-9a-f]{32}',token):
        raise ValueError('预演批次不符')
    folder=rr.RELEASES/'observations'/token
    if not folder.is_dir() or folder.resolve()!=folder or rr.identity(folder)!=project['observation_directory']:
        raise ValueError('预演目录已变化')
    return folder


def sample(project,n,data):
    return hashlib.sha256(f"{project['observation_id']}/{project['generation']}/{n}/".encode()+data.encode()).hexdigest()


def observe_delivery(common, task):
    """Best effort after an existing done commit. No command retries, child processes or ledger changes."""
    try:
        n=task.get('event_id')
        if type(n) is not int or not eligible(task,n):
            return
        project=gate(common,'record-preview')
        if not project or n<=project['start_cursor']:
            return
        folder=journal(project)
        path=common/'mobile-dispatch.sqlite3'
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
            row=db.execute('select id,data from events where rowid=?',(n,)).fetchone()
        if not row or row[0]!=task['id']:
            return
        t=json.loads(row[1],object_pairs_hook=unique_object)
        if not eligible(t,n) or t['id']!=row[0] or t['head']!=task['head']:
            return
        result=inventory(common)
        key=sample(project,n,row[1])
        stamp=int(time.time())
        if stamp<project['start_at'] or stamp>=project['valid_until']:
            return
        obs=dict(delivery=key,at=stamp,policy=project['policy'],synthetic=False,
                 reason=result['reason'],selected=0,released_bytes=0,protected=True)
        if gate(common,'record-preview')!=project or journal(project)!=folder:
            return
        dest=folder/(key+'.json')
        if os.path.lexists(dest):
            return
        with tempfile.NamedTemporaryFile(dir=folder,mode='w') as tmp:
            json.dump(obs,tmp,sort_keys=True)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(tmp.name,dest)
        directory=os.open(folder,os.O_RDONLY)
        try:os.fsync(directory)
        finally:os.close(directory)
    except FAILURES:
        # A missing preview remains visible as a gap. Never retry the successful delivery.
        return


def observation(common, project, rows):
    if not project.get('record-preview'):
        return dict(status='off',activation=False)
    folder=journal(project)
    start=project['start_cursor']
    if marker(project['generation'],rows,start)!=project['start_marker']:
        raise ValueError('起始记录已变，暂停统计')
    now=int(time.time())
    observed=set()
    expected=set()
    for n,ident,data in rows:
        if n<=start:continue
        t=json.loads(data,object_pairs_hook=unique_object)
        if t.get('id')==ident and eligible(t,n):
            expected.add(sample(project,n,data))
    last=0
    for p in folder.glob('*.json'):
        if p.is_symlink() or not p.is_file() or p.stat().st_size>1024:
            raise ValueError('观察记录异常')
        r=json.loads(p.read_bytes(),object_pairs_hook=unique_object)
        if (p.stem not in expected or r.get('delivery')!=p.stem or type(r.get('at')) is not int
                or not project['start_at']<=r['at']<=now or r['at']>=project['valid_until']
                or r.get('policy')!=project['policy'] or r.get('synthetic') is not False
                or r.get('protected') is not True or r.get('selected')!=0 or r.get('released_bytes')!=0
                or r.get('reason') not in ('no_registered_candidates','unverified_inventory')):
            raise ValueError('观察记录与本次台账不符')
        observed.add(p.stem)
        last=max(last,r['at'])
    span=max(0,last-project['start_at'])
    missing=len(expected-observed)
    state='expired' if now>=project['valid_until'] else 'missing_evidence' if missing else 'observing'
    return dict(status=state,started_at=project['start_at'],valid_until=project['valid_until'],last_sample=last or None,
                observed_span_seconds=span,required_seconds=14*DAY,distinct_deliveries=len(observed),
                required_deliveries=50,missing_samples=missing,positive_controls=0,activation=False,
                duration_and_count_met=state=='observing' and span>=14*DAY and len(observed)>=50)


def legacy_writer():
    from . import runtime
    writer = runtime.status()
    return writer['state'] != 'ready'


def receipt_check(common, rows, request):
    """Diagnose known failures of the legacy writer, without accessing a receipt payload."""
    if not isinstance(request,dict) or set(request)-{'id','action','evidence','kind','question','request_id'}:
        raise ValueError('输入字段无效')
    if any(not isinstance(v,str) or not v.strip() for v in request.values()):
        raise ValueError('字段须为非空文本')
    action=request['action']
    if action not in ('blocked','resume','ack'):
        raise ValueError('未知操作')
    ident=request['id']
    latest=next(json.loads(d) for _,k,d in reversed(rows) if k==ident) if any(k==ident for _,k,_ in rows) else None
    if not latest or latest.get('id')!=ident:
        raise ValueError('未知任务')
    problems=[]
    key=request.get('request_id') or os.environ.get('CODEX_REQUEST_ID','')
    question=request.get('question','')
    if action!='blocked' and ('kind' in request or question):
        raise ValueError('参数不适用')
    if action=='ack':
        if 'evidence' in request:raise ValueError('确认无需证据文本')
        if latest.get('state')!='done' or not latest.get('event_id') or latest.get('acked'):
            problems.append('completion_not_pending')
    else:
        raw=request['evidence']
        if latest.get('state') not in ('review', 'running' if action=='blocked' else 'blocked'):
            problems.append('state_mismatch')
        if question and legacy_writer():
            problems.append('legacy_adapter_omits_question')
        if not key:
            v=json.dumps(latest['review_revision'],ensure_ascii=False,separators=(',',':')) if 'review_revision' in latest else ''
            key=hashlib.sha256('|'.join((action,ident,request.get('kind',''),raw,v)).encode()).hexdigest()
    path=common/'mobile-dispatch.sqlite3'
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        table=db.execute("select 1 from sqlite_master where type='table' and name='request_receipts'").fetchone()
        if key and table and db.execute('select 1 from request_receipts where request_id=?',(key,)).fetchone():
            problems.append('receipt_exists_do_not_replay')
    return dict(problems=problems,decision='hold' if problems else 'no_known_collision',
                writer_authorized=False,snapshot_only=True,dispatch=False)


def run(command, options, binary, project, cfg):
    if command=='archive-verify':
        if len(options)!=1:raise ValueError('请提供一个本地归档路径')
        from .bundle_restore import verify
        return verify(options[0],json.load(sys.stdin,object_pairs_hook=unique_object))
    if command in ('blind-plan','blind-score') and not options:
        from .blind import process
        data=process(command,sys.stdin.buffer)
        if command=='blind-plan':
            return data
        import io
        from .evaluation import process as validate
        payload=validate('compare',io.BytesIO(json.dumps(data).encode()))
        report=json.loads(subprocess.check_output([binary,'core','compare'],input=payload,timeout=15))
        if report['source']!='offline':
            raise ValueError('评分来源异常')
        return dict(report,readonly_release={k:cfg[k] for k in ('commit','version','sha256')})
    if command not in ('route-check','v2-status','resource-preview','receipt-check') or len(options)>int(command=='route-check'):
        raise ValueError('额外参数无效')
    common=common_dir()
    rows=read_events(common)
    cursor=rows[-1][0] if rows else 0
    output=dict(mode='readonly',cursor=cursor,marker=marker(project['generation'],rows,cursor),
                readonly_release={k:cfg[k] for k in ('commit','version','sha256')})
    if command=='receipt-check':
        raw=sys.stdin.buffer.read(1<<20)
        if len(raw)>=1<<20:raise ValueError('输入过大')
        output.update(receipt_check(common,rows,json.loads(raw,object_pairs_hook=unique_object)))
    if command=='route-check' or command=='v2-status' and project.get('route-check'):
        output['routes']=routes(rows,options[0] if options else None)
        from .smart import selected
        if selected(common,project['prefix'],diagnostic=True):
            from .route_store import record
            from .route_policy import decide
            items={key:json.loads(data) for _,key,data in rows}
            ledger=common / (project['prefix']+'-dispatch.sqlite3')
            with closing(sqlite3.connect(ledger.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
                for route in output['routes']:
                    task=items[route['id']]
                    if task.get('route')!='smart':
                        continue
                    r=record(db,task['id'])
                    decision=r['decision'] if r else decide(task)
                    route.update(decision, max_reviewers=int(decision['requires_review']),
                                 evidence='recorded_route' if r else 'plan',
                                 phase=r['phase'] if r else task['state'],
                                 review_verified=bool(r and r.get('proof') and r['phase']=='accepted'
                                                      and r['decision']['requires_review']))
            if read_events(common)!=rows:
                raise ValueError('台账已变化')
    if command=='resource-preview' or command=='v2-status' and project.get('resource-preview'):
        output.update(inventory=inventory(common), observation=observation(common,project,rows))
    if command=='v2-status':
        from . import runtime
        w=runtime.status()
        health=json.loads(subprocess.check_output([binary,'core','--prefix',project['prefix'],'health'],
                                                timeout=15,stdin=subprocess.DEVNULL))
        if health['marker']!=output['marker'] or health['generation']!=project['generation']:
            raise ValueError('快照已变化')
        output['legacy_warnings']=['no_automatic_replay','independent_review_not_verified']
        if legacy_writer():
            output['legacy_warnings'].extend(['preflight_requests_with_receipt_check','adapter_question_not_forwarded'])
        # The read-only selector cannot certify the separate writer policy.
        writer_policy = os.path.lexists(common/(project['prefix']+'-pilot.json'))
        output.update(writer={k:w[k] for k in ('version','state','disabled')},
                      controls=dict(automatic_review=None if writer_policy else False,automatic_dispatch=False,
                                    automatic_cleanup=False,shared_learning=None if writer_policy else False), states=health['state_counts'],
                      attention=health['attention'], lifecycle=health['lifecycle_counts'],
                      pending=health['pending_or_unknown'],last_event=health['last_event_at'],
                      worktrees_protected=len(health['resource_ownership']),database_bytes=health['database_bytes'])
        from .smart import selected
        if selected(common,project['prefix'],diagnostic=True):
            output['controls'].update(automatic_review=True, automatic_dispatch=True,
                                      dispatch_requires_send=True)
            output['legacy_warnings'].remove('independent_review_not_verified')
            output['legacy_warnings'].append('legacy_tasks_without_smart_proof_not_reviewed')
        if 'routes' in output:
            output['routing_matches_core']=dict(Counter(r['next'] for r in output['routes']))==health['routing_shadow']
    return output
