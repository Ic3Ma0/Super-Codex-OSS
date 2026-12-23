"""One-shot coordination. Only explicit test-only blocks can be woken."""
from collections import Counter
import hashlib
import json
import os
import re
import sqlite3
import subprocess
from pathlib import Path

from . import cli as c, runtime, state_model

CASE = re.compile(r'(?:test|tests|integration_test)/[\w./-]+\.\w+::[\w.-]+')
ERRORS = (OSError, ValueError, KeyError, SystemExit, sqlite3.Error, subprocess.SubprocessError)


def cases(task):
    prefix, _, reason = task.get('blocked','').partition(':')
    names = reason.split()
    if task['state']=='blocked' and prefix=='tests' and names and all(
            CASE.fullmatch(n) and '..' not in Path(n).parts for n in names):
        return sorted(set(names))
    note=task.get('failure_record',{})
    if (task['state']=='blocked' and note.get('binding')==c.test_pin(task)
            and note.get('reason')==c.digest(task.get('blocked')) and note.get('evidence')):
        return note['cases']
    return []


def record_failures(db, tasks, args):
    t=tasks.get(args.id)
    c.require(t and t['state']=='blocked' and t.get('delivery')=='claimed' and t.get('dispatch_id')
              and t.get('review_revision') and t.get('blocked','').strip()
              and not t['blocked'].strip().startswith(('tests:', 'manual:')) and not t.get('recheck'),
              '只可补登记已认领且已核对的自由文本阻塞')
    names=sorted(set(args.cases))
    c.require(args.tests_only and args.evidence.strip() and len(names)==len(args.cases)
              and all(CASE.fullmatch(n) and '..' not in Path(n).parts for n in names),
              '须人工确认仅有测试阻塞，并提供精确用例和核实依据')
    c.checked_binding(t)
    c.require(c.delta(t)[0]['status']=='integrated','原单尚未完整整合')
    versions={name:list(c.main_version(name)) for name in files(names)}
    note=dict(event=args.event,cases=names,evidence=args.evidence.strip(),binding=c.test_pin(t),
              reason=c.digest(t['blocked']),versions=versions,actor=os.environ['CODEX_THREAD_ID'])
    if t.get('failure_record')!=note:
        row=db.execute('SELECT max(rowid) FROM events WHERE id=?',(args.id,)).fetchone()[0]
        c.require(row==args.event and not cases(t),'阻塞事件变化或已有补登记，禁止覆盖')
        t['failure_record']=note
        c.save(db,t)
    return dict(id=args.id,event=args.event,cases=names)


def files(names):
    return sorted({n.split('::')[0] for n in names})


def hints(task, paths):
    # Related names are suggestions only. Never append them to scope.
    tokens = {Path(p).stem.removesuffix('_test') for p in task.get('paths') or task['scope']}
    def stem(p):
        return Path(p).stem.removesuffix('_test').removeprefix('test_')
    return sorted(p for p in paths if stem(p) in tokens or any(
        stem(p).startswith(t+'_') for t in tokens if len(t)>=4))[:12]


def test_paths():
    return set(c.git('ls-files','--cached','--others','--exclude-standard','-z','--',
                     'test','tests','integration_test').split('\0'))-{''}


def cases_from_record(t):
    return t.get('failure_record',{}).get('binding')==c.test_pin(t) and bool(cases(t))


def untouched(t):
    c.require(t.get('delivery')=='claimed' and t.get('dispatch_id') and t.get('thread')
              and t.get('directory') and not any(t.get(k) for k in
              ('head','paths','local_review','integration_proof','rescue','checkpoint','recheck')),
              '仅支持已认领且未改动的公共修复单')
    c.clean_start(t)


def block_pin(task):
    # Receipt bookkeeping does not make the same block a new incident.
    return c.digest({k:v for k,v in task.items() if k!='recheck'})


def coordinate(tasks, fix, ids):
    c.require(fix,'需要已有独立修复单')
    key=fix['id']
    if fix['state']=='blocked':
        untouched(fix)
    c.require(fix['state'] in ('planned','running','review','blocked') and key not in ids,
              '需要已有独立修复单')
    names = cases(tasks[ids[0]]) if ids[0] in tasks else []
    c.require(names and sorted(fix['scope'])==files(names),'修复范围须精确覆盖失败测试文件')
    pins = {}
    for i in ids:
        t = tasks.get(i)
        c.require(t and cases(t)==names and t.get('delivery')=='claimed' and t.get('dispatch_id'),
                  '需要相同的明确测试阻塞')
        c.checked_binding(t)
        if cases_from_record(t):
            c.require(all(list(c.main_version(n))==v and c.version(fix['base'],n)==tuple(v)
                          for n,v in t['failure_record']['versions'].items()),'补登记的测试版本已变化')
        pins[i] = block_pin(t)
    for t in tasks.values():
        if t['id']!=key and t['state']!='cancel' and set(names).intersection(t.get('repair',{}).get('cases',())):
            c.require(t['state']=='done' and not any(t['repair']['targets'].get(i)==v for i,v in pins.items()),
                      '已有公共修复 '+t['id'])
    prior = fix.get('repair',{})
    c.require(not prior or prior['cases']==names,'修复目标变化')
    record = dict(prior, cases=names, targets={**prior.get('targets',{}), **pins})
    fix['repair']=record
    return dict(id=key, cases=names, targets=sorted(record['targets']))


def check_acceptance(fix):
    c.check_review(fix)
    ledger=c.common/f'{c.policy.prefix}-dispatch.sqlite3'
    with sqlite3.connect(ledger.as_uri()+'?mode=ro',uri=True) as db:
        row=db.execute('select data from events where rowid=? and id=?',
                       (fix['event_id'],fix['id'])).fetchone()
        c.require(row,'公共修复验收记录缺失')
        original=json.loads(row[0])
        for field in ('state','head','base','paths','scope','done','event_id','regression','local_review',
                      'thread','directory','dispatch_id','review_revision','repair','reviewed_tests','repair_base'):
            c.require(original.get(field)==fix.get(field),'公共修复验收记录变化')


def verified_fix(fix):
    c.require(fix and fix['state']=='done' and fix.get('event_id') and fix.get('done','').strip()
              and fix.get('local_review') and fix.get('delivery')=='claimed'
              and fix.get('regression','').strip() and fix.get('repair') and fix['paths']==files(fix['repair']['cases'])
              and sorted(fix['scope'])==fix['paths'], '修复尚未验收或范围变化')
    check_acceptance(fix)
    c.repair_base.verify_inputs(fix)
    for name in fix['paths']:
        c.require(c.main_version(name)==c.version(fix['head'],name),'主目录测试版本变化')


def successor_proof(task, proof):
    """An accepted test repair may replace only its pinned exact preimage."""
    ledger = c.common / f'{c.policy.prefix}-dispatch.sqlite3'
    for fix in c.snapshot(ledger).values():
        if fix.get('reviewed_tests')!=c.test_pin(task) or fix['state']!='done':
            continue
        c.require(fix.get('local_review') and fix.get('event_id') and fix.get('done','').strip()
                  and fix.get('delivery')=='claimed' and fix.get('fork_failure')
                  and sorted(fix['scope'])==fix['paths'] and set(fix['paths'])<=set(task['paths']),
                  '测试修复验收证据不完整')
        check_acceptance(fix)
        for name in task['paths']:
            rev = task['head']
            if name in fix['paths']:
                c.require(c.version(fix['base'],name)==c.version(rev,name),'修复前版本不匹配')
                rev=fix['head']
            c.require(c.main_version(name)==c.version(rev,name),'原单其他文件变化')
        return dict(proof,status='integrated',repair_event=fix['event_id'],missing=[])
    return proof


def check_authority(db, fix, target, automatic):
    role = c.control(db)
    if not automatic:
        return c.coordinator(role)
    # A worker can only finish the coordinator's exact, pre-authorized fan-out.
    c.require_owner(fix)
    repair = fix["repair"]
    consent = repair.get("continuation", {})
    c.require(not role["pending"] and consent.get("coordinator") == role["current"]
              and target in consent.get("pins", {})
              and consent["pins"][target] == repair["targets"][target],
              "接续范围变化或总指挥已交接")


def wake(ledger, key, i, apply, automatic=False):
    from contextlib import ExitStack
    verify = c.delivery_guard(ledger)
    with c.delivery_lock(key if automatic else i,nested=automatic), ExitStack() as stack, sqlite3.connect(ledger) as db:
        db.execute('BEGIN IMMEDIATE')
        tasks=c.latest_tasks(db)
        fix,t=tasks[key],tasks[i]
        from .route_store import repair_allowed
        repair_allowed(t)
        smart=fix.get('smart_id')
        if smart:
            import fcntl
            from .route_flow import lock
            stack.enter_context(lock(c.common / (c.policy.prefix+'-route-owner.lock'),fcntl.LOCK_SH))
            c.require_owner(fix)
        check_authority(db, fix, i, automatic)
        if t.get('recheck',{}).get('event')==fix.get('event_id') and fix.get('event_id'):
            return t['recheck']['state']
        verified_fix(fix)
        c.require(fix['repair']['targets'][i]==block_pin(t) and cases(t)==fix['repair']['cases'],
                  '原单或阻塞已变化')
        if cases_from_record(t):
            note=t['failure_record']
            row=db.execute('select data from events where rowid=? and id=?',(note['event'],i)).fetchone()
            original=json.loads(row[0]) if row else {}
            c.require(original.get('state')=='blocked' and c.test_pin(original)==note['binding']
                      and original.get('blocked')==t['blocked'] and set(note['versions'])==set(fix['paths'])
                      and all(c.version(fix['base'],n)==tuple(v) for n,v in note['versions'].items()),
                      '原始阻塞或失败测试版本无法复核')
        c.target(t['thread'])
        c.require(t['thread']!=fix['thread'] and not any(v['id']!=i and v['state'] not in ('done','cancel')
                  and v.get('thread')==t['thread'] for v in tasks.values()),'会话占用')
        c.checked_binding(t)
        c.require(c.delta(t)[0]['status']=='integrated','原单尚未完整整合')
        version=db.execute('pragma data_version').fetchone()

        def resume():
            db.execute('BEGIN IMMEDIATE')
            verify()
            check_authority(db, fix, i, automatic)
            latest=c.latest_tasks(db)
            c.require(db.execute('pragma data_version').fetchone()==version
                      and latest[i]==t and latest[key]==fix,'接续版本或原单已变化')
            if smart:
                c.require_owner(fix)

        db.commit()
        with c.codex_desktop.checked(t) as (call, st):
            c.require(st['idle'] and st['turn_id'],'原会话非空闲')
            if not apply:
                return 'ready'
            prompt=(f"公共修复 {key} 已验收。仅接续原单 {i}，不扩大范围、不派单。"
                    f"在主目录 {c.common.parent} 执行 python3 {c.entry()} deliver {i} 核实整合。"
                    f"复跑 {' '.join(cases(t))} 和完整回归，完成本单所有功能及界面验收。"
                    "仅在通过后按项目约定 done 并附 --regression 实际回归证据，失败保留阻塞。")
            resume()
            t['recheck']=dict(event=fix['event_id'],fix=key,state='unknown',turn=st['turn_id'])
            c.save(db,t)
            db.commit()  # A lost reply cannot authorize another automatic wake.
            again=c.codex_desktop.inspect(call,t)
            c.require(again['idle'] and again['turn_id']==st['turn_id'],'原会话变化')
            verified_fix(fix)
            c.checked_binding(t)
            c.require(c.delta(t)[0]['status']=='integrated','主目录变化')
            resume()
            db.commit()
            verify()
            turn=c.codex_desktop.start(call,dict(t,dispatch_id=str(c.uuid.uuid4()),idle_turn=st['turn_id']),prompt)
            resume()
            if turn!=st['turn_id'] and not c.known_turn(db,t,turn):
                t['recheck'].update(state='sent',turn=turn)
                c.save(db,t)
            return t['recheck']['state']


def recheck(ledger,key,apply,automatic=False):
    fix=c.snapshot(ledger).get(key)
    verified_fix(fix)
    result={}
    for i in fix['repair']['targets']:
        try:
            result[i]=wake(ledger,key,i,apply,automatic)
        except (Exception, SystemExit) as exc:
            saved=c.snapshot(ledger).get(i,{}).get('recheck',{})
            if saved.get('event')==fix['event_id']:
                result[i]=saved['state']
            else:
                result[i]=str(exc)[:120] if isinstance(exc,SystemExit) else 'unavailable'
    return result


def report(ledger,since,all_items=False,witness=None):
    with sqlite3.connect(ledger.as_uri()+'?mode=ro',uri=True) as db:
        db.execute('BEGIN')
        tasks=c.latest_tasks(db)
        events=dict(db.execute('select id,max(rowid) from events group by id'))
        cursor=db.execute('select coalesce(max(rowid),0) from events').fetchone()[0]
        stat = ledger.stat()
        generation = hashlib.sha256(f'{ledger}/{stat.st_dev}/{stat.st_ino}'.encode()).hexdigest()
        def marker(n):
            digest = hashlib.sha256(f'{generation}/{n}/'.encode())
            last = 0
            for last,key,raw in db.execute('select rowid,id,data from events where rowid<=? order by rowid',(n,)):
                digest.update(f'{last}/{len(key.encode())}/{key}{len(raw.encode())}/{raw}'.encode())
            return digest.hexdigest() if last == n else ''
        current_marker = marker(cursor)
        cursor_invalid = not 0 <= since <= cursor or (witness is not None and
                                                     (not witness or witness!=marker(since)))
        if cursor_invalid:
            since = cursor
        previous={k:json.loads(raw) for k,raw in db.execute(
            'select id,data from events where rowid in (select max(rowid) from events where rowid<=? group by id)',(since,))}
        resumed = {k for k, in db.execute(
            "select distinct id from events where rowid>? and json_extract(data,'$.state')='running'",(since,))} if not cursor_invalid else set()
        if cursor_invalid:
            previous = dict(tasks)
    paths=test_paths()
    # Show only a repair pinned to this exact block. A later failure with the
    # same test name must not inherit an old fix or its completion evidence.
    repairs = {(target, pin): fix for fix in tasks.values() if fix.get('state') != 'cancel'
               for target, pin in fix.get('repair', {}).get('targets', {}).items()}
    groups={}
    rows=[]
    for key,t in tasks.items():
        old=previous.get(key,{})
        state=t['state']
        names=cases(t)
        for name in names:
            groups.setdefault(name,[]).append(key)
        if state=='blocked':
            change='known' if key not in resumed and old.get('state')=='blocked' and old.get('decision_id')==t.get('decision_id') and old.get('blocked')==t.get('blocked') and old.get('issue_class')==t.get('issue_class') and cases(old)==names else 'new'
        elif old.get('state')=='blocked' and state=='done':
            change='resolved'
        else:
            change='known' if old else 'new'
        stage={'planned':'binding','waiting':'dependencies','review':'acceptance','blocked':'blocked',
               'done':'complete','cancel':'cancelled'}.get(state,'execution' if t.get('delivery')=='claimed' else 'delivery')
        integration='unknown' if t['scope'] else 'readonly'
        if state=='done' and t['scope']:
            integration='at_acceptance'
        elif t.get('local_review') and state in ('blocked','review'):
            try:
                c.checked_binding(t)
                integration=c.delta(t)[0]['status']
            except ERRORS:
                pass
        reason = 'test_failure' if names else (
            'manual' if state=='blocked' and t.get('blocked','').startswith('manual:') else
            'dependency' if state=='waiting' and state_model.dependency_records(t) else None)
        if state=='planned' and t.get('rotation'):
            stage=t['rotation']['phase']
        lifecycle = state_model._state(t)
        dependencies = state_model.dependency_report(t, tasks)
        issue = state_model.issue_projection(t, names, integration)
        if state == 'planned' and (work := c.unbound_work(t)) and work['committed']:
            stage = 'unbound_worktree'
            reason = work['next']
            issue.update(action_required=True, issue_class='integration_blocked', observed_work=work,
                         attention_reason='unbound commit', next=work['next'], evidence_source=['git worktree'])
        receipt = t.get("recheck", {})
        fix = repairs.get((key, block_pin(t))) if names else None
        if fix:
            issue["repair_task"] = fix["id"]
            if fix["state"] == "done":
                stage = "awaiting_recheck"
                issue["next"] = "recheck " + fix["id"]
            else:
                stage = "repair_pending"
                issue["next"] = "track repair " + fix["id"]
        if state == "blocked" and receipt.get("state") in ("sent","unknown"):
            stage = "rechecking" if receipt["state"] == "sent" else "verify_receipt"
            issue["next"] = "verify original regression and acceptance" if stage == "rechecking" else "inspect receipt, do not resend"
        rows.append(dict(id=key,event=events[key],change=change,stage=stage,state=state,
                         needs_user=t.get('needs_user',''), decision_id=t.get('decision_id',''),
                         lifecycle=lifecycle,dependencies=dependencies,
                         classification=change,
                         **issue,
                         integration=integration,
                         acceptance='accepted' if state=='done' else 'cancelled' if state=='cancel' else 'pending',
                         reason=reason or issue['issue_class'],related_tests=hints(t,paths) if state not in ('done','cancel') else [],
                         repair=t.get('repair',{}).get('cases',[]),recheck=t.get('recheck',{}).get('state')))
    health = dict(expired_worktrees=[], unconsumed_plans=[], orphan_tasks=[], unverified_changes=[],
                  old_core=runtime.status().get('state') != 'ready')
    for key, task in tasks.items():
        if task.get('state') not in ('done', 'cancel', 'waiting'):
            if not task.get('directory') or not Path(task['directory']).is_dir():
                health['orphan_tasks'].append(key)
        if task.get('directory') and task.get('state') not in ('done', 'cancel'):
            if not Path(task['directory']).is_dir():
                health['expired_worktrees'].append(key)
    try:
        with sqlite3.connect(ledger.as_uri()+'?mode=ro', uri=True) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='integration_plans'").fetchone():
                health['unconsumed_plans'] = [key for key, raw in db.execute(
                    'SELECT id,data FROM integration_plans') if json.loads(raw).get('status') != 'applied']
    except sqlite3.Error:
        health['unconsumed_plans'] = ['unknown']
    counts = {label: sum(row['change']==label for row in rows)
              for label in ('new','known','resolved','manual','unknown')}
    state_counts = Counter(row['state'] for row in rows)
    lifecycle_counts = Counter(row['lifecycle'] for row in rows)
    issue_counts = {label: sum(row['issue_class']==label for row in rows)
                    for label in state_model.ISSUE_NEXT}
    actionable = sum(row['action_required'] for row in rows)
    if not all_items:
        rows = [row for row in rows if row['action_required'] or row['change'] == 'resolved']
    return dict(cursor=cursor, cursor_invalid=cursor_invalid, full_review=cursor_invalid, marker=current_marker, core=runtime.status(),counts=counts,
                change_counts={k:counts[k] for k in ("new","known","resolved")},
                state_counts=state_counts,lifecycle_counts=lifecycle_counts,action_required_count=actionable,
                issue_counts=issue_counts, tasks=rows,failures=groups,health=health)
