"""Selected local command boundary. A query never loads a desktop session."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import re
import time

from . import route_tree as workspace, runtime
from .route_flow import check_diff, delivery, drive, lock, receive
from .route_store import (Store, actor, authorized, check, current, digest,
                          dump, exists, identity, latest, record)
from .state_model import DEPENDENCY_KINDS

ROOT = Path(__file__).resolve().parents[1]
ACTIVE = ROOT / '.git/smart-routing/active.json'
COMMANDS = ('route-status', 'route-resume', 'route-revoke')
PROJECT = ('done', 'deliver', 'checkpoint', 'blocked', 'resume')
ADAPTER = ('dispatch.py', 'dispatch_project.py', 'simulator_delivery.py')


def fingerprint(file):
    check(file.resolve() == file and file.is_file(), '程序路径异常')
    return hashlib.sha256(file.read_bytes()).hexdigest()


def sources(root=ROOT):
    files = [root/'dispatch.py', root/'readonly_release.py',root/'agent_dispatch/desktop_bridge.js',
             *(root/'agent_dispatch').glob('*.py')]
    return {str(p.relative_to(root)): fingerprint(p) for p in files}


def adapter(root):
    files = [root/'tools'/name for name in ADAPTER]
    files.extend((root/'tools/device_tests').rglob('*.py'))
    return {str(f.relative_to(root/'tools')): fingerprint(f) for f in files}


def unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs), '重复的路由配置')
    return result


def enrolled(common, prefix):
    """Check project and adapter identity independently of permission to write."""
    if not os.path.lexists(ACTIVE):
        return ''
    fingerprint(ACTIVE)
    cfg = json.loads(ACTIVE.read_bytes(), object_pairs_hook=unique)
    check(cfg['sources'] == sources(), '智能路由程序已变化，保留待核')
    ledger = common / (prefix + '-dispatch.sqlite3')
    if prefix == 'mobile':
        entry = cfg['projects'].get(identity(common))
        if not entry:
            return ''
        check(entry['adapter'] == adapter(common.parent) and entry['ledger'] == identity(ledger),
              '适配器或台账已变化，暂停智能路由')
    elif prefix == 'agent':
        if (not cfg.get('generic') or not ledger.is_file()
                or (common / 'mobile-dispatch.sqlite3').exists()):
            return ''
        created = getattr(ledger.stat(), 'st_birthtime', 0)
        if 'bindings' in cfg and cfg['bindings'].get(identity(common)) != identity(ledger):
            return ''
        if created < cfg['generic_since'] and identity(common) not in cfg.get('allow', []):
            return ''
        entry = dict(since=cfg['generic_since'])
    else:
        return ''
    return digest([prefix, identity(common), cfg['sources'], entry])


def selected(common, prefix, *, diagnostic=False):
    stamp = enrolled(common, prefix)
    if not stamp:
        return ''
    try:
        runtime.index.executable()
        pin, revision = runtime.verified_pilot(common, prefix)
        if prefix == 'agent':
            check(not any(os.path.lexists(common/('mobile-'+suffix)) for suffix in
                          ('pilot.json','ledger.bound')), '项目须从适配入口操作')
        if pin:
            check('enforce' not in (pin['review'], pin['routing']), '强制策略须使用对应验收通道')
    except (ValueError, OSError):
        if diagnostic:
            return ''
        raise ValueError('项目策略、版本或台账待核，仅可只读诊断') from None
    return digest([stamp, revision]) if revision else stamp


def policy(common, prefix):
    stamp = selected(common, prefix)
    check(stamp, '该项目没有启用智能路由')
    return stamp


def status(store, key, stamp):
    out = dict(enabled=bool(stamp), project=store.prefix, release=stamp, mode='explicit_send',
               automatic_review=bool(stamp), automatic_cleanup=False)
    with store.connect() as db:
        if key:
            r = record(db, key)
            if not r:
                planned = latest(db,key)
                check(planned and planned.get('route')=='smart','没有该智能任务')
                return dict(out,id=key,project_state=planned['state'],phase=planned['state'],
                            active_authorization=False,next='finished' if planned['state']=='cancel'
                            else 'send 或 activate --send 才会投递')
            role = json.loads(db.execute('SELECT data FROM coordinator WHERE id=1').fetchone()[0])
            task = latest(db,key)
            state = task['state']
            active = (r['authority'] == digest(role) and not role.get('pending')
                      and r['generation']==store.generation and r['policy']==stamp
                      and r['last'] <= time.time() < r['expires']
                      and r['phase'] not in ('hold','revoked','closed')
                      and state not in ('done','cancel'))
            out.update(summary(r), project_state=state,active_authorization=active)
            if state in ('done','cancel'):
                out['next']='finished'
            elif not active:
                out['next']='stop'
            elif state == 'blocked':
                out['next']='decision' if task.get('needs_user') else 'resume '+key
        elif exists(db):
            out['phases'] = dict(db.execute("SELECT json_extract(data,'$.phase'),count(*) FROM smart_routes GROUP BY 1"))
    return out


def summary(r):
    result = {k:r[k] for k in ('id','phase','decision','round','worker','directory','head','paths','reused',
                                'reviewers','proof','turn','dispatch_id','reason','expires') if k in r}
    result['receipts'] = [{k:item[k] for k in ('step','thread','turn','readonly')} for item in r['receipts']]
    result['next'] = {'accepted':'project_acceptance','waiting':'route-resume '+r['id'],
                      'revoked':'stop','hold':'investigate'}.get(r['phase'], 'verify')
    return result


def parser(action):
    p = argparse.ArgumentParser(prog=action, allow_abbrev=False)
    p.add_argument('id', **({'nargs':'?'} if action == 'route-status' else {}))
    if action == 'route-revoke':
        p.add_argument('--settle', action='store_true')
    if action in ('route-status','route-revoke'):
        return p
    p.add_argument('--wait', type=int, default=90)
    if action == 'route-resume':
        return p
    p.add_argument('--desktop', action='store_true')
    p.add_argument('--request-id', default=os.getenv('CODEX_REQUEST_ID'))
    p.add_argument('--risk', choices=['high','scenario','decision','outside','low'])
    if action != 'send':
        p.add_argument('--send', action='store_true')
        p.add_argument('--reason')
        start = p.add_mutually_exclusive_group(required=action=='activate')
        start.add_argument('--base')
        if action == 'plan':
            p.add_argument('--repair-for',nargs='+')
            p.add_argument('--auto-recheck',action='store_true')
            start.add_argument('--reuse')
            start.add_argument('--follow')
            p.add_argument('--goal', required=True)
            p.add_argument('--accept', required=True)
            p.add_argument('--after', nargs='+')
            p.add_argument('--dependency', action='append', nargs=2)
            mode = p.add_mutually_exclusive_group(required=True)
            mode.add_argument('--scope', nargs='+', action='extend')
            mode.add_argument('--readonly', action='store_true')
    return p


def reuse_candidate(store, db, task, explicit):
    choices = []
    if exists(db):
        for key, raw in db.execute('SELECT id,data FROM smart_routes ORDER BY rowid DESC'):
            r = json.loads(raw)
            if (r['phase'] == 'accepted' and (not explicit or key == explicit)
                    and r['owner'] == actor() and r['authority'] == authorized(db)
                    and r['policy'] == store.policy() and r['task']['scope'] == task['scope']
                    and r['head'] == task['base'] and latest(db,key)['state'] == 'done'
                    and not r.get('reused')):
                from .desktop import worker_compactions
                count = worker_compactions(latest(db,key))
                if count is not None and count < 2:
                    choices.append(r)
    if explicit:
        check(len(choices) == 1, '复用来源不满足同项目、同范围、已完成及同一基线要求')
    return choices[0] if len(choices) == 1 else None


def plan(store, action, args):
    key = args.id
    check(re.fullmatch('[a-z0-9][a-z0-9-]{0,99}', key), '无效任务名')
    check(args.request_id != '' and (not os.getenv('CODEX_REQUEST_ID')
          or args.request_id == os.environ['CODEX_REQUEST_ID']), '请求号冲突')
    request = args.request_id or 'smart-' + key
    queued_only = action != 'send' and not args.send
    expected = os.getenv('CODEX_EXPECTED_VERSION', '')
    check(re.fullmatch(r'[\w.:-]{1,160}',request), '无效请求号')
    with store.connect() as db:
        authorized(db)
        prior = latest(db, key)
        if queued_only:
            args.action = 'smart-' + action
            _, replay = store.queue_request(db, args, prior, lookup=True)
            if replay is not None:
                return replay, None
        old = record(db, key)
        if old:
            check(not queued_only and old['task'].get('requested_version','') == expected, '请求参数或版本不符')
        if action == 'plan':
            task = dict(id=key, goal=args.goal, accept=args.accept, scope=args.scope or [],
                        parallel=True, after=args.after or [], dependencies=[])
            check(args.goal.strip() and args.accept.strip(), '必须提供目标与验收条件')
            for kind, dep in args.dependency or []:
                check(kind in DEPENDENCY_KINDS, '依赖类型无效')
                task['dependencies'].append(dict(kind=kind, id=dep, reason='explicit CLI dependency'))
            related = args.follow or args.reuse
            if related:
                task['related'] = related
            if not old:
                check(not prior, '同名任务已存在')
        else:
            if old:
                check(old['owner'] == actor() and old['input'] == digest([old['task'],actor(),request])
                      and old['task']['source'] == action and old['task'].get('options') ==
                      [args.risk,getattr(args,'reason',None),getattr(args,'base',None)], '任务参数冲突')
                return old, False
            check(prior and prior['state'] == ('planned' if action == 'send' else 'waiting')
                  and prior.get('route','new') in ('new','smart') and not any(prior.get(k) for k in
                  ('thread','directory','recheck','recovered_work','standby','follow','reuse',
                   'hold','rotation','needs_user','dispatch_id','delivery')), '已有绑定或特殊在途任务，须按原流程核对')
            task = dict(prior)
            related = task.get('related')
        task.pop('requested_version', None)
        if expected:
            task['requested_version'] = expected
        task['source'] = action
        task['options'] = [args.risk,getattr(args,'reason',None),getattr(args,'base',None)]
        if args.risk:
            check(task.get('risk') in (None, '', args.risk) or args.risk in ('decision','outside')
                  or task.get('risk') in ('scenario','low') and args.risk=='high',
                  '不得降低原任务风险')
            task['risk'] = args.risk
        if getattr(args,'reason',None):
            task['reason_override'] = args.reason
        base = workspace.git(store.root, 'rev-parse', 'HEAD').strip()
        requested = getattr(args, 'base', None)
        if requested:
            task['requested_base'] = requested
            check(requested in ('HEAD',base), '仅可使用已核实的当前基线')
        check(task.get('base',base) == base, '原计划基线已变化')
        task['base'] = base
        if action == 'plan':
            check(not args.auto_recheck or args.repair_for, '自动接续须明确绑定公共修复目标')
            if args.repair_for:
                from . import cli, coordination
                from .policy import Policy
                cli.common = store.common
                if store.prefix=='agent':
                    cli.policy=Policy
                tasks={t['id']:t for t in current(db)}
                from .route_store import repair_allowed
                for target in args.repair_for:
                    repair_allowed(tasks.get(target))
                task['state']='planned'
                coordination.coordinate(tasks,task,args.repair_for)
                if args.auto_recheck:
                    check(all(not tasks[k].get('smart_id') for k in args.repair_for),
                          '智能单不可用旧通道唤醒，需单独核实原回执')
                    task['repair']['continuation']=dict(coordinator=actor(),pins=dict(task['repair']['targets']))
        if task.get('repair'):
            check(task.get('risk') not in ('decision','outside'), '先核实修复授权')
            task['risk']='high'
        workspace.baseline(store.root,task)
        if old:
            check(old['input'] == digest([task, actor(), request]), '重复请求参数冲突')
            return old, False
        reuse = None
        if action != 'send' and not args.send:
            waiting = action=='plan' and (task.get('after') or task.get('dependencies'))
            if waiting:
                task.pop('base',None)
                for name in task['after'] + [d['id'] for d in task['dependencies'] if d['kind']!='external']:
                    item = latest(db,name)
                    check(item and item['state']!='cancel','依赖不存在或已取消')
            task.update(state='waiting' if waiting else 'planned', route='smart')
        elif task['scope'] and (related or not task.get('requested_base')):
            reuse = reuse_candidate(store, db, task, related)
        if action == 'send' or args.send:
            check(not related or reuse, '复用来源不明确')
            store.dependencies(db,task)
    if queued_only:
        queued = store.queue(task,prior,args)
        if queued.get('replayed'):
            return queued,None
        return dict(queued,next=('activate '+key+' --base HEAD --send' if task['state']=='waiting' else 'send '+key)),None
    return store.reserve(task, request, prior, reuse)


def settle(store,key):
    with store.connect() as db:
        authorized(db)
        previous = record(db,key)
        check(previous and previous['phase']=='revoked', '须先撤权并确认回执')
        check(previous['generation']==store.generation,'路由代际不匹配')
    if previous.get('nonce') and not previous.get('unsent'):
        check(receive(previous), '仍无完整回执，不能释放占用')
    with store.connect(True) as db:
        authorized(db)
        check(previous['generation']==store.generation and record(db,key)==previous, '状态或台账代际已变化')
        hold = latest(db,key)
        check(hold['state']=='blocked' and hold['smart_id']==previous['dispatch_id'], '撤销记录变化')
        return store.save(db,previous,'closed',dict(hold,state='cancel',cancel='撤权后结束，保留工作树'))


def run(store, cmd, argv, stamp):
    seen = set()
    for token in argv:
        name = token.split('=',1)[0]
        if name.startswith('--') and name not in ('--scope','--dependency'):
            check(name not in seen,'同名选项重复')
            seen.add(name)
    args = parser(cmd).parse_args(argv)
    if cmd == 'route-status':
        return status(store, args.id, stamp)
    check(Path.cwd() == store.root, '须从项目主目录操作')
    if cmd == 'route-revoke':
        with delivery(store), lock(store.common / (store.prefix + '-send-' + digest(args.id) + '.lock')):
            if args.settle:
                return summary(settle(store,args.id))
            return summary(store.revoke(args.id))
    check(stamp and 0 <= args.wait <= 300, '未启用或等待秒数不符')
    with store.connect() as db:
        authorized(db)
    with lock(store.common / (store.prefix + '-route-' + digest(args.id) + '.lock')):
        if cmd == 'route-resume':
            with store.connect() as db:
                r = record(db,args.id)
                check(r and r['owner']==actor(), '没有当前负责人可接续的原请求')
                check(r['policy']==stamp==store.policy() and r['generation']==store.generation
                      and r['authority']==authorized(db), '原请求绑定已改变')
            if r.get('nonce') and (r['phase']=='revoked' or time.time()>=r['expires']):
                matched = receive(r)
                return dict(summary(r),next='stop',late_receipt=matched and matched['turn'],expired=time.time()>=r['expires'])
        else:
            r, fresh = plan(store, cmd, args)
            if fresh is None:
                return r
            if not fresh:
                check(r['policy']==stamp==store.policy() and r['generation']==store.generation,
                      '原请求绑定已改变')
                return dict(status(store, r['id'], stamp), duplicate=True)
        if r['phase'] in ('accepted', 'closed'):
            return status(store, r['id'], stamp)
        return summary(drive(store,r,args.wait))


def acceptance(task, common, prefix):
    """The originally authorizing coordinator can run existing acceptance gates.
    Do not impersonate the worker or allow that worker to approve a new revision.
    """
    store = Store(common, prefix, lambda:policy(common,prefix))
    with store.connect() as db:
        r = record(db, task['id'])
        if r:
            store.validate(db,r)
        check(r and r['phase'] == 'accepted' and r['policy'] == store.policy()
              and r['generation'] == store.generation and r['owner'] == actor()
              and r['last'] <= int(time.time()) < r['expires']
              and r['authority'] == authorized(db) and latest(db,r['id']) == task
              and r['proof'] == task['smart_proof'] and r['dependencies'] == store.dependencies(db,r['task']),
              '验收身份、复核结果或依赖已变化')
        for dep in r['dependencies']:
            upstream = latest(db, dep)
            if upstream['scope']:
                workspace.integrated(store,upstream)
    unchanged_contract(r['task'],task)
    check_diff(store, r)
    root = store.root
    if workspace.git(root,'rev-parse','HEAD').strip() == r['task']['base']:
        if not r['paths'] or not workspace.git(root,'status','--porcelain','--untracked-files=all','--',*r['task']['scope']):
            return
    workspace.integrated(store,r,working=True)


def unchanged_contract(original,task):
    for field in ('id','goal','accept','scope','base','risk','after','dependencies','related',
                  'behind','reason_override','repair','repair_base','recheck','options','source',
                  'requested_base','parallel'):
        check(task.get(field) == original.get(field),'验收目标、风险或授权已变化')


def save_acceptance(db, task, common, prefix):
    previous = latest(db,task['id'])
    acceptance(previous,common,prefix)
    unchanged_contract(record(db,task['id'])['task'],task)
    check(task['state'] in ('review','blocked','done') and previous['state'] in ('review','blocked'),
          '智能单不得复用旧验收修改状态')
    for field in ('id','goal','accept','scope','smart_id','smart_proof','dispatch_id','thread','directory',
                  'base','head','paths','branch','turn_id','independent_review','local_review','delivery','review'):
        check(task.get(field) == previous.get(field), '验收绑定变化')
    if task['state'] == 'done' and task['scope']:
        workspace.integrated(Store(common,prefix,None),task,working=True)
    db.execute('UPDATE smart_routes SET editing=1 WHERE id=?',(task['id'],))
    db.execute('INSERT INTO events(id,data) VALUES(?,?)',(task['id'],dump(task)))
    db.execute('UPDATE smart_routes SET editing=0 WHERE id=?',(task['id'],))


def intercept(argv, prefix='agent'):
    if not argv:
        return False
    cmd = argv[0]
    if not (cmd in COMMANDS + PROJECT + ('send','handoff') or cmd in ('plan','activate','bind','prompt')):
        return False
    if not os.path.lexists(ACTIVE) and cmd not in COMMANDS:
        return False
    try:
        common = Path(workspace.git(Path.cwd(),'rev-parse','--path-format=absolute','--git-common-dir').strip())
        ledger = common / (prefix + '-dispatch.sqlite3')
        if not ledger.is_file():
            if cmd == 'route-status':
                print(dump(dict(enabled=False, reason='请先初始化项目')))
                return True
            check(cmd not in COMMANDS, '缺少项目台账')
            return False
        store = Store(common, prefix, lambda: policy(common,prefix))
        if cmd in PROJECT:
            ids = [v for v in argv[1:] if v != '--resume']
            with store.connect() as db:
                if not ids or not record(db,ids[0]):
                    return False
            policy(common,prefix)
            os.environ['SUPER_CODEX_CORE']='python'
            return False
        if cmd == 'route-revoke':
            # Stop a former route even after smart enrollment was withdrawn.
            # A frozen or replaced writer ledger still cannot be modified.
            stamp = ''
            _, revision = runtime.verified_pilot(common, prefix)
            def verify():
                check(runtime.verified_pilot(common, prefix)[1] == revision, '撤回期间台账或策略变化')
        else:
            stamp = selected(common, prefix, diagnostic=cmd == 'route-status')
            def verify():
                check(policy(common, prefix) == stamp, '操作期间台账或策略变化')
        store.write_guard = verify
        if not stamp and cmd not in COMMANDS:
            return False
        if cmd == 'handoff':
            os.environ['SUPER_CODEX_CORE']='python'
            return False
        if cmd in ('send','activate','bind','prompt') and len(argv)>1 and prefix=='mobile':
            with store.connect() as db:
                prior = latest(db,argv[1])
                legacy = json.loads(ACTIVE.read_bytes())['projects'][identity(common)].get('legacy',[])
                if prior and not prior.get('smart_id') and digest(prior['id']) in legacy:
                    return False
        if cmd in ('bind','prompt'):
            raise ValueError('已启用智能路由，禁止外部绑定绕过独立复核。未绑定的计划用 send ID')
        result = run(store, cmd, argv[1:], stamp)
        print(dump(result))
        if (result.get('expired') or result.get('phase') in ('hold','waiting','revoked','closed')) and cmd not in ('route-status','route-revoke'):
            raise SystemExit(2)
        return True
    except Exception as exc:
        message = str(exc) if type(exc) is ValueError else type(exc).__name__
        raise SystemExit('智能路由已停，先查 route-status，禁止重发。' + message) from None
