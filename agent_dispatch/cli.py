"""Local Git worktree dispatch ledger."""
import shlex
import hashlib
import base64
import argparse
from contextlib import closing, contextmanager, nullcontext, redirect_stdout
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
import tempfile
import uuid
from io import StringIO

sys.dont_write_bytecode = True
from . import desktop as codex_desktop
from .policy import Policy
from . import requests, reviewer, board, runtime, coordination, repair_base, state_model, notifications


def entry():
    path = Path(policy.entry)
    return shlex.quote(str(path if path.is_absolute() else common.parent / path))


def control_default():
    return dict(current=policy.initial, retired=list(policy.retired), pending=None)


def control(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='coordinator'").fetchone():
        row = db.execute('SELECT data FROM coordinator WHERE id=1').fetchone()
        if row:
            return json.loads(row[0])
    return control_default()


def authority(ledger):
    if not ledger.exists():
        return control_default()
    with sqlite3.connect(ledger.as_uri() + '?mode=ro', uri=True) as db:
        return control(db)


def coordinator(state):
    require(os.environ.get('CODEX_THREAD_ID') == state['current'] and Path.cwd() == common.parent,
            '当前会话不是主目录总指挥')
    require(state['pending'] is None, '交接中，暂停派单，勿重复创建')


def notice(state):
    if os.environ.get('CODEX_THREAD_ID') != state['current']:
        return
    if state['pending']:
        return '交接中，勿重复创建 ' + state['pending']
    count = codex_desktop.compactions(state['current'], common.parent)
    if count is None:
        return '压缩次数未知，不猜测'
    return f'本聊天压缩 {count} 次' + ('，交接优先，最近安全节点运行 handoff reserve' if count >= 2 else '')


@contextmanager
def preflight_read(db):
    """Release an unmodified writer and reject changes while waiting on I/O."""
    require(db.in_transaction and not db.total_changes, '已有未提交改动，停止外部核查')
    path = common / (policy.prefix+'-dispatch.sqlite3')
    def snapshot():
        st = path.lstat()
        pin = common / (policy.prefix+'-pilot.json')
        raw = pin.read_bytes() if os.path.lexists(pin) else None
        require(not pin.is_symlink() and not path.is_symlink(), '台账或试点路径异常')
        return st.st_dev, st.st_ino, db.execute('pragma data_version').fetchone(), control(db), raw
    before = snapshot()
    db.commit()
    yield
    try:
        db.execute('BEGIN IMMEDIATE')
    except sqlite3.OperationalError as exc:
        if 'locked' in str(exc):
            raise SystemExit('资源等待，核查后写锁忙，未执行') from None
        raise
    require(before == snapshot(), '等待期间台账、版本或权限已改变，请重新核对')


def handoff(db, args):
    state = control(db)
    actor = os.environ.get('CODEX_THREAD_ID')
    require(Path.cwd() == common.parent, '请在主目录交接')
    if args.step == 'accept':
        if actor == state['current'] and not state['pending']:
            return dict(state, create=False)
        require(actor == state['pending'] and actor and actor != 'creating', '非指定接班会话')
        with preflight_read(db):
            codex_desktop.main_thread(actor, common.parent)
        state['retired'].append(state['current'])
        state.update(current=actor, pending=None)
    else:
        require(actor == state['current'], '当前会话不是总指挥')
        if args.step == 'reserve':
            if state['pending']:
                return dict(state, create=False)
            state['pending'] = 'creating'
        else:
            key = args.thread
            require(key and state['pending'] in ('creating', key), '先预留交接，禁止更换已指定的接班人')
            target(key)
            require(re.fullmatch('[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', key), '接班 ID 无效')
            require(not any(t.get('thread') == key for t in latest_tasks(db).values()), '执行会话不能接班')
            with preflight_read(db):
                codex_desktop.main_thread(key, common.parent)
            state['pending'] = key
    db.execute('CREATE TABLE IF NOT EXISTS coordinator (id INTEGER PRIMARY KEY, data TEXT)')
    db.execute('INSERT OR REPLACE INTO coordinator VALUES (1,?)', (json.dumps(state),))
    return dict(state, create=args.step == 'reserve')


def target(thread):
    require(thread and thread.casefold() not in protected, '不能绑定总指挥')


def git(*args, cwd='.'):
    return subprocess.check_output(['git', *args], cwd=cwd).decode().rstrip('\n')


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def overlaps(a, b):
    return any(x == y or x in y.parents or y in x.parents
               for x in (Path(s.casefold()) for s in a)
               for y in (Path(s.casefold()) for s in b))


def commit(revision):
    return git('rev-parse', '--verify', '--end-of-options', revision + '^{commit}')


def require_ancestor(ancestor, base, message):
    result = subprocess.run(['git', 'merge-base', '--is-ancestor', ancestor, base])
    require(result.returncode == 0, message)


def reserve(task, revision, active):
    task.update(state='planned', base=commit(revision))


def category(paths):
    return policy.category(paths)


def topics(text):
    text = re.sub('用户要求|功能开发|优化调整|修复问题|继续优化|界面优化', ' ', text)
    words = re.findall(r'[a-z0-9]{3,}|[一-龥]+', text.casefold())
    terms = {word[i:i+n] for word in words if not word.isascii()
             for n in (2, 3, 4) for i in range(len(word)-n+1)}
    return (terms | {w for w in words if w.isascii()}) - {
        '优化', '全局', '调整', '功能', '开发', '修复', '用户', '更新', '新增', '修改', '继续',
        '记录', '页面', '界面', '显示', '布局', '支持', '问题', '增加', '当前', '实现',
        '设计', '原型', '效果', '细节', '测试', '完成', '操作', '数据', 'app', 'test'} - policy.ignored_terms


def modules(paths):
    # Match companion files and directories, not arbitrary substrings of a path.
    result = set()
    for path in paths:
        p = Path(path)
        for part in (*p.parts[1:-1], p.stem):
            name = part.casefold().replace('-', '_').removeprefix('test_').removesuffix('_test')
            if name not in ('lib', 'test', 'tools', 'assets', 'design', 'docs', 'index', 'app', 'main',
                            'common', 'shared', 'utils', 'widget', 'widgets', 'models', 'src', 'data'):
                result.add(name)
    return result


_candidate_scores = {}


def evidence(task, scope, goal):
    if id(task) in _candidate_scores:
        info = _candidate_scores[id(task)]
        return dict(info, risks=list(info['risks']))
    def relevant(p):
        return Path(p).name.lower() not in policy.public_names and not p.startswith(policy.public_dirs)
    provisional = task['state'] in ('running', 'blocked') and not task.get('paths')
    paths = task['scope'] if provisional else task.get('paths') or []
    useful = [p for p in paths if relevant(p)]
    requested = [p for p in scope if relevant(p)]
    hits = sorted(set(useful) & set(requested))
    if provisional:
        hits = [p for p in hits if Path(p).suffix]
    shared = modules(useful) & modules(requested)
    terms = topics(goal) & topics(task['goal'] + ' ' + task['id'])
    related = any('/' in p and overlaps([p], useful) for p in requested)
    risks = []
    if category(paths or task['scope']) != category(scope):
        risks.append('跨类型')
    broad = len(useful) >= 8 and len(hits) <= 1
    if not ((hits and not broad) or (terms and (shared or related))
            or (provisional and terms and set(useful) & set(requested) - {'tools', 'lib', 'test', 'design', 'assets'})):
        risks.append('缺少文件与主题关联')
    if len(hits) == 1 and not terms:
        risks.append('仅单文件重叠，主题未确认')
    if not requested:
        risks.append('仅公共资源')
    score = ((4 if broad else 10) * min(len(hits), 3) + 5 * min(len(shared), 2)
             + min(len(terms), 6) + 3 * any(len(x) >= 3 for x in terms) + bool(terms and related))
    if not (hits or shared or related) and not any(len(x) > 2 for x in terms) and len(terms) < 2:
        score = 0
    return dict(provisional=provisional, files=hits[:5], modules=sorted(shared)[:5],
                topics=sorted(terms, key=lambda x: (-len(x), x))[:6],
                risks=risks, score=score)


def best_match(tasks, owner, scope, goal):
    history = [t for t in tasks.values() if t.get('thread') == owner['thread']
               and t.get('directory') == owner['directory'] and t['scope']
               and branch(t) == branch(owner) and t['state'] != 'cancel']
    choices = [(evidence(t, scope, goal), t) for t in reversed(history)]
    def rank(pair):
        info, _ = pair
        return not info['risks'], bool(info['score']) and not info['provisional'], info['score']
    info, best = max(choices, key=rank)
    info.update(matched=best['id'], kind=category(best.get('paths') or best['scope']), count=len(history))
    return info


def successor(tasks, owner, scope, goal):
    """A completed handover supersedes the old author only for matching work."""
    for item in tasks.values():
        source = tasks.get(item.get('rotation', {}).get('source'))
        if (not item.get("fork_failure") and source and source.get('thread') == owner.get('thread') and item.get('thread')
                and item['state'] != 'cancel' and not evidence(item,scope,goal)['risks']):
            owner = item
    return owner


def match(tasks, owner, scope, goal):
    info = best_match(tasks, owner, scope, goal)
    if info['risks']:
        return info
    # Compare independent bindings, not the number of past jobs on one thread.
    seen = {owner['thread']}
    for other in reversed(tasks.values()):
        thread = other.get('thread')
        if not thread or thread in seen or not other['scope'] or other['state'] == 'cancel':
            continue
        seen.add(thread)
        if successor(tasks,other,scope,goal)['thread'] != thread:
            continue
        rival = best_match(tasks, other, scope, goal)
        if not rival['risks'] and rival['score'] == info['score']:
            if other['state'] == 'done':
                try:
                    reconcile(tasks, other)
                    if drift(other['directory'], scope) and not drift(owner['directory'], scope):
                        continue
                except (OSError, subprocess.CalledProcessError, SystemExit, KeyError):
                    continue
            info['risks'].append('多个会话同分，需确认功能归属')
            break
    return info


def reuse_head(t):
    return t.get('sync_head') or t['head']


def drift(root, scope, limit=5):
    # Include untracked main files. Compare actual requested content, not commit age.
    def files_at(directory):
        names = subprocess.check_output(['git', '--literal-pathspecs', 'ls-files', '-z', '--cached',
                                         '--others', '--exclude-standard', '--', *scope], cwd=directory)
        return set(os.fsdecode(names).split('\0')) - {''}
    changes = []
    for name in sorted(files_at(root) | files_at(common.parent)):
        a, b = Path(root, name), common.parent / name
        if a.is_symlink() or b.is_symlink() or a.is_file() != b.is_file() or (
                a.is_file() and ((a.stat().st_mode ^ b.stat().st_mode) & 0o100 or a.stat().st_size != b.stat().st_size or a.read_bytes() != b.read_bytes())):
            changes.append(name)
            if len(changes) == limit:
                break
    return changes


def observation(owner, packet):
    """Select exactly one local desktop row. Never store the surrounding list."""
    try:
        rows = packet.get('threads', [packet])
        matches = [row for row in rows if row.get('id') == owner['thread']]
        require(len(matches) == 1, '桌面观察未唯一匹配目标')
        row = matches[0]
        stamp = packet['observed_at']
        flags = row.get('activeFlags', [])
        require(row['kind'] == 'codex' and row['hostId'] == 'local'
                and Path(row['cwd']).resolve(strict=True) == Path(owner['directory'])
                and isinstance(flags, list)
                and 0 <= time.time() - stamp <= 30, '桌面观察过期或身份、目录不匹配')
        if flags or row['status'] == 'active':
            return 'busy'
        return 'idle' if row['status'] == 'idle' else 'unknown'
    except (KeyError, ValueError, TypeError, AttributeError, OSError):
        raise SystemExit('缺少完整的桌面观察')


def checked_input():
    try:
        packet = json.load(sys.stdin)
        require(isinstance(packet, dict), '需要桌面观察对象')
        return packet
    except ValueError:
        raise SystemExit('桌面观察必须是 JSON')


def native_request(ledger, task, status, packet, verify):
    key = task['id']
    require(status['status'] == 'notLoaded' and status['native_safe'] and status['turn_id'],
            '服务未确认上轮完成或有待处理请求')
    require(observation(task, packet) == 'idle', '未确认桌面空闲')
    expires = packet['observed_at'] + 30
    token = task['dispatch_id']
    prepared = dict(task, delivery='prepared')
    prepared.pop('reason', None)
    count = guard_worker(prepared)
    text = message(prepared)
    if not transition(ledger, task, task['delivery'], 'prepared', verify, native_token=token, prepared_count=count,
                      idle_turn=status['turn_id'], expires_at=expires, reason='等待原生回执'):
        return dict(id=key, skipped=True)
    return dict(id=key, delivery='prepared', expires_at=expires, token=token,
                request=dict(tool='send_message_to_thread',
                             arguments=dict(threadId=task['thread'], hostId='local', prompt=text)),
                receipt=f'python3 {entry()} receipt {key} {token}')


def known_turn(db, task, turn):
    # Use history as it stood at reservation, not later observations. A subsequent
    # assignment may legitimately record this very receipt as its idle_turn.
    reserved = False
    fingerprint = codex_desktop.turn_fingerprint(turn)
    for (data,) in db.execute('SELECT data FROM events ORDER BY rowid'):
        event = json.loads(data)
        if event.get('thread') != task['thread']:
            continue
        rescue = event.get('rescue') or {}
        if not reserved and turn in (event.get('idle_turn'), event.get('routed_turn')):
            return True
        # A previous assignment can also receive its acknowledgement late.
        if event['id'] != task['id'] or not reserved:
            if fingerprint in event.get('native_seen', ()):
                return True
            if turn in (event.get('native_turn'), event.get('turn_id'), rescue.get('failed'), rescue.get('turn_id')):
                return True
            if turn == (event.get('recheck') or {}).get('turn'):
                return True
        if event['id'] == task['id']:
            if task.get('rescue', {}).get('state') == 'sending':
                reserved |= rescue.get('token') == task['rescue']['token']
            elif task.get('recheck', {}).get('state') == 'unknown':
                reserved |= event.get('recheck') == task['recheck']
            elif task.get('native_token'):
                reserved |= event.get('native_token') == task['native_token']
            else:
                reserved |= (event.get('delivery') == 'sending'
                             and task['dispatch_id'] == event.get('dispatch_id'))
    return not reserved


def native_result(db, task, args):
    require(task and args.token and args.token == task.get('native_token') == task.get('dispatch_id'),
            '原生回执不匹配')
    seen = set()
    result, turn = codex_desktop.native_outcome(args.reply, task['thread'], task.get('idle_turn'), seen)
    if turn and turn != task.get('native_turn') and known_turn(db, task, turn):
        result, turn = 'unknown', None
    # Evidence intake depends only on reservation identity. State determines
    # whether the verdict can change, never whether we remember a seen turn.
    prior = task.get('native_result')
    # A receipt received while paused is evidence, not permission to send
    # again. Freeze this reservation as ambiguous in either arrival order.
    # Older versions kept only fingerprints during this interval.
    suspended = (task['state'] == 'blocked' and task.get('delivery') == 'prepared')
    ambiguous = not prior and (suspended or task.get('native_seen'))
    changed = bool(ambiguous and not task.get('paused_receipt'))
    if changed:
        task['paused_receipt'] = True
    if task.get('paused_receipt'):
        result, turn = 'unknown', None
    claimed = task.get('delivery') == 'claimed'
    open_receipt = (not prior and task['state'] != 'cancel' and
                    (claimed or (task['state'] == 'running' and task.get('delivery') == 'prepared')))
    confirmed = turn if open_receipt else task.get('native_turn')
    if confirmed:
        seen.discard(codex_desktop.turn_fingerprint(confirmed))
    if seen.difference(task.get('native_seen', ())):
        task['native_seen'] = sorted(seen.union(task.get('native_seen', ())))
        changed = True
    if changed and not open_receipt:
        # Retain evidence even if the transition below is rejected.
        save(db, task)
        db.commit()
    if prior:
        require((prior, task.get('native_turn')) == (result, turn), '回执已登记，禁止改写')
        return
    require(open_receipt, '任务不在执行中，投递已失效')
    task['native_result'] = result
    if turn:
        task['native_turn'] = turn
    if claimed:
        return True
    task['delivery'] = {'accepted': 'sent', 'unknown': 'uncertain', 'failed': 'failed'}[result]
    task['reason'] = {'accepted': '原生工具确认接收，等待认领', 'unknown': '结果不明，核对原线程，禁止重发',
                      'failed': '原生明确失败，核实后撤回'}[result]
    return True


def confirm_native(db, task, args, observed):
    """One final read-only desktop check before consuming a single-use send reservation."""
    require(task and task['state'] == 'running' and task.get('delivery') == 'prepared'
            and args.token == task.get('native_token') and not task.get('confirmed')
            and not task.get('native_seen') and not task.get('paused_receipt')
            and time.time() <= task.get('expires_at', 0), '预留失效或已确认，禁止重发')
    with preflight_read(db), codex_desktop.checked(task) as (_, status):
        require(status['native_safe'] and status['turn_id'] == task['idle_turn']
                and observation(task, observed) == 'idle', '桌面状态变化，禁止发送')
    clean_start(task)
    if task.get('route_check') and not task.get('recovered_work'):
        require(not drift(task['directory'], task['scope']), '派发前主目录变化')
    if task.get('rotation'):
        check_rotation(db, task,latest_tasks(db))
    require(time.time() <= task['expires_at'], '桌面观察过期')
    require(guard_worker(task)==task.get('prepared_count',0),'压缩次数变化，禁止投递')
    runtime.guard(common, policy.prefix, 'confirm-native')
    task['confirmed'] = True
    save(db, task)
    print(json.dumps(dict(threadId=task['thread'], expires_at=task['expires_at'])))


def availability(owner, tasks, observed=None, proof=None):
    """A live assignment owns the whole thread, never the paths in its scope."""
    for item in tasks.values():
        if item['state'] in ('done', 'cancel'):
            continue
        if item.get('thread') == owner['thread'] or item.get('directory') == owner['directory']:
            return 'busy'
        if reserved(item) and tasks[item['reuse']]['thread'] == owner['thread']:
            return 'busy'
    try:
        with codex_desktop.checked(owner) as (_, status):
            if status['busy']:
                return 'busy'
            state = observation(owner, observed) if observed is not None else None
            if state == 'busy':
                return 'busy'
            if not status['turn_id']:
                return 'unknown'
            if proof is not None:
                proof['routed_turn'] = status['turn_id']
            if ((state is None and status['idle'])
                    or (state == 'idle' and status['native_safe'])):
                return 'idle'
    except Exception:
        pass
    return 'unknown'


def worker_count(owner):
    count = codex_desktop.worker_compactions(owner)
    require(count is not None, '执行会话压缩次数未知，核对日志身份、目录和分叉边界，禁止派发')
    return count


def guard_worker(task):
    """Only a new assignment is gated. Existing work, recovery and supplements continue."""
    if not task['scope']:
        return 0
    count = worker_count(task)
    if task.get('route') == 'rollover':
        require(count == 0, '接班会话状态变化，停止首次派发')
    if task.get('route') == 'fork':
        parent = dict(thread=task['parent'], directory=task['parent_directory'])
        count = max(count, worker_count(parent))
    require(count < 2, '执行会话已压缩至少两次，停止派发，需换班')
    return count


def reviewed_tests(tasks, task):
    """Pin an explicit test-only repair to its still-blocked reviewed source."""
    pin = task['reviewed_tests']
    source = tasks[task['related']]
    require(task.get('fork_failure') and source['state']=='blocked' and source.get('delivery')=='claimed'
            and source.get('review_revision') and pin == test_pin(source)
            and source.get('dispatch_id') and source['thread'] != os.environ.get('CODEX_THREAD_ID'),
            '测试来源绑定或核对版本变化')
    checked_binding(source)
    result = {}
    for name in task['scope']:
        path = Path(name)
        require(name in source['paths'] and path.parts[0] in ('test','tests','integration_test')
                and path.suffix and not any(c in name for c in '*?[]') and name not in result,
                '公共修复只允许逐个指定来源已核对的测试文件')
        stamp = version(source['head'],name)
        require(stamp and stamp == file_version(common.parent,name) == file_version(source['directory'],name),
                '来源测试内容或模式变化 '+name)
        result[name] = stamp
    return result


def test_pin(source):
    return {k:source.get(k) for k in ('id','thread','directory','dispatch_id','base','head','review_revision')}


def main_inventory(tasks, task):
    """Only accepted, byte-identical changes may enter the next worker's snapshot."""
    def read(*args):
        return git(*args, cwd=common.parent)
    main = read('rev-parse', 'HEAD')
    require(not read('ls-files','-u'), '主目录存在冲突')
    paths = set(read('diff','--no-renames','--name-only','-z','HEAD','--').split('\0'))
    paths.update(read('ls-files','--others','--exclude-standard','-z').split('\0'))
    paths.discard('')
    versions = {}
    for item in tasks.values():
        if item['state'] != 'done' or not item.get('event_id') or not item.get('head'):
            continue
        for name in item.get('paths', []):
            if name in paths:
                versions.setdefault(name, {})[(item['event_id'], 0)] = item['head']
        if item.get('sync_head'):
            for name, through in item.get('sync_events', {}).items():
                if name in paths:
                    versions.setdefault(name, {})[(through, 1)] = item['sync_head']
    known = {name: history[max(history)] for name, history in versions.items()}
    accepted = {}
    for head in sorted(set(known.values())):
        names = [n for n,h in known.items() if h==head]
        for row in read('--literal-pathspecs','ls-tree','-z',head,'--',*names).split('\0')[:-1]:
            record, name = row.split('\t',1)
            mode,kind,blob = record.split()
            src = common.parent/name
            if (kind=='blob' and mode in ('100644','100755') and src.is_file() and src.resolve()==src
                    and file_version(common.parent,name)==(mode,blob)):
                accepted[name] = (mode,blob)
    if task.get('reviewed_tests'):
        for name, stamp in reviewed_tests(tasks,task).items():
            if name in paths:
                accepted[name] = stamp
            else:
                require(version(main,name)==stamp, '测试文件未纳入主线或存在忽略规则')
    ignored = paths-set(accepted)
    for name in sorted(ignored):
        require(not overlaps([name], task['scope']), '换班范围存在未核实改动 '+name)
    return main, accepted, len(ignored)


def fresh_base(tasks, task):
    main, accepted, excluded = main_inventory(tasks, task)
    base = main
    if accepted:
        with tempfile.TemporaryDirectory() as folder:
            env = dict(os.environ,GIT_INDEX_FILE=str(Path(folder,'index')))
            def stage(*args, data=None):
                return subprocess.check_output(['git',*args],env=env,input=data).decode().strip()
            stage('read-tree',main)
            entries = ''.join(f'{mode} {blob}\t{name}\0' for name,(mode,blob) in sorted(accepted.items()))
            stage('update-index','-z','--index-info',data=os.fsencode(entries))
            tree = stage('write-tree')
            base = stage('commit-tree',tree,'-p',main,'-m','Verified worker baseline for '+task['id'])
        require((main,accepted,excluded)==main_inventory(tasks,task), '换班期间主目录变化')
    return base, main, excluded, len(accepted)


def reserve_rotation(task, tasks, owner, count, active, revision=None, *, fallback=False):
    target(owner['thread'])
    require((count>=2 or fallback) and task['scope'], '未达到换班条件')
    require(Path(owner['directory'],'.git').is_file() and
            Path(owner['directory'],git('rev-parse','--git-common-dir',cwd=owner['directory'])).resolve()==common
            and git('branch','--show-current',cwd=owner['directory'])==branch(owner),'换班来源工作树或分支不符')
    with delivery_lock(task['id'],nested=False):
        base, main, excluded, total = fresh_base(tasks,task)
        if revision and (not owner.get('head') or commit(revision) != reuse_head(owner)):
            require_ancestor(commit(revision), base, '换班基线未包含指定版本')
        token = str(uuid.uuid4())
        name = 'codex/' + task['id']
        # A fork can cross the threshold after its branch was already created.
        if git('branch', '--list', name):
            name += '-rollover-' + token[:8]
        for field in ('reuse','routed_turn','follow','standby','wait_pid','expires','parent','parent_directory',
                      'ticket','existing_trees','issued','worker_count','hold'):
            task.pop(field,None)
        task.update(route='rollover',branch=name,related=owner['id'],
                    environment=dict(type='worktree'),route_check=True,
                    rotation=dict(source=owner['id'],count=count,main=main,accepted=total,excluded=excluded,
                                  phase='reserved',token=token,issued=int(time.time()),
                                  existing=[s[9:] for s in git('worktree','list','--porcelain','-z').split('\0')
                                            if s.startswith('worktree ')]))
        # A completed prerequisite can include build inputs which were not
        # edited by that task. Keep its complete committed tree, but only when
        # the current scope and every accepted overlay match byte for byte.
        original = task.get('base')
        if fallback and original and original != main:
            dep = next((tasks[k] for k in task.get('after', [])
                        if tasks[k].get('state')=='done' and tasks[k].get('head')==original
                        and tasks[k].get('event_id') and tasks[k].get('paths')), None)
            if dep:
                require_ancestor(main,original,'原计划依赖未包含当前主线')
                current, accepted, _ = main_inventory(tasks,task)
                require(main==current and all(version(original,n)==v for n,v in accepted.items()),
                        '原计划依赖未包含最新验收版本')
                require(not subprocess.run(['git','--literal-pathspecs','diff','--quiet','--no-ext-diff',
                                            original,base,'--',*task['scope'],*dep['paths']]).returncode,
                        '原计划依赖与范围版本不一致')
                task['rotation']['verified_dependency'] = dict(id=dep['id'],head=original,
                    event=dep['event_id'],inventory=digest(accepted))
                base = original
        activate(task,tasks,active,base)
        git('update-ref','refs/agent-rollover/'+task['rotation']['token'],base,'')
    return task


def check_rotation(db, task,tasks):
    if failure := task.get('fork_failure'):
        owner = tasks[failure['source']]
        try:
            with preflight_read(db), codex_desktop.connect() as call:
                children = codex_desktop.fork_children(call, owner['thread'], failure['issued'])
        except Exception as exc:
            raise SystemExit('无法复核原分叉，暂停') from exc
        require(not children, '原分叉出现迟到子会话，暂停')
    pin = task['rotation'].get('verified_dependency')
    if pin:
        dep = tasks.get(pin['id'], {})
        require(dep.get('state')=='done' and dep.get('head')==pin['head']
                and dep.get('event_id')==pin['event'] and dependency_present(dep,task['base']),
                '接续依赖版本变化')
    main,accepted,_ = main_inventory(tasks,task)
    require(main==task['rotation']['main'], '换班后主线变化，停止派发')
    if pin and pin.get('inventory'):
        require(pin['head']==task['base'] and pin['inventory']==digest(accepted),
                '原计划依赖或验收版本变化')
        return
    names = set(git('diff','--name-only','--no-renames','-z',main,task['base'],'--',cwd=common.parent).split('\0')[:-1])
    require(names==set(accepted), '已验收文件集合变化，停止派发')
    if names:
        actual = {}
        for row in git('--literal-pathspecs','ls-tree','-z',task['base'],'--',*names,cwd=common.parent).split('\0')[:-1]:
            record,name = row.split('\t',1)
            mode,_,blob = record.split()
            actual[name] = (mode,blob)
        require(actual==accepted, '换班文件版本变化，停止派发')


def convert_rotation(db, task, tasks):
    require((task['state']=='running' and task.get('delivery') in ('pending','native'))
            or (task['state']=='planned' and task.get('route')=='fork'),
            '已投递或结果不明，禁止换班重发')
    owner = tasks[task.get('related') or task['reuse']]
    fresh = {k:task[k] for k in ('id','goal','scope','accept','after','behind','dependencies','parallel','reason_override','repair','risk','failed_rounds','assurance') if k in task}
    reserve_rotation(fresh,tasks,owner,worker_count(owner),[])
    save(db,fresh)
    return fresh


def unbound_work(task):
    if task.get('state') != 'planned' or task.get('thread') or not task.get('scope'):
        return None
    ref = 'refs/heads/' + branch(task)
    rows = git('worktree', 'list', '--porcelain', '-z', cwd=common.parent).split('\0\0')
    for row in rows:
        fields = dict(part.split(' ', 1) for part in row.split('\0') if ' ' in part)
        if fields.get('branch') == ref:
            committed = fields['HEAD'] != task['base']
            action = ('核实原会话后 recover-binding' if committed and task.get('route') == 'rollover'
                      else '核实原会话和预留状态')
            return dict(status='unbound_worktree', directory=fields['worktree'], head=fields['HEAD'],
                        committed=committed, next=action + '，禁止重复创建或开发')


def recover_binding(db, task, tasks, args):
    """Pin existing work without pretending a send, claim or review happened."""
    require(task and task.get('route') == 'rollover' and task.get('state') == 'planned'
            and task['rotation']['phase'] == 'reserved' and not task.get('fork_failure')
            and not any(k in task for k in ('thread','delivery','dispatch_id','directory')),
            '只可接续尚未发出创建许可的独立预留')
    found = unbound_work(task)
    require(found and found['committed'] and found['head'] == args.head
            and found['directory'] == str(args.directory.resolve()), '工作树或提交不符')
    require(args.evidence.strip() and args.ticket == task['rotation']['token'], '需要原预留凭据和核实依据')
    original = task['scope']
    require(all(Path(x).parts and not Path(x).is_absolute() and '..' not in Path(x).parts
                and '.git' not in Path(x).parts and str(Path(x)) == x and not x.startswith(('-',':')) for x in args.include), '范围无效')
    task['scope'] = sorted(set(original + args.include))
    task['recovered_work'] = dict(head=args.head, original_scope=original, evidence=args.evidence)
    root = found['directory']
    target(args.thread)
    require(root not in task['rotation']['existing'] and root != str(common.parent)
            and not any(t.get('thread') == args.thread or t.get('directory') == root for t in tasks.values()),
            '工作树或会话已占用')
    task.update(thread=args.thread, directory=root)
    guard_worker(task)
    with preflight_read(db), codex_desktop.checked(task) as (_, status):
        require(status['bindable'] and not status['parent'] and status['created'] >= task['rotation']['issued']
                and status['last_turn'] == 'completed' and status['turn_id'], '原会话未就绪')
        task['routed_turn'] = status['turn_id']
    check_rotation(db, task, tasks)
    dependency_gate(task, tasks)
    paths = transitions(task['base'], args.head)
    require(paths and all(any(x == name or Path(x) in Path(name).parents for x in task['scope'])
                          for name in paths), '提交超出任务范围')
    task.update(state='running', dispatch_id=str(uuid.uuid4()), delivery='pending')
    clean_start(task)
    task['rotation']['phase'] = 'bound'
    for field in ('token','existing'):
        task['rotation'].pop(field, None)
    save(db, task)
    print(json.dumps(dict(id=task['id'], delivery='pending', head=args.head, next='send')))


def rotation_step(db, task, tasks, args):
    """Exactly one creation permit. An unconfirmed call is never replayed."""
    if task and task.get('route') in ('reuse','fork'):
        task = convert_rotation(db, task, tasks)
    require(task and task.get('route')=='rollover', '没有换班预留')
    r = task['rotation']
    out = dict(id=task['id'],route='rollover',phase=r['phase'],create=False)
    if args.action=='arrive':
        who = os.environ.get('CODEX_THREAD_ID')
        target(who)
        require(task['state']=='planned' and r['phase']=='creating' and args.ticket==r['token'],
                '预留失效或已登记')
        root = Path.cwd()
        require(str(root) not in r['existing'] and root!=common.parent and (root/'.git').is_file()
                and not any(t.get('thread')==who or t.get('directory')==str(root) for t in tasks.values()),
                '需要全新会话和独立工作树')
        require(git('rev-parse','--show-toplevel')==str(root) and not git('branch','--show-current')
                and git('rev-parse','HEAD')==r['main'], '需要预留的独立 detached 工作树')
        incoming = dict(task,thread=who,directory=str(root))
        require(worker_count(incoming)==0, '新会话日志不符')
        with preflight_read(db), codex_desktop.checked(incoming) as (_,status):
            require(not status['parent'] and status['created']>=r['issued'], '会话来源或时间不符')
        r.update(phase='arrived',thread=who,directory=str(root))
        save(db,task)
        print('已登记，结束本轮，等待原生派单。')
        return
    if args.retry:
        require(r['phase']=='creating' and task['state']=='planned' and args.retry[0]==r['token']
                and args.retry[1].strip(), '仅可在确认未创建后重置原预留')
        r.update(phase='reserved',token=str(uuid.uuid4()),retry=args.retry[1][:140])
        save(db,task)
        out.update(phase='reserved')
    elif task['state']=='running':
        out.update(phase='bound',thread=task['thread'],delivery=task['delivery'])
    elif task['state']!='planned':
        out.update(phase=task['state'])
    elif r['phase']=='reserved' and args.create:
        require(not unbound_work(task), '发现未绑定工作树，先核实 recover-binding，禁止重复创建')
        check_rotation(db, task,tasks)
        name = git('branch','--show-current')
        require(name and git('rev-parse','refs/heads/'+name)==r['main'],'主目录分支不符')
        r.update(phase='creating',issued=int(time.time()))
        save(db,task)
        out.update(phase='creating',create=True,branch=name,
                   prompt=f"换班预登记。仅在新独立工作树执行 python3 {entry()} arrive {task['id']} {r['token']}。"
                          "禁止开发、改分支、派发或接续其他任务，无论成功与否立即结束本轮，等待正式派单。")
    elif r['phase']=='arrived':
        incoming = dict(task,thread=r['thread'],directory=r['directory'])
        with preflight_read(db), codex_desktop.checked(incoming) as (_,status):
            if status['bindable'] and status['turn_id'] and status['last_turn']=='completed':
                out.update(phase='ready',thread=r['thread'],directory=r['directory'],ticket=r['token'])
    print(json.dumps(out,ensure_ascii=False))


def prepare_rotation(db, task,tasks,args):
    r = task['rotation']
    require(r['phase']=='arrived' and args.ticket==r['token'] and args.thread==r['thread']
            and str(args.directory.resolve())==r['directory'], '换班凭据或目标不符')
    target(args.thread)
    root = r['directory']
    require(Path(root).resolve()==Path(root) and git('rev-parse','--show-toplevel',cwd=root)==root,
            '换班工作树路径变化')
    incoming = dict(task,thread=r['thread'],directory=root)
    require(root not in r['existing'] and not any(t.get('thread')==r['thread'] or t.get('directory')==root
            for t in tasks.values()),'换班目标已使用')
    require(worker_count(incoming)==0, '换班目标不是全新会话')
    with preflight_read(db), codex_desktop.checked(incoming) as (_,status):
        require(status['bindable'] and not status['parent'] and status['created']>=r['issued']
                and status['turn_id'] and status['last_turn']=='completed','换班目标未就绪')
        task['routed_turn']=status['turn_id']
    with delivery_lock(task['id'],nested=False):
        check_rotation(db, task,tasks)
        require(Path(root,git('rev-parse','--git-common-dir',cwd=root)).resolve()==common
                and 'worktree '+root in git('worktree','list','--porcelain','-z').split('\0')
                and not git('status','--porcelain','--untracked-files=all',cwd=root),'换班工作树异常或不干净')
        if git('branch','--show-current',cwd=root)!=branch(task):
            require(not git('branch','--show-current',cwd=root) and git('rev-parse','HEAD',cwd=root)==r['main'],
                    '起点须为预留的干净 detached HEAD')
            git('checkout','--no-overwrite-ignore','-q','-b',branch(task),task['base'],cwd=root)
        require(not drift(root,task['scope']),'换班范围版本不同')
    r.update(phase='bound')
    for field in ('token','existing','thread','directory'):
        r.pop(field,None)


def reserve_fork(task, owner):
    target(owner['thread'])
    require(owner['thread'] != os.environ.get('CODEX_THREAD_ID'), '不能分叉当前会话')
    task.update(route='fork', environment=dict(type='worktree'), parent=owner['thread'], parent_directory=owner['directory'],
                ticket=str(uuid.uuid4()), issued=int(time.time()), branch='codex/' + task['id'])
    # Remember existing worktrees so a sibling checkout cannot masquerade as a new fork.
    task['existing_trees'] = [line[9:] for line in git('-c', 'core.quotePath=false', 'worktree',
                                                      'list', '--porcelain').splitlines() if line.startswith('worktree ')]


def resolve_fork(db, task, tasks, args):
    require(task and task['state'] == 'planned' and task.get('route') == 'fork'
            and args.ticket and args.ticket == task['ticket'] and task['issued'] > 0
            and not set(task).intersection('thread directory dispatch_id delivery native_token turn_id claimed rotation'.split()),
            '分叉凭据失效或任务已使用')
    owner = tasks[task['related']]
    require(owner['thread'] == task['parent'] and owner['directory'] == task['parent_directory']
            and owner['state'] != 'cancel'
            and not any(t != task and t.get('parent') == task['parent'] and t['state'] == 'planned'
                        for t in tasks.values()), '分叉来源或并发预留冲突')
    try:
        with preflight_read(db), codex_desktop.checked(owner) as (call, _):
            children = codex_desktop.fork_children(call, task['parent'], task['issued'])
    except Exception as exc:
        raise SystemExit('无法核实分叉记录，暂停') from exc
    trees = {s[9:] for s in git('worktree','list','--porcelain','-z').split('\0') if s.startswith('worktree ')}
    new = trees.difference(task['existing_trees'])
    if children:
        require(len(children) == 1 and new == {children[0][1]}, '分叉目标冲突')
        thread, directory = children[0]
        verify_child(db, dict(task, thread=thread, directory=directory), tasks, args.ticket)
        print(json.dumps(dict(route='fork', thread=thread, directory=directory, ticket=args.ticket)))
        return
    require(args.failed and not new and not git('branch','--list',branch(task)),
            '未确认分叉失败或出现新工作树、分支，暂停')
    if args.reviewed_head:
        require(re.fullmatch('[a-f0-9]{7,40}',args.reviewed_head)
                and commit(args.reviewed_head)==owner.get('head'), '来源提交不匹配')
        task['reviewed_tests'] = test_pin(owner)
    task['fork_failure'] = dict(source=owner['id'], issued=task['issued'], reason='explicit_failure')
    reserve_rotation(task, tasks, owner, worker_count(owner), [], fallback=True)
    save(db, task)
    print(json.dumps(dict(route='rollover', phase='reserved')))


def fork_request(task):
    return dict(tool='fork_thread', arguments=dict(threadId=task['parent'], environment=dict(type='worktree')),
                ticket=task['ticket'], branch=branch(task), base=task['base'])


def verify_child(db, task, tasks, ticket):
    require(ticket == task['ticket'], '分叉凭据无效')
    require(task['thread'] != task['parent'] and task['directory'] != task['parent_directory']
            and task['directory'] not in task['existing_trees']
            and not any(t.get('thread') == task['thread'] or t.get('directory') == task['directory']
                        for t in tasks.values() if t['id'] != task['id']), '必须绑定新的分叉会话与独立工作树')
    try:
        with preflight_read(db), codex_desktop.checked(task) as (_, status):
            require(status['parent'] == task['parent'] and status['created'] >= task['issued'],
                    '分叉来源或时间不符')
            task['routed_turn'] = status['turn_id']
            require(status['bindable'], '分叉会话忙碌或状态不明')
    except Exception as exc:
        raise SystemExit('无法核实分叉身份或目录') from exc


def route(db, task, tasks, active, revision, observed=None):
    """Resolve at activation time too. Only explicit dependencies delay new tasks."""
    owner = tasks.get(task.get('related'))
    if owner is None:
        require(not task.get('related'), '未知原任务')
        task['route'] = 'new'
        if task['scope']:
            task['environment'] = dict(type='worktree')
        activate(task, tasks, active, revision or 'HEAD')
        return
    require(owner['state'] != 'cancel', '原任务已取消，核实后重排')
    owner = successor(tasks,owner,task['scope'],task['goal'])
    task['related'] = owner['id']
    target(owner['thread'])
    require(owner['thread'] != os.environ.get('CODEX_THREAD_ID'), '不能派给当前会话')
    risks = match(tasks, owner, task['scope'], task['goal'])['risks']
    require(not risks or task.get('reason_override'), '、'.join(risks) + '，请提供复用理由 --reason')
    count = worker_count(owner)
    if count >= 2:
        return reserve_rotation(task,tasks,owner,count,active,revision)
    task['worker_count'] = count
    with preflight_read(db):
        status = availability(owner, tasks, observed, task)
    count = worker_count(owner)
    decision = go_read('route', dict(count=count,status=status))
    if count >= 2:
        return reserve_rotation(task,tasks,owner,count,active,revision)
    if decision is not None:
        require(decision in ('分叉并行','优先复用'), '桌面状态不明，核实后再派发')
        status = 'busy' if decision=='分叉并行' else 'idle'
    require(status != 'unknown', '桌面状态不明，使用 desktop_bridge 和 --follow 补查；仍未加载或上轮未核实时保留原会话，不投递')
    if status == 'busy':
        task.pop('routed_turn', None)
        require(Path(owner['directory']).is_dir()
                and Path(owner['directory'], git('rev-parse', '--git-common-dir', cwd=owner['directory'])).resolve() == common
                and git('branch', '--show-current', cwd=owner['directory']) == branch(owner),
                '父会话工作树或分支不符')
        # Use the committed main snapshot, never the active parent's index or working files.
        activate(task, tasks, active, revision or 'HEAD')
        reserve_fork(task, owner)
        return
    latest = next((t for t in reversed(tasks.values()) if t['state'] == 'done' and t['scope']
                   and t.get('thread') == owner['thread'] and t.get('directory') == owner['directory']
                   and branch(t) == branch(owner)), None)
    require(latest, '没有同一绑定的验收基线')
    task.update(route='reuse', reuse=latest['id'], branch=branch(latest), route_check=True)
    activate(task, tasks, active, revision or reuse_head(latest), db=db, observed=observed)


def candidates(tasks, scope, goal, observed=None):
    groups = {}
    order = {k: i for i, k in enumerate(tasks)}
    for t in tasks.values():
        if t.get('thread') and t['scope'] and t['state'] != 'cancel':
            groups.setdefault(t['thread'], []).append(t)
    result = []
    for thread, history in groups.items():
        last = history[-1]
        if successor(tasks,last,scope,goal)['thread']!=thread:
            continue
        info = match(tasks, last, scope, goal)
        if not info['score']:
            continue
        risks = info['risks']
        count = codex_desktop.worker_compactions(last)
        info['worker_count'] = count
        if count is None or count >= 2:
            decision = '人工核对' if risks or count is None else '换班新建'
            info.update(id=last['id'], thread=thread, directory=last['directory'], decision=decision,
                        availability=['压缩次数未知，禁止派发' if count is None else '换班，仅新建干净会话和工作树'])
            result.append(info)
            continue
        availability_notes = ['首次压缩，复核黑板、最新代码与任务边界'] if count else []
        try:
            status = availability(last, tasks, observed)
        except SystemExit:
            status = 'unknown'
        if status == 'busy':
            availability_notes.append('会话占用，分叉独立工作树')
        elif status == 'unknown':
            availability_notes.append('桌面状态不明，使用 --follow 和 --desktop 补查原会话元数据，仍未知则暂停')
        try:
            if last['state'] == 'done' and status != 'busy':
                _, extra, evidence = reconcile(tasks, last)
                if extra:
                    info['reconcile'] = dict(evidence, paths=extra)
            else:
                if last['state'] == 'done':
                    head, paths = reuse_head(last), []
                    require(git('branch', '--show-current', cwd=last['directory']) == branch(last), '分支不符')
                else:
                    head, paths = inspect(last)
                if last['state'] != 'done' and last.get('head') and (head != reuse_head(last) or paths != last['paths']):
                    availability_notes.append('验收对象变化')
                elif paths:
                    availability_notes.append('在办改动')
            info['drift'] = drift(last['directory'], scope)
            if info['drift']:
                availability_notes.append('与主目录不一致')
        except (OSError, subprocess.CalledProcessError, SystemExit, KeyError):
            availability_notes.append('工作树或基线异常')
        info['availability'] = availability_notes
        if risks or status == 'unknown' or any(a in availability_notes for a in ('工作树或基线异常', '验收对象变化')):
            decision = '人工核对'
        elif status == 'busy':
            decision = '分叉并行'
        elif info['drift'] or info.get('reconcile'):
            decision = '同步后复用'
        else:
            decision = '优先复用'
        info.update(id=last['id'], thread=thread, directory=last.get('directory'), decision=decision)
        result.append(info)
    rank = ['优先复用', '分叉并行', '同步后复用', '换班新建', '人工核对']
    return sorted(result, key=lambda r: (rank.index(r['decision']), -r['score'], -order[r['matched']]))


def version(revision, name):
    record = git('--literal-pathspecs', 'ls-tree', '-z', revision, '--', name)
    if not record:
        return None
    mode, kind, blob = record.split('\t', 1)[0].split()
    require(kind == 'blob' and mode in ('100644', '100755'), '不能同步特殊文件 ' + name)
    return mode, blob


def proven(tasks, owner, base, fork, main, name, target_version):
    # Only replay accepted file transitions with an exact preimage, including mode.
    current = version(base, name)
    if current == version(fork, name) and target_version == version(main, name):
        return True
    since = owner.get('sync_events', {}).get(name, owner.get('event_id', 0))
    for item in tasks.values():  # latest_tasks preserves acceptance order across acknowledgements.
        if (item['state'] == 'done' and item.get('event_id', 0) > since
                and name in item.get('paths', []) and item.get('head') and item.get('base')):
            if version(item['base'], name) != current:
                return False
            current = version(item['head'], name)
    return current == target_version


def file_version(root, name):
    src = Path(root, name)
    require(src.resolve() == src and src.is_file(), '不自动删除或同步链接 ' + name)
    return ('100755' if src.stat().st_mode & 0o100 else '100644',
            git('hash-object', '--no-filters', '--', name, cwd=root))


def main_version(name):
    require(not git('--literal-pathspecs', 'ls-files', '-u', '--', name), '主目录存在冲突 ' + name)
    return file_version(common.parent, name)


def transitions(base, head):
    """Inspect every edge, including paths that disappear from a net diff."""
    require_ancestor(base, head, '工作树基线分叉')
    paths = set()
    parent = base
    for line in git('rev-list', '--reverse', '--parents', base + '..' + head).splitlines():
        child, *parents = line.split()
        require(parents == [parent], '非线性提交，禁止同步')
        names = git('diff', '--no-renames', '--name-only', '-z', parent, child, '--').split('\0')[:-1]
        require(names, '空提交，禁止同步')
        for name in names:
            version(parent, name)
            require(version(child, name), '不自动删除 ' + name)
        paths.update(names)
        parent = child
    return sorted(paths)


def sync_marker(owner, head):
    return '/'.join(('refs/agent-sync', owner['id'], reuse_head(owner), head))


def reconcile(tasks, owner):
    """Read-only proof for candidates and the locked pre-merge check."""
    root, base = owner['directory'], reuse_head(owner)
    head = git('rev-parse', 'HEAD', cwd=root)
    clean_start(dict(owner, base=head))
    require(Path(root) != common.parent and Path(root, '.git').is_file()
            and 'worktree ' + root in git('worktree', 'list', '--porcelain', '-z').split('\0'),
            '需要独立工作树')
    require_ancestor(owner['head'], base, '已同步基线分叉')
    if head == base:
        return head, [], {}
    # A fast-forward may have completed before SQLite committed. Re-prove its
    # parent and every generated path, never trust a commit subject alone.
    marker = sync_marker(owner, head)
    recovered = git('for-each-ref', '--format=%(objectname)', marker) == head
    tip = git('rev-parse', head + '^') if recovered else head
    paths = transitions(base, tip)
    evidence = dict(previous=base, tip=tip)
    cancelled_jobs = []
    order = list(tasks)
    later = order[order.index(owner['id']) + 1:]
    previous = owner.get('sync_cancelled')
    if previous in later:
        later = later[later.index(previous) + 1:]
    for t in tasks.values():
        if not t['scope'] or not t.get('directory'):
            continue
        binding = (t['directory'] == root, t.get('thread') == owner['thread'], branch(t) == branch(owner))
        require(not any(binding) or all(binding), '工作树归属不唯一')
        if all(binding) and t['state'] == 'cancel' and t['id'] in later:
            if t.get('head') or t.get('base') == base:
                require(t.get('base') == base, '取消任务基线不匹配')
                cancelled_jobs.append(t)
    if cancelled_jobs:
        require(len(cancelled_jobs) == 1, '取消任务归属不唯一')
        old = cancelled_jobs[0]
        require(old.get('reuse') == owner['id'] and old.get('head') == tip
                and paths and paths == sorted(old.get('paths', [])), '取消任务版本不符')
        allowed = old['scope']
        chains = {}
        for name in paths:
            current = version(tip, name)
            chain = []
            for t in tasks.values():
                if t['state'] != 'done' or name not in t.get('paths', []):
                    continue
                if t.get('event_id', 0) <= owner.get('sync_events', {}).get(name, owner['event_id']):
                    continue
                require(version(t['base'], name) == current, '取消后版本链断裂 ' + name)
                require_ancestor(t['base'], t['head'], '接替提交分叉')
                new = version(t['head'], name)
                require(new and new != current, '接替版本无效 ' + name)
                current = new
                chain.append(t['id'])
            # A subsequently reviewed, already integrated tail can account for
            # bytes, never for the acceptance state of that task.
            actual=main_version(name)
            if chain and current!=actual:
                possible=[v for v in tasks.values() if v['state'] in ('review','blocked')
                          and name in v.get('paths',[]) and v.get('local_review')
                          and version(v['base'],name)==current and version(v['head'],name)==actual]
                if len(possible)==1:
                    tail=possible[0]
                    link=matching_build(tail,tasks)
                    if link and tail['directory']!=root:
                        evidence.setdefault('integrated_tail',{})[name]=dict(task=tail['id'],head=tail['head'],
                            event=link['event'],source=link['source'],mode_blob=list(actual))
                        current=actual
            require(chain and current == actual, '取消后缺少连续验收证据 ' + name)
            chains[name] = chain
        later = later[later.index(old['id']) + 1:]
        successor = next((k for k in later if all(k in chain for chain in chains.values())), None)
        require(successor, '缺少覆盖全部路径的后续验收')
        evidence.update(cancelled=old['id'], successor=successor, chains=chains)
    else:
        allowed = owner['scope']
        for name in paths:
            require(version(tip, name) == main_version(name), '额外提交与主目录不一致 ' + name)
    for name in paths:
        require(any(s == name or Path(s) in Path(name).parents for s in allowed), '超出绑定范围 ' + name)
    if recovered:
        main = git('rev-parse', 'HEAD')
        fork = git('merge-base', tip, main)
        generated = transitions(tip, head)
        for name in generated:
            value = main_version(name)
            require(value == version(head, name) and (name in paths or
                    proven(tasks, owner, tip, fork, main, name, value)), '中断同步证据变化 ' + name)
        paths = sorted(set(paths + generated))
        evidence['recovered'] = head
    return head, paths, evidence


def sync_baseline(db, tasks, owner, scope, observed=None, expected_turn=None):
    """Fast-forward a clean, idle worker only. No main index or task diff is changed."""
    require(owner and owner['state'] == 'done' and owner['scope'], '需要已验收写任务')
    target(owner['thread'])
    latest = None
    for t in tasks.values():
        if t['state'] == 'cancel' or cancelled(t, tasks):
            continue
        if t['state'] == 'done':
            if t['scope'] and t.get('thread') == owner['thread']:
                latest = t
        elif t['state'] != 'waiting' or reserved(t):
            require(t.get('thread') != owner['thread']
                    and t.get('directory') != owner['directory']
                    and tasks.get(t.get('reuse'), {}).get('thread') != owner['thread'], '工作树或范围已占用')
    require(latest == owner, '请指定最新验收任务')
    with preflight_read(db):
        proof = {}
        require(availability(owner, tasks, observed, proof) == 'idle', '桌面状态不明或会话占用，禁止同步')
        turn = proof.get('routed_turn')
        require(turn and (not expected_turn or turn == expected_turn), '上轮已变，禁止同步')
        main = git('rev-parse', 'HEAD')
        root = owner['directory']
        base, extra, evidence = reconcile(tasks, owner)
        check_scope = sorted(set(scope + extra))
        changes = drift(root, check_scope, limit=None)
        paths = sorted(set(extra + changes))
        if not paths:
            return dict(id=owner['id'], base=base, paths=[])
        expected = {name: main_version(name) for name in paths}
        for name in extra:
            if name not in changes:
                require(version(base, name) == expected[name], '工作树内容不符 ' + name)
        fork = git('merge-base', base, main)
        head = base
        if changes:
            head = scoped_commit(tasks, owner, base, fork, main, changes, extra, expected)
        require((base, extra, evidence) == reconcile(tasks, owner), '工作树变化，停止同步')
        fresh = {}
        require(availability(owner, tasks, observed, fresh) == 'idle' and fresh == proof, '会话变化，停止同步')
    require(main == git('rev-parse', 'HEAD') and changes == drift(root, check_scope, limit=None), '主目录范围已变化')
    for name in paths:
        dest = Path(root, name)
        require(dest.resolve() == dest and (file_version(root, name) if dest.exists() else None)
                == version(base, name), '工作树实物与基线不一致 ' + name)
        require(main_version(name) == expected[name] == version(head, name), '主目录内容已变化 ' + name)
    if observed is not None:
        require(observation(owner, observed) == 'idle', '桌面观察已失效')
    if evidence:
        for rev in {reuse_head(owner),base}:
            ref='refs/agent-recovery/'+owner['id']+'/'+rev
            saved=git('for-each-ref','--format=%(objectname)',ref)
            require(not saved or saved==rev,'恢复引用冲突')
            if not saved:
                git('update-ref',ref,rev,'')
    if changes:
        git('update-ref', sync_marker(owner, head), head)
        clean_start(dict(owner, base=base))
        git('merge', '--ff-only', '--no-overwrite-ignore', '--quiet', head, cwd=root)
    clean_start(dict(owner, base=head))
    require(main == git('rev-parse', 'HEAD') and not drift(root, check_scope)
            and all(main_version(n) == expected[n] for n in paths), '同步后内容已变化')
    if evidence.get('cancelled'):
        owner['sync_cancelled'] = evidence['cancelled']
    owner['sync_head'] = head
    through = db.execute('SELECT max(rowid) FROM events').fetchone()[0]
    owner.setdefault('sync_events', {}).update(dict.fromkeys(paths, through))
    owner['last_sync'] = dict(evidence, start=base, main=main, paths=paths, through=through)
    save(db, owner)
    return dict(id=owner['id'], base=head, paths=paths, evidence=evidence)


def scoped_commit(tasks, owner, base, fork, main, changes, extra, expected):
    with tempfile.TemporaryDirectory() as folder:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(folder, 'index')))
        def stage(*args, data=None):
            return subprocess.check_output(['git', '--literal-pathspecs', *args], env=env, input=data).decode().strip()
        stage('read-tree', base)
        for name in changes:
            mode, blob = expected[name]
            require(name in extra or proven(tasks, owner, base, fork, main, name, (mode, blob)),
                    '同步冲突，主目录不一致且缺少连续验收证据 ' + name)
            require(stage('hash-object', '-w', '--stdin', data=(common.parent / name).read_bytes()) == blob,
                    '主目录内容已变化 ' + name)
            stage('update-index', '--add', '--cacheinfo', mode, blob, name)
        tree = stage('write-tree')
        return stage('commit-tree', tree, '-p', base, '-m', 'Sync scoped main baseline for ' + owner['id'])


def cancelled(task, tasks, seen=frozenset()):
    return any(k not in seen and k in tasks and
               (tasks[k]['state'] == 'cancel' or
                (tasks[k]['state'] == 'waiting' and cancelled(tasks[k], tasks, seen | {k})))
               for k in task.get('after', []))


def reserved(task):
    if not task.get('standby') or task.get('expires', 0) <= time.time():
        return False
    if task.get('wait_pid'):
        try:
            os.kill(task['wait_pid'], 0)
        except OSError:
            return False
    return True


def dependency_present(dep, revision):
    if not subprocess.run(['git', 'merge-base', '--is-ancestor', dep['head'], revision]).returncode:
        return True
    # Main may have integrated the patch without merging its branch. Check the
    # proposed commit in a disposable index, never the dirty main checkout.
    if not dep.get('paths') or not dep.get('base'):
        return False
    patch = subprocess.check_output(['git', 'diff', '--binary', '--no-renames', dep['base'], dep['head'], '--'])
    with tempfile.TemporaryDirectory() as folder:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(folder, 'index')))
        subprocess.run(['git', 'read-tree', revision], env=env, check=True)
        return not subprocess.run(['git', 'apply', '--cached', '--reverse', '--check', '-'],
                                  input=patch, env=env, stderr=subprocess.DEVNULL).returncode


def pending(task, tasks):
    missing = [key for key in task.get('after', []) if tasks.get(key, {}).get('state') != 'done']
    missing.extend(key for key in task.get('behind', []) if key not in tasks or tasks[key]['state'] not in ('done', 'cancel') and not cancelled(tasks[key], tasks))
    if task.get('parallel'):
        return missing
    # Older waiting records lack queue metadata and can overlap active writers.
    return missing or [k for k, t in tasks.items() if t['state'] not in ('waiting', 'done', 'cancel')
                       and overlaps(task['scope'], t['scope'])]


def waiting_note(task, tasks):
    dependency = state_model.dependency_report(task, tasks)
    missing = list(dict.fromkeys(pending(task, tasks) + dependency['blocked_by']))
    if cancelled(task, tasks):
        return '依赖取消，需重排 ' + ', '.join(k + '=' + tasks.get(k,{}).get('state','missing') for k in missing)
    if missing:
        return '等待 ' + ', '.join(k + '=' + tasks.get(k,{}).get('state','missing') for k in missing)
    return '就绪，可选基线并 activate' + ('，复核续派 ' + task['reuse'] if task.get('reuse') else '')


def dependency_gate(task, tasks):
    report = state_model.dependency_report(task, tasks)
    require(not any(k in report['blocked_by'] for k in task.get('after', [])), '依赖未完成')
    blocked = report['blocked_by']
    require(not blocked, '依赖未满足或共享文件被占用: ' + ', '.join(blocked))
    return report


def integration_command(key, token=None):
    binary = core_binary()
    require(binary, '整合需要已校验核心')
    args = ['integration-prepare', key] if token is None else ['integration-apply', key, token]
    raise SystemExit(subprocess.run([binary, 'core', '--prefix', policy.prefix, *args]).returncode)


def branch(task):
    return task.get('branch', 'codex/' + task['id'])


def bind(task, thread, directory, active, continuation=False):
    thread = thread.strip()
    target(thread)
    require(continuation or thread != os.environ.get('CODEX_THREAD_ID'), '不能派给当前会话或空会话')
    root = Path(directory).resolve()
    require(root != common.parent, '不能占用主目录')
    for other in active:
        require(other.get('directory') != str(root) and other.get('thread') != thread,
                '工作树或会话已占用')
    require(root.is_dir(), '工作树不存在')
    if task['scope']:
        registered = git('worktree', 'list', '--porcelain', '-z').split('\0')
        require('worktree ' + str(root) in registered and (root / '.git').is_file(),
                '写任务必须使用本项目独立 Worktree')
    task.update(thread=thread, directory=str(root), state='running',
                dispatch_id=str(uuid.uuid4()), delivery='pending')
    clean_start(task)


def clean_start(task):
    root = task['directory']
    require(not git('status', '--porcelain', '--untracked-files=all', cwd=root), '起点必须干净')
    if task.get('recovered_work') and task.get('state') == 'running' and task.get('delivery') != 'claimed':
        require(inspect(task)[0] == task['recovered_work']['head'], '已核实提交发生变化，禁止接续')
        return
    require(git('rev-parse', 'HEAD', cwd=root) == task['base']
            and inspect(task) == (task['base'], []), '起点必须干净且与基线一致')


def inspect(task):
    root = task['directory']
    def run(*args):
        return git(*args, cwd=root)

    require(Path(run('rev-parse', '--show-toplevel')).resolve() == Path(root)
            and Path(root, run('rev-parse', '--git-common-dir')).resolve() == common,
            '工作树不属于此仓库')
    base = task['base']
    head = run('rev-parse', 'HEAD')
    if task['scope']:
        if task.get('reconciliation'):
            run('merge-base','--is-ancestor',task['reconciliation']['head'],head)
        require(run('branch', '--show-current') == branch(task), '分支不匹配')
        run('merge-base', '--is-ancestor', base, head)
    else:
        require(head == base, '只读基线发生变化')
    paths = set(run('diff', '--no-renames', '--name-only', '-z', base, '--').split('\0'))
    paths.update(run('ls-files', '-z', '--others', '--exclude-standard').split('\0'))
    paths.discard('')
    for path in sorted(paths):
        require(any(Path(s) in Path(path).parents or s == path for s in task['scope']),
                '超出任务范围 ' + path)
    require(not run('ls-files', '-u'), '存在未解决冲突')
    run('diff', '--check', base, '--')
    return head, sorted(paths)


def latest_tasks(db):
    rows = db.execute('''SELECT rowid,data FROM events WHERE rowid IN
                         (SELECT max(rowid) FROM events GROUP BY id)''')
    latest = [(rowid, json.loads(data)) for rowid, data in rows]
    # Keep the original delivery order even after a later acknowledgement.
    latest.sort(key=lambda pair: pair[1].get('event_id', pair[0]))
    return {item['id']: item for _, item in latest}


def core_binary():
    if policy.prefix not in ('agent', 'mobile'):
        return None
    try:
        path = board.index.executable()
        return path if path.is_file() and os.access(path, os.X_OK) else None
    except OSError:
        return None


def go_read(action, data=None):
    binary = core_binary()
    if binary:
        try:
            return subprocess.run([binary, action, common, policy.prefix], input=json.dumps(data),
                                  capture_output=True, check=True, text=True, timeout=2).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None


def persisted_role(ledger):
    if not ledger.exists():
        return False
    with sqlite3.connect(ledger.as_uri()+'?mode=ro', uri=True) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='coordinator'").fetchone():
            return False
        if not db.execute("SELECT 1 FROM coordinator WHERE id=1").fetchone():
            return False
    return True


def go_transition(ledger, args):
    # Choose a writer before acquiring a lock. Legacy projects without a
    # persisted coordinator and nested deliver calls retain the owning process.
    binary = core_binary()
    if policy.prefix in ('agent','mobile'):
        require(binary, '状态写入需要已校验核心')
    nested = os.getenv(policy.env + '_DELIVERY_TASK')
    explicit = os.getenv('CODEX_REQUEST_ID')
    if not ledger.exists() or not persisted_role(ledger) or not binary:
        require(not explicit, '请求号需要已校验核心与持久身份')
        return False
    # The explicit compatibility entry owns its local, unnumbered transitions
    # and their notification transport. Numbered retries share the Go writer.
    if os.getenv('SUPER_CODEX_CORE') == 'python' and not explicit:
        return False
    ack = args.action == 'ack'
    key = str(args.event_id) if ack else args.id
    try:
        kind = getattr(args, 'kind', None)
        result = subprocess.run([binary, args.action, common, policy.prefix, key, *(['--kind', kind] if kind else []),
                                 *(['--needs-user', args.needs_user] if getattr(args,'needs_user',None) else [])],
                                input='' if ack else args.evidence, capture_output=True, text=True, timeout=8,
                                pass_fds=(int(os.environ[policy.env+'_DELIVERY_FD']),) if nested else ())
        require(result.returncode==0, result.stderr.strip() or '回执未知，核对台账，勿重试')
        item = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise SystemExit('回执未知，先用 task-status 核对台账，禁止重发') from None
    if ack and not item.get('replayed'):
        print('已确认', args.event_id, item['id'])
    else:
        if args.action=='blocked' and item.get('local_review'):
            item['recovery']=recovery_plan(item,snapshot(ledger))
        print(json.dumps(item,ensure_ascii=False))
    return True


def go_control_command(ledger, args):
    """Run the Go transaction for the remaining lifecycle control commands."""
    # Handoff and fork resolution still cross the desktop bridge. Their Python
    # adapter remains the compatibility boundary until the bridge protocol is
    # exposed as a Go request/receipt transport. Generic agent delivery is
    # already a local Go transaction and can use the core safely.
    if args.action != 'deliver' or policy.prefix != 'agent' or (not args.command and not args.resume):
        return False
    binary = core_binary()
    if os.environ.get('SUPER_CODEX_CORE') == 'python' or not binary or not ledger.exists() or os.environ.get(policy.env + '_DELIVERY_TASK'):
        return False
    if not persisted_role(ledger):
        return False
    command = [str(binary), 'core', args.action]
    if args.resume:
        command.append('--resume')
    command.append(args.id)
    command.extend(args.command)
    try:
        result = subprocess.run(command, cwd=common.parent, capture_output=True,
                                text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        raise SystemExit('Go 核心控制事务状态待核，禁止切回 Python 重试') from None
    if result.returncode:
        raise SystemExit(result.stderr.strip() or 'Go 核心控制事务失败')
    if result.stdout:
        print(result.stdout.strip())
    return True


def snapshot(ledger):
    if not ledger.exists():
        return {}
    if ledger == common / f'{policy.prefix}-dispatch.sqlite3':
        raw = go_read('tasks')
        if raw:
            return {item['id']:item for item in json.loads(raw)}
    with sqlite3.connect(ledger.as_uri() + '?mode=ro', uri=True) as db:
        return latest_tasks(db)


def unread(tasks):
    for item in tasks.values():
        if item.get('event_id') and not item.get('acked'):
            yield item


def review_token(task):
    # Existing reviews predate checkpoint revisions. Their first write upgrades them.
    return task['head'] + '@' + str(task.get('review_revision', task['id'] + '-legacy'))


def brief(ledger):
    def short(value):
        line = ' '.join(value.split())
        return line if len(line) <= 96 else line[:95] + '…'

    print(Path.cwd(), git('branch', '--show-current') or 'detached', git('rev-parse', 'HEAD'), sep=' | ')
    state = authority(ledger)
    print('主目录交接 .scratch/handoffs/orchestrator.md', state['current'])
    if state['current'] == os.environ.get('CODEX_THREAD_ID'):
        print('开发派单先查 candidates。已授权的换班用桌面桥 rollover 接续，就绪队列用 activate，禁止重复创建。')
    note = notice(state)
    if note:
        print(note)
    tasks = snapshot(ledger)
    for item in unread(tasks):
        print('未读完成', item['event_id'], item['id'], short(item['done']), sep=' | ')
    context = board.automatic(common, policy.prefix)
    if context:
        print(context)
    print('派单前核对相关任务、原会话与工作树，勿重复派发')
    recent = {}
    for key, item in reversed(tasks.items()):
        state = item['state']
        if state == 'done' and item['scope'] and len(recent) < 3:
            recent.setdefault(item['thread'], item)
        if state in ('done', 'cancel'):
            continue
        if found := unbound_work(item):
            note = '未绑定 ' + found['head'][:12] + ' ' + found['next']
        elif state == 'waiting':
            note = item.get('hold') or waiting_note(item, tasks)
            if item.get('standby'):
                note = ('已预留' if reserved(item) else '预留失效，手动核对') + '，勿补发 ' + note
        elif state == 'planned' and item.get('route') == 'rollover':
            note = '换班 '+item['rotation']['phase']+'，用桌面入口 rollover 接续，不重复创建'
        elif state == 'planned' and item.get('route') == 'fork':
            note = '核对已预留分叉，勿重复创建，凭据 ' + item['ticket']
        elif (state == 'blocked' and item.get('blocked', '').startswith('验收延后｜')
              and recovery_plan(item, tasks).get('delta', {}).get('status') == 'integrated'
              and state_model.issue_projection(item, coordination.cases(item), 'integrated')['issue_class'] == 'acceptance_deferred'):
            state, note = 'acceptance_deferred', '代码已整合，验收延后，不重派'
        elif state == 'blocked':
            kind = state_model.issue_projection(item, coordination.cases(item))['issue_class']
            note = item['blocked'][:72]
            if item.get('recheck'):
                note += '，复验回执 ' + item['recheck']['state'] + '，勿重发'
        else:
            note = {'planned': '查已建会话再 bind', 'running': '核实指令送达 ' + item.get('delivery', '旧记录') + ' ' + item.get('reason', ''),
                    'review': '核对 ' + item.get('head', '')[:12] + ' 和整合结果，done 或返工'}[state]
        print(key, state, short(item['goal']), item.get('thread', '-'), item.get('directory', '-'),
              short(note), sep=' | ')
        if state == 'blocked':
            print(f'  [{kind}] 原会话 recover', key, '核实阻塞及整合状态，勿重派')
        if state == 'running' and item.get('delivery') in ('prepared', 'sending', 'sent', 'uncertain', 'continue'):
            print('  未认领，核实原会话，禁止重发。确认未执行才可 withdraw')
        if state in ('blocked', 'review') and 'checkpoint' in item:
            point = item['checkpoint']
            print('  已验', short(point['verified']), '下一步', short(point['next']), sep=' | ')
    print('近期验收（续派前核对）')
    for thread, item in recent.items():
        print(item['id'], short(item['goal']), thread, item['directory'], branch(item), reuse_head(item)[:12], sep=' | ')


def watch(ledger, key):
    require(ledger.exists(), '未知任务')
    with sqlite3.connect(ledger.as_uri() + '?mode=ro', uri=True) as db:
        row = db.execute('SELECT data FROM events WHERE id=? ORDER BY rowid DESC LIMIT 1', (key,)).fetchone()
    require(row, '未知任务')
    task = json.loads(row[0])
    state = task['state']
    require(state in ('running', 'blocked', 'review') and task.get('thread') and task.get('directory'),
            '仅可交接已绑定的在办任务')
    fields = ['id', 'state', 'thread', 'directory', 'base', 'scope', 'goal', 'accept']
    if state == 'blocked':
        fields.append('blocked')
    info = {field: task[field] for field in fields}
    if state == 'review':
        info.update(head=task['head'], review_token=review_token(task))
        if 'rescue' in task:
            info['rescue'] = task['rescue']
        if policy.receipt in task:
            info[policy.receipt] = task[policy.receipt]
        if 'checkpoint' in task:
            info['checkpoint'] = task['checkpoint']
    for field in ('panel', 'local_review'):
        if field in task:
            info[field] = task[field]
    if task['scope']:
        info['branch'] = branch(task)
    for field in ('dispatch_id', 'delivery', 'turn_id', 'reason', 'parallel', 'route', 'environment', 'parent', 'related', 'worker_count', 'rotation', 'native_result', 'native_turn', 'routed_turn', 'reconciliation'):
        if field in task:
            info[field] = task[field]
    if task['scope'] and (tests := coordination.hints(task,coordination.test_paths())):
        info['related_tests']=tests
    context = board.automatic(common, policy.prefix, task)
    if context:
        info['board'] = context
    print(json.dumps(info, ensure_ascii=False))
    delivery_prompt(task)
    print("恢复时查本轮提交、进程、整合差异与测试证据，避免重复写入。断点用 checkpoint <id> <review_token> '已验' '下一步'。")


def delivery_prompt(task):
    if os.path.lexists(common/(policy.prefix+'-pilot.json')) and core_binary():
        try:
            response = subprocess.run([core_binary(),'core','--prefix',policy.prefix,'lessons','current'],
                                      input=json.dumps(task),text=True,capture_output=True,timeout=3,check=True)
            for tip in json.loads(response.stdout).get('advice') or []:
                print('项目规则优先。'+tip)
        except (ValueError, OSError, subprocess.SubprocessError):
            pass
    print(f"你负责本任务验收，只在当前执行会话交付结果或阻塞，不回传主聊天、不递归派发。"
          f"在主目录 {common.parent} 按 {policy.manual} 用 python3 {entry()} 仅操作本 ID。")
    if task.get('overlap_at_plan'):
        print('计划时范围重叠，交付前复核最新变更，按净增量整合。', ', '.join(task['overlap_at_plan']))
    if task['scope']:
        print(f"独立工作树内仅改 scope，使用分支 {branch(task)}，自测并本地提交后用 review 核对差异、提交和自测记录。"
              f"用 deliver {task['id']} 持锁整合净增量。返回 reconcile 时先检查绑定树的三方合并，必要时运行 reconcile {task['id']}。由你保留双方意图、解决冲突、测试、提交并重新 review 和 deliver，不因可解差异直接挂起。已整合用 deliver --resume {task['id']} bash -eu 持锁复测，验收后 done。"
              + policy.delivery)
    else:
        print("项目文件全程只读，无需整合或安装。仅登记自己的 review 和 done，受阻用 blocked。")
    if notifications.enabled(common, policy.prefix):
        print(notifications.INSTRUCTION)
    print("需挂起时用 blocked <id> '<证据>' --kind 指明 code_blocked、integration_blocked、test_blocked、acceptance_deferred 或 external_deferred。仅测试失败时用 tests: 路径::用例 记录全部用例。禁止覆盖已有改动、删除原件、发布或推送。")


def prompt(task):
    state = task['state']
    if state == 'running' and task['scope']:
        count = guard_worker(task)
        if count or task.get('worker_count'):
            print('首次压缩，开工前复核项目黑板、最新代码差异和本次任务边界，禁止沿用旧假设。')
    if task.get('recovered_work'):
        print('接续已核实的未绑定成果，起点为 recovered_work.head，保留原提交，必须先成功 claim 再处理 evidence 中的待办。')
    if task.get('fork_failure'):
        print(f"独立新会话，未继承历史。关联任务 {task['related']}，仅执行当前单。")
    if task.get('rotation'):
        r = task['rotation']
        print(f"全新执行会话。只依据本单、黑板与核验基线。用 git diff --stat {r['main']} {task['base']} "
              f"核对已整合文件。另有 {r['excluded']} 项未纳入，涉及依赖须停报，禁止复制旧工作树。")
    print(json.dumps({k: v for k, v in task.items() if k != 'panel'}, ensure_ascii=False))
    related_tests=coordination.hints(task,coordination.test_paths()) if task['scope'] else []
    if related_tests:
        print('关联测试提示，不扩大修改范围，仍须完整回归。',json.dumps(related_tests,ensure_ascii=False))
    if task.get('repair'):
        print('公共修复须重跑失败用例和完整回归，done 附 --regression 实际证据。')
    context = board.automatic(common, policy.prefix, task)
    if context:
        print(context)
    print(f'先读{policy.instructions}，核实独立工作树、基线和干净状态。')
    if state == 'planned':
        if task['scope']:
            print(f"包括小改也须使用独立 Worktree，核实基线后使用分支 {branch(task)}，不得复用忙碌工作树。")
        else:
            print("只读核查，不改文件、不创建开发分支。")
        print('仅回报路径、分支、提交和状态，等待总指挥绑定后再执行。禁止改动或派发。')
    else:
        if task.get('route') == 'fork':
            print('仅继承父会话上下文，不接续父任务。只认领当前 ID，禁止修改父会话、工作树或分支。')
        if policy.reminder:
            print(policy.reminder)
        print(f"开工前在绑定工作树执行 python3 {entry()} claim {task['id']}。"
              "仅当退出码为零且返回本单 delivery=claimed 才准开发。任何失败立即停止写入并报告，已认领、身份或目录不符即停，勿重复执行。done 返回 continue 时按其中总指挥预派的任务继续认领。")
        delivery_prompt(task)


def require_owner(task):
    current = os.environ.get('CODEX_THREAD_ID')
    require(Path.cwd() == common.parent, '请在主目录执行')
    target(task.get('thread'))
    if task.get('smart_id'):
        from .smart import acceptance
        try:
            acceptance(task, common, policy.prefix)
        except Exception as exc:
            raise SystemExit('智能验收拒绝 ' + str(exc)) from None
        return
    require(current and current == task.get('thread'), '仅限绑定的执行会话')


@contextmanager
def delivery_lock(key, nested=True):
    path = common / f'{policy.prefix}-delivery.lock'
    if nested and os.environ.get(policy.env + '_DELIVERY_TASK') == key:
        fd = int(os.environ[policy.env + '_DELIVERY_FD'])
        require(os.path.samestat(os.fstat(fd), path.stat()), '交付锁不匹配')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
        return
    with path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('整合安装中，请等待锁释放后重新核对主目录')
        yield lock.fileno()


def check_review(task, *, diagnostic=False):
    require(task.get('delivery','claimed') == 'claimed', '验收任务尚未认领')
    if 'local_review' in task:
        expected = reviewer.binding(task)
        if task.get('smart_id'):
            expected['smart_proof'] = task['smart_proof']
        require(task['local_review'] == expected and task.get('review', '').strip(),
                '本地核对记录失效，请 resume 后重新 review')
    elif 'panel' in task and not task.get('smart_id'):
        # Only pre-upgrade deliveries still depend on their historical receipt.
        reviewer.approved(task)
    elif task['scope']:
        # Older recover output included a revision token. It is a diagnostic
        # identifier only. Every mutation must pass the binding check above.
        require(diagnostic and task.get('review','').strip() and not task.get('smart_id'),
                '缺少有效核对记录，请 resume 后重新 review')


def reviewed(ledger, key):
    task = snapshot(ledger).get(key)
    require(task and task['state'] == 'review' and task['scope'], '仅验收中的写任务可整合')
    require_owner(task)
    check_review(task)
    require(not task.get('rescue') or task['rescue']['state'] == 'claimed', '须先认领断点恢复')
    require(inspect(task) == (task['head'], task['paths'])
            and not git('status', '--porcelain', cwd=task['directory']), '验收对象变化')
    return task


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',',':')).encode()).hexdigest()


def test_tree():
    names = git('ls-files','--cached','--others','--exclude-standard','-z','--','test','integration_test').split('\0')
    return digest([(n,main_version(n)) for n in sorted(set(names)-{''}) if Path(n).exists()])


def matching_build(task, tasks):
    """Reuse only the currently installed build. Scenario approval never transfers."""
    if policy.prefix!='mobile' or not task.get('local_review') or not core_binary():
        return None
    sim = sys.modules.get('simulator_delivery')
    if not sim or not any(Path(n).parts[0] in sim.INPUTS for n in task['paths']):
        return None
    try:
        run = (common/'mobile-simulators/latest').read_text()
        candidates = [t for t in tasks.values() if t['id']!=task['id'] and t['state']=='done'
                      and t.get('simulators',{}).get('run')==run]
        if len(candidates)!=1 or not re.fullmatch(r'[a-zA-Z0-9_-]+',run):
            return None
        provider = candidates[0]
        receipt = provider['simulators']
        if not (provider.get('viewed') is True and provider.get('event_id') and provider.get('done','').strip()
                and provider.get('local_review') and provider.get('delivery','claimed')=='claimed'):
            return None
        with sqlite3.connect((common/'mobile-dispatch.sqlite3').as_uri()+'?mode=ro',uri=True) as db:
            row=db.execute('select data from events where rowid=? and id=?',(provider['event_id'],provider['id'])).fetchone()
            if not row:
                return None
            original=json.loads(row[0])
            if any(original.get(k)!=provider.get(k) for k in ('state','local_review','simulators','viewed','head','base','event_id','done','verified_tests','thread','review_revision')):
                return None
        check_review(provider)
        checked_binding(task)
        proof,_=delta(task)
        if proof['status']!='integrated':
            return None
        sim.verify(provider,common,run)
        if sim.fingerprint(task)!=receipt['source']:
            return None
        tests = provider.get('verified_tests')
        return dict(provider=provider['id'], event=provider['event_id'], head=provider['head'],
                    run=run, source=receipt['source'], captures=digest(receipt['captures']),
                    subject=digest([reviewer.binding(task),task['scope'],task['accept'],review_token(task)]),
                    tests=bool(tests and tests==test_tree()), target=task['id'])
    except (OSError,ValueError,KeyError,TypeError,SystemExit,subprocess.SubprocessError):
        return None


def verify_delivery(task,tasks,args):
    if (policy.prefix=='mobile' and not args.exempt and not args.simulators and args.viewed
            and (task.get('assurance') or {}).get('review')!='enforce'):
        link=matching_build(task,tasks)
        if link:
            require(not any('<' in (v or '') and '>' in (v or '') for v in (args.functional,args.ui,args.evidence)),
                    '请填写实际验收证据')
            require(args.functional and args.functional.strip() and args.ui and args.ui.strip(),
                    '已有三端构建。原会话须确认本任务功能及测试 --functional 与界面 --ui 证据')
            task.update(build_link=link,viewed=True,functional=args.functional.strip(),ui=args.ui.strip(),
                        verified_tests=test_tree())
            return
    policy.verify(task,args,common,integration,require)
    if policy.prefix=='mobile' and args.simulators and (task.get('assurance') or {}).get('review')=='enforce':
        require(all(x and x.strip() and not ('<' in x and '>' in x)
                    for x in (args.evidence,args.functional,args.ui)), '须提供本次专项功能与界面实看证据')
    if policy.prefix=='mobile' and args.simulators and args.functional and args.ui:
        task.update(functional=args.functional.strip(),ui=args.ui.strip())
        task['verified_tests']=test_tree() if args.functional.strip() else None


def recovery_plan(task,tasks):
    result=dict(used_by=[dict(id=t['id'],event=t.get('event_id')) for t in tasks.values()
                         if t.get('state')=='done' and t.get('build_link',{}).get('provider')==task['id']
                         and t['build_link']['event']==task.get('event_id')])
    if task['state']=='done':
        if task.get('build_link'):
            result['build_link']=task['build_link']
        return result
    if task['state'] not in ('blocked','review') or not task.get('local_review'):
        return result
    if not core_binary():
        result.update(core=runtime.status(),next='检查 core-status，缺少匹配版本时在共享仓库运行 python3 dispatch.py upgrade')
        return result
    try:
        checked_binding(task)
        proof,_=delta(task)
        result['delta']=proof
        if proof['status']=='inspect':
            result['next']=f"原执行 Agent 运行 reconcile {task['id']}，核对工作树、冲突与历史版本，禁止覆盖"
        else:
            if proof['status'] == 'integrated':
                result['next'] = (f"deliver --resume {task['id']} bash -eu" if task['state'] == 'review'
                                  else '已整合，核对阻塞原因及缺失验收证据，禁止重复应用')
            else:
                result['next'] = 'deliver ' + task['id']
            link = matching_build(task,tasks) if proof['status'] == 'integrated' else None
            if link:
                result['build_link']=link
                result['missing']=['原执行会话功能与界面实看确认']
                if not link['tests']:
                    result['missing'].append('缺少匹配测试目录指纹，核实测试结果')
                result['next']=f"done {task['id']} '<验收摘要>' --viewed --functional '<测试与功能证据>' --ui '<界面证据>'"
    except (SystemExit,OSError,subprocess.SubprocessError,ValueError,KeyError):
        result['next']='验收对象变化，保留现场，核实后 resume'
    return result


def delta(task):
    binary = core_binary()
    require(binary, '自动整合需要匹配的 Go 核心')
    result = subprocess.run([binary, 'core', '--prefix', policy.prefix, 'delta', task['id']],
                            capture_output=True, timeout=90)
    require(not result.returncode, '无法核实增量 ' + result.stderr.decode(errors='replace')[:180])
    data = json.loads(result.stdout)
    repair_base.verify_inputs(task)
    proof = data['proof']
    require((proof['base'], proof['head']) == (task['base'], task['head']), '任务已变化')
    if proof['status']=='inspect':
        proof=coordination.successor_proof(task,proof)
        if proof['status']=='integrated':
            return proof,b''
    return proof, base64.b64decode(data['patch'] or '', validate=True)


def assurance(step, task):
    if step in ('gate','final'):
        require(not task.get('needs_user'), '等待用户决定，请先核实后恢复')
        ledger = common / (policy.prefix+'-dispatch.sqlite3')
        with closing(sqlite3.connect(ledger.as_uri()+'?mode=ro', uri=True)) as db:
            if db.execute("select 1 from sqlite_master where type='table' and name='integration_plans'").fetchone():
                row = db.execute('select data from integration_plans where id=?',(task['id'],)).fetchone()
                if row:
                    plan = json.loads(row[0])
                    require(plan.get('status') != 'applying', '整合中断，先核实原计划')
                    if plan.get('status') == 'applied' and plan.get('head') in (None,task.get('head')):
                        require(delta(task)[0]['status']=='integrated','已整合内容变化，禁止重放')
    if not os.path.lexists(common/(policy.prefix+'-pilot.json')):
        require(not task.get('assurance'), '项目版本待核')
        return
    binary = core_binary()
    require(binary, '复核需要已校验核心')
    result = subprocess.run([binary,'core','--prefix',policy.prefix,'assurance',step,task['id']],
                            input=json.dumps(task) if step=='assess' else None, text=True,
                            capture_output=True, timeout=60)
    require(result.returncode == 0, result.stderr.strip() or '复核待验')
    if step=='assess':
        assessment = json.loads(result.stdout)
        if assessment:
            task['assurance'] = assessment


def checked_binding(task):
    require(task['state'] in ('review','blocked') and task.get('local_review') and task['scope']
            and task.get('delivery','claimed') == 'claimed' and not task.get('rescue'), '须核实认领及核对记录')
    check_review(task)
    require(inspect(task) == (task['head'],task['paths'])
            and not git('status','--porcelain',cwd=task['directory']), '验收对象变化')


def heal(ledger, key, fd):
    with sqlite3.connect(ledger) as db:
        db.execute('BEGIN IMMEDIATE')
        task = latest_tasks(db)[key]
        require_owner(task)
        checked_binding(task)
        assurance('gate', task)
        dependency_gate(task, latest_tasks(db))
        proof, patch = delta(task)
        if (proof['status']=='inspect' and task['state']=='review'
                and not any(task.get(k) for k in ('repair','recheck','rescue','reconciliation'))):
            # The Go transaction rechecks the owner, binding, paths and clean tree.
            # Pass the same open lock to avoid a gap between diagnosis and merge.
            db.rollback()
            env = {**os.environ, policy.env+'_DELIVERY_TASK':key, policy.env+'_DELIVERY_FD':str(fd)}
            attempt = subprocess.run([core_binary(),'core','--prefix',policy.prefix,'reconcile',key],
                                     pass_fds=(fd,),env=env,capture_output=True,text=True)
            if attempt.returncode:
                raise SystemExit('冲突未自动合并，核对 reconcile 现场：'+attempt.stderr.strip()[:400])
            plan = json.loads(attempt.stdout)
            raise SystemExit(f"reconcile {plan['merge']}，主目录未交付。{plan['next']}")
        require(proof['status'] != 'inspect', f'冲突或历史版本无法核实，未修改。原执行 Agent 运行 reconcile {key} 核查并解决')
        if patch:
            require(hashlib.sha256(patch).hexdigest() == proof['digest']
                    and delta(task) == (proof,patch), '增量变化')
            checked_binding(task)
            subprocess.run(['git','apply','--check','-'],input=patch,check=True)
            assurance('gate',task)
            subprocess.run(['git','apply','-'],input=patch,check=True)
            require(delta(task)[0]['status']=='integrated', '整合后有变化，停止验收')
        if task['state']=='blocked' or task.get('integration_proof',{}).get('head')!=task['head']:
            task.update(state='review',integration_proof=proof)
            task.pop('blocked',None)
            task.pop('issue_class',None)
            task.pop('deferred_kind',None)
            save(db,task)
    plan=recovery_plan(task,snapshot(ledger))
    if not plan.get('build_link'):
        plan['next']='复核未验项后 done'
        if policy.prefix=='mobile' and policy.category(task['paths'])=='app':
            plan['next']=f'核实本单已有凭据或执行 simulator {key}，三端实看后 done'
    print(json.dumps(dict(integration='integrated',proof=proof,**plan),ensure_ascii=False))


@contextmanager
def admission(key):
    pin = common / (policy.prefix+'-pilot.json')
    if (not pin.exists() or json.loads(pin.read_text()).get('resources') != 'enforce'
            or os.getenv(policy.env+'_DELIVERY_TASK')==key):
        yield
        return
    import select
    with subprocess.Popen([core_binary(),'core','--prefix',policy.prefix,'resource-hold',key],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
        require(select.select([proc.stdout],[],[],10)[0] and proc.stdout.readline()=='reserved\n',
                '资源等待，尚未获取交付锁')
        try:
            yield
        finally:
            try:
                proc.stdin.write('finished\n')
                proc.stdin.close()
            except (BrokenPipeError, OSError):
                print('预留归还待核，不重复交付', file=sys.stderr)


def deliver(ledger, key, command, resume):
    with admission(key), delivery_lock(key, nested=False) as fd:
        if not command and not resume:
            return heal(ledger,key,fd)
        require(command, '请提供整合命令')
        task = reviewed(ledger, key)
        assurance('gate', task)
        dependency_gate(task, snapshot(ledger))
        replanning = state_model.replan(task, snapshot(ledger), common.parent)

        repair_base.verify_inputs(task)
        stage = integration(task)
        require((stage == 'integrated' and resume) or replanning['decision'] != 'hold',
                f'replan hold: 主目录冲突或未提交改动，原执行 Agent 运行 reconcile {key} 后重新核对')
        require(stage != 'partial', f'已有部分整合，运行 deliver {key} 自动应用净增量')
        require(stage != 'inspect', f'主目录补丁冲突，保留双方改动，原执行 Agent 运行 reconcile {key}')
        require(not resume or stage == 'integrated', '主目录未完整整合，禁止跳过整合')
        require(resume or stage != 'integrated', '已整合，核实后用 deliver --resume 跳过重复整合')
        env = {**os.environ, policy.env + '_DELIVERY_TASK': key,
               policy.env + '_DELIVERY_FD': str(fd), policy.env + '_INTEGRATION': stage}
        raise SystemExit(subprocess.run(command, pass_fds=(fd,), env=env).returncode)


def collect_receipt(ledger, key, fresh=False):
    with admission(key), delivery_lock(key):
        task = reviewed(ledger, key)
        assurance('final', task)
        if (not fresh and policy.prefix=='mobile' and not task.get('simulators')
                and (task.get('assurance') or {}).get('review')!='enforce'):
            link=matching_build(task,snapshot(ledger))
            if link:
                print(json.dumps(dict(build_link=link,next='核实本任务功能和UI，使用 done --viewed --functional 和 --ui'),ensure_ascii=False))
                return
        dependency_gate(task,snapshot(ledger))
        receipt = policy.collect(task, common)
        with sqlite3.connect(ledger) as db:
            db.execute('BEGIN IMMEDIATE')
            require(reviewed(ledger, key) == task, '任务已变化，未登记回执')
            runtime.guard(common, policy.prefix, policy.command)
            assurance('final', task)
            task[policy.receipt] = receipt
            if task.get('smart_id'):
                save(db,task)
            else:
                db.execute('INSERT INTO events(id,data) VALUES (?,?)', (key, json.dumps(task)))
        print(json.dumps(receipt, ensure_ascii=False))


def activate(task, tasks, active, revision, continuation=False, db=None, observed=None):
    dependency_gate(task, tasks)
    missing = pending(task, tasks)
    require(not missing, '依赖未完成 ' + ', '.join(missing))
    original = task.get('base')
    reserve(task, revision, active)
    if original:
        require_ancestor(original, task['base'], '基线未包含原计划提交')
    code = [d['id'] for d in state_model.dependency_records(task) if d['kind']=='code']
    for dep in dict.fromkeys(code + task.get('behind', [])):
        if tasks[dep]['state'] == 'done' and tasks[dep]['scope']:
            require(dependency_present(tasks[dep], task['base']), '基线未包含依赖提交 ' + dep)
    if task.get('reuse'):
        previous = tasks[task['reuse']]
        latest = next(t for t in reversed(tasks.values()) if t['state'] == 'done' and t['scope']
                      and t['thread'] == previous['thread'] and t['directory'] == previous['directory']
                      and branch(t) == branch(previous))
        task['worker_count'] = guard_worker(dict(latest,route='reuse'))
        require(task['base'] == reuse_head(latest), '续派基线不匹配')
        if task.get('route_check') and not task.get('recovered_work'):
            if db is None:  # Legacy release uses its own standby/wake protocol.
                clean_start(dict(latest, base=reuse_head(latest)))
            else:
                fresh = {}
                with preflight_read(db):
                    require(availability(latest, tasks, observed, fresh) == 'idle'
                            and fresh.get('routed_turn') == task.get('routed_turn'), '桌面状态或上轮变化，停止复用')
            require(task.get('reason_override') or not match(tasks, latest, task['scope'], task['goal'])['risks'],
                    '需复核最新交付并提供复用理由')
            moved = git('rev-parse', 'HEAD', cwd=latest['directory']) != reuse_head(latest)
            if moved or drift(latest['directory'], task['scope']):
                require(db is not None, '基线与主目录不一致，需复核')
                with delivery_lock(task['id'], nested=False):
                    sync = sync_baseline(db, tasks, latest, task['scope'], observed, task.get('routed_turn'))
                task.update(base=sync['base'], synced=sync['paths'])
        task['reuse'] = latest['id']
        bind(task, latest['thread'], latest['directory'], active, continuation)


def save(db, task):
    # receipt_probe extracts this function into a locked, dependency-free
    # process.  Keep that compatibility path while normal writes use the
    # durable lifecycle projection.
    model = globals().get('state_model')
    previous = latest_tasks(db).get(task['id']) if model is not None else None
    stored = task
    if model is not None:
        # Keep the authoritative legacy event wire-compatible with the Go
        # reader.  Lifecycle facts live in a side table, so old/native writers
        # can continue appending events without being rewritten.
        db.execute('CREATE TABLE IF NOT EXISTS task_lifecycle (id TEXT PRIMARY KEY, data TEXT)')
        row = db.execute('SELECT data FROM task_lifecycle WHERE id=?', (task['id'],)).fetchone()
        if row:
            saved = json.loads(row[0])
            previous = dict(previous or {}, lifecycle=saved.get('lifecycle'),
                            lifecycle_history=saved.get('lifecycle_history', []))
        model_task = dict(task)
        model.enrich(model_task, previous)
        try:
            model.validate(model_task, previous)
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
        db.execute('INSERT OR REPLACE INTO task_lifecycle(id,data) VALUES (?,?)',
                   (task['id'], json.dumps({'lifecycle': model_task['lifecycle'],
                                            'lifecycle_history': model_task['lifecycle_history']})))
        stored = dict(task)
        stored.pop('lifecycle', None)
        stored.pop('lifecycle_history', None)
    if stored.get('smart_id') and model is not None:
        from .smart import save_acceptance
        return save_acceptance(db, stored, common, policy.prefix)
    db.execute('INSERT INTO events(id,data) VALUES (?,?)', (task['id'], json.dumps(stored)))


def message(task):
    output = StringIO()
    with redirect_stdout(output):
        prompt(task)
    return output.getvalue()


def release(db, finished):
    # Only a previously authorized follow-up may run without a new coordinator decision.
    tasks = latest_tasks(db)
    result = dict(finished, ready=[])
    for key, queued in tasks.items():
        if queued['state'] != 'waiting' or pending(queued, tasks):
            continue
        if not queued.get('follow') or finished['id'] not in queued['after'] + queued.get('behind', []):
            result['ready'].append(key)
            continue
        candidate = queued.copy()
        previous = tasks[queued['reuse']]
        owner = previous['thread']
        same = owner == os.environ.get('CODEX_THREAD_ID')
        try:
            active = [t for t in tasks.values() if t['state'] not in ('waiting', 'done', 'cancel')]
            latest = next(t for t in reversed(tasks.values()) if t['state'] == 'done' and t['scope']
                          and t['thread'] == owner and t['directory'] == previous['directory']
                          and branch(t) == branch(previous))
            activate(candidate, tasks, active, reuse_head(latest), continuation=same)
        except (SystemExit, OSError, subprocess.CalledProcessError, StopIteration) as exc:
            queued['hold'] = '待核查 ' + str(exc)[:140]
            save(db, queued)
            result['ready'].append(key)
            continue
        if candidate.get('standby') and not reserved(candidate):
            result['ready'].append(key)
            continue
        if same or candidate.get('standby'):
            candidate['delivery'] = 'continue'
            if same:
                try:
                    result['continue'] = message(candidate)
                except SystemExit as exc:
                    queued['hold'] = str(exc)
                    save(db,queued)
                    result['ready'].append(key)
                    continue
            else:
                result.setdefault('standby', []).append(key)
        else:
            candidate['released_by'] = finished['id']
            result.setdefault('wake', []).append(key)
        save(db, candidate)
        tasks[key] = candidate
    return result


def delivery_guard(ledger):
    """Pin one command's initial ledger, writer authorization and coordinator across desktop waits."""
    original = ledger.lstat()
    stamp = os.environ.get('SUPER_CODEX_PIN', '')
    role = authority(ledger)

    def verify():
        try:
            require(not ledger.is_symlink() and ledger.is_file() and os.path.samestat(original, ledger.lstat())
                    and runtime.verified_pilot(common, policy.prefix)[1] == stamp
                    and authority(ledger) == role and not role.get('pending'),
                    '台账、权限或总指挥已变化，仅可只读诊断')
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            raise SystemExit('项目版本、适配或台账待核，仅可只读诊断') from None
    verify()
    return verify


def transition(ledger, task, expected, state, verify, **details):
    verify()
    with sqlite3.connect(ledger.as_uri()+'?mode=rw', uri=True) as db:
        db.execute('BEGIN IMMEDIATE')
        verify()
        current = latest_tasks(db)[task['id']]
        if any(current.get(k) != task.get(k) for k in ('thread','directory','dispatch_id')):
            return False
        if state == 'sent':
            require(not known_turn(db, task, details['turn_id']), '投递轮次已使用，禁止重发')
        # A fast recipient can claim before turn/start returns the turn ID.
        if (state == 'sent' and current.get('delivery') == 'claimed'
                and current.get('dispatch_id') == task['dispatch_id']
                and current['state'] in ('running', 'review', 'blocked', 'done')):
            # Local review can finish before the sender receives its turn ID.
            if current.get('turn_id'):
                return current['turn_id'] == details.get('turn_id')
            verify()
            current.update(**details)
            save(db, current)
            return True
        if (current['state'] != 'running' or current.get('delivery') != expected
                or current.get('dispatch_id') != task['dispatch_id']):
            return False
        if state in ('sending', 'prepared'):
            require(current == task, '任务变化，停止投递')
            dependency_gate(current,latest_tasks(db))
            role = control(db)
            if not task.get('released_by') or os.environ.get('CODEX_THREAD_ID') in (role['current'], *role['retired']):
                coordinator(role)
            require(details['prepared_count'] == guard_worker(current), '生成提示时压缩次数变化')
            if current.get('rotation'):
                check_rotation(db, current,latest_tasks(db))
            clean_start(current)
            if current.get('route_check') and not current.get('recovered_work'):
                require(not drift(current['directory'], current['scope']), '派发前主目录变化，停止投递')
            require(guard_worker(current)==details['prepared_count'],'压缩次数已变，重新核对')
            if state == 'prepared':
                require(time.time() <= details['expires_at'], '桌面观察过期')
        verify()
        current.update(delivery=state, **details)
        save(db, current)
        return True


def send(ledger, key, expected=None, stop=None, observed=None):
    verify = delivery_guard(ledger)
    task = snapshot(ledger).get(key)
    require(task and task['state'] == 'running', '仅可投递已绑定的在办任务')
    target(task['thread'])
    before = task.get('delivery')
    if (expected is not None and task != expected) or (before != 'pending' and not ((expected or observed is not None) and before == 'native')):
        return dict(id=key, delivery=task.get('delivery', 'legacy'), skipped=True)
    if (task.get('route') in ('reuse','fork') and not task.get('released_by')
            and os.environ.get('CODEX_THREAD_ID')==authority(ledger)['current']):
        source = snapshot(ledger)[task.get('related') or task['reuse']]
        if worker_count(source)>=2:
            with sqlite3.connect(ledger) as db:
                db.execute('BEGIN IMMEDIATE')
                coordinator(control(db))
                tasks = latest_tasks(db)
                require(tasks[key]==task, '任务已变化，禁止重发')
                verify()
                fresh = convert_rotation(db,task,tasks)
                return dict(id=key,state='planned',route='rollover',base=fresh['base'],phase='reserved')
    submitted = False
    idle_turn = None
    try:
        with codex_desktop.checked(task) as (call, status):
            verify()
            pinned = task.get('idle_turn') or task.get('routed_turn')
            if pinned and pinned != status['turn_id']:
                return dict(id=key, delivery=before, skipped=True, reason='上轮已变，核对原会话，禁止重发')
            require(status['turn_id'], '无法核实上轮标识')
            if status['native_safe']:
                idle_turn = status.get('turn_id')
            if observed is not None:
                require(observation(task, observed) == 'idle', '桌面状态不明或忙碌')
                if status['status'] == 'notLoaded':
                    return native_request(ledger, task, status, observed, verify)
            if not status['idle']:
                raise ValueError('未确认桌面空闲 ' + status['status'])
            if stop and stop.is_set():
                return dict(id=key, delivery='stopped')
            count = guard_worker(task)
            text = message(task)
            if not transition(ledger, task, before, 'sending', verify, prepared_count=count):
                return dict(id=key, skipped=True)
            verify()
            reserved = snapshot(ledger).get(key)
            require(reserved == dict(task, delivery='sending', prepared_count=count),
                    '投递预留已变，禁止发送')
            submitted = True
            turn = codex_desktop.start(call, dict(task, idle_turn=status['turn_id']), text)
            require(transition(ledger, task, 'sending', 'sent', verify, turn_id=turn), '回执未写入，禁止重发')
            return dict(id=key, delivery='sent', turn_id=turn)
    except (Exception, SystemExit) as exc:
        state = 'uncertain' if submitted else 'native'
        if not submitted and isinstance(exc, codex_desktop.Mismatch):
            state = 'mismatch'
        reason = str(exc)[:160] or type(exc).__name__
        if before == 'native' and not submitted:
            return dict(id=key, delivery=before, reason=reason, skipped=True)
        changed = transition(ledger, task, 'sending' if submitted else before, state, verify, reason=reason, idle_turn=idle_turn)
        if not changed:
            return dict(id=key, skipped=True)
        result = dict(id=key, delivery=state, reason=reason)
        if idle_turn and state == 'native' and status['status'] == 'notLoaded':
            result.update(observe=dict(tool='list_threads', arguments=dict(limit=50)), threadId=task['thread'],
                          next=f'python3 {entry()} send {key} --desktop')
        return result


def integration(task):
    if task.get('integration_proof') and core_binary():
        return delta(task)[0]['status']
    if not task['scope']:
        return 'readonly'
    patch = subprocess.check_output(['git', 'diff', '--binary', '--no-renames', task['base'], task['head'], '--'])
    for options, status in [(['--reverse'], 'integrated'), ([], 'pending')]:
        if not subprocess.run(['git', 'apply', '--check', *options, '-'], input=patch,
                              stderr=subprocess.DEVNULL).returncode:
            return status
    if core_binary() and task.get('local_review'):
        try:
            return delta(task)[0]['status']
        except (SystemExit,OSError,subprocess.SubprocessError):
            pass
    return 'inspect'


def recover(ledger, key, probe):
    task = snapshot(ledger).get(key)
    require(task and task.get('thread'), '任务尚未绑定')
    if os.environ.get('CODEX_THREAD_ID') != authority(ledger)['current']:
        require_owner(task)
    target(task['thread'])
    info = {k: task[k] for k in ('id', 'state', 'delivery', 'turn_id', 'checkpoint', 'reason', 'blocked', 'rescue') if k in task}
    try:
        with codex_desktop.checked(task) as (_, status):
            info['desktop'] = status
    except Exception as exc:
        info['unavailable'] = str(exc)[:160]
    if not probe:
        try:
            with (common/f'{policy.prefix}-delivery.lock').open('rb') as lock:
                fcntl.flock(lock,fcntl.LOCK_SH | fcntl.LOCK_NB)
            info['lock']='free'
        except FileNotFoundError:
            info['lock']='free'
        except OSError:
            info['lock']='busy'
        if task['state'] in ('review', 'blocked') and task.get('head'):
            info['integration'] = integration(task)
            if task['state'] == 'review':
                check_review(task, diagnostic=True)
                if task['scope'] and 'local_review' not in task and 'panel' not in task:
                    info['review_required'] = True
                require(inspect(task) == (task['head'], task['paths'])
                        and not git('status', '--porcelain', cwd=task['directory']), '验收对象变化')
                info['review_token'] = review_token(task)
        info['next'] = {'mismatch': '目录或会话不匹配，停止派单', 'pending': '总指挥核对后 send', 'native': '核实原生状态后 desktop --prepare',
                        'continue': '原会话核对后 claim', 'claimed': '原会话核对进程、已验步骤再接续'}.get(
                            task.get('delivery'), '核对原线程本轮记录，禁止自动重发')
        if task['state'] != 'running':
            info['next'] = {'review': '先核对进程及整合结果，禁止重复整合',
                            'blocked': '解除阻塞后 resume'}.get(task['state'], '已结束')
    if not probe:
        info.update(recovery_plan(task,snapshot(ledger)))
    print(json.dumps(info, ensure_ascii=False))


def desktop(ledger, key, prepare):
    """Correlate a fresh, minimal list_threads observation without persisting chat content."""
    tasks = snapshot(ledger)
    item = tasks.get(key)
    require(item and item['state'] in ('waiting', 'running', 'review'), '仅限在办任务')
    waiting = item['state'] == 'waiting'
    owner = tasks.get(item.get('reuse')) if waiting else item
    require(owner and owner.get('thread'), '没有已绑定的目标')
    target(owner['thread'])
    if os.environ.get('CODEX_THREAD_ID') != owner['thread'] or prepare:
        coordinator(authority(ledger))
    try:
        row = json.load(sys.stdin)
        require(row['kind'] == 'codex' and row['hostId'] == 'local' and row['id'] == owner['thread']
                and Path(row['cwd']).resolve(strict=True) == Path(owner['directory'])
                and 0 <= time.time() - row['observed_at'] <= 30, '桌面观察过期或身份、目录不匹配')
    except (KeyError, ValueError, TypeError, OSError):
        raise SystemExit('缺少完整的桌面观察')
    with codex_desktop.checked(owner) as (_, status):
        idle = (row.get('status') == 'idle' and row.get('activeFlags', []) == []
                and status['native_safe'] and time.time() - row['observed_at'] <= 30)
    if not prepare:
        print(json.dumps(dict(desktop=row.get('status'), server=status['status'],
                              last_turn=status['last_turn'], eligible=idle)))
        return
    require(idle, '未确认桌面空闲，禁止投递')
    with sqlite3.connect(ledger) as db:
        db.execute('BEGIN IMMEDIATE')
        coordinator(control(db))
        fresh = latest_tasks(db)
        require(fresh[key] == item and fresh[owner['id']] == owner, '任务已变化')
        count = guard_worker(dict(owner,route='reuse') if waiting else owner)
        if item.get('rotation'):
            check_rotation(db, item,fresh)
        if waiting:
            require(item.get('follow') and owner['state'] == 'done' and not item.get('standby')
                    and pending(item, fresh) and all(fresh[k]['state'] != 'cancel' for k in item['after']),
                    '不能重复预留或前置已取消')
            occupied = [t for t in fresh.values() if t['state'] not in ('done', 'cancel')
                        and (t.get('thread') == owner['thread'] or t.get('directory') == owner['directory']
                             or reserved(t) and fresh[t['reuse']]['thread'] == owner['thread'])]
            require(not occupied, '目标会话或目录已占用')
            clean_start(dict(owner, base=reuse_head(owner)))
            item.update(standby='offered', expires=time.time() + 120)
            save(db, item)
            print(f"仅在 {owner['directory']} 运行 python3 {entry()} wait-ready {key}。"
                  "限时等待预派任务。只有返回启动词才可按词认领，超时、中断、失败即停，不重发。")
        else:
            require(item['state'] == 'running' and item.get('delivery') in ('pending', 'native'),
                    '禁止重复投递')
            clean_start(item)
            pinned = item.get('idle_turn') or item.get('routed_turn')
            require(status['turn_id'] and (not pinned or status['turn_id'] == pinned), '上轮已变，禁止投递')
            require(time.time() - row['observed_at'] <= 30, '桌面观察过期')
            if item.get('route_check') and not item.get('recovered_work'):
                require(not drift(item['directory'], item['scope']), '派发前主目录变化')
            item.update(delivery='prepared', native_token=item['dispatch_id'], prepared_count=count,
                        idle_turn=status['turn_id'], expires_at=row['observed_at'] + 30)
            save(db, item)
            prompt(item)


def wait_ready(ledger, key, seconds):
    require(1 <= seconds <= 900, '等待上限为 900 秒')
    with sqlite3.connect(ledger) as db:
        db.execute('BEGIN IMMEDIATE')
        tasks = latest_tasks(db)
        task = tasks.get(key)
        require(task and task.get('standby') == 'offered' and reserved(task), '没有预留或已开始等待')
        owner = tasks[task['reuse']]
        target(owner['thread'])
        require(os.environ.get('CODEX_THREAD_ID') == owner['thread']
                and Path.cwd() == Path(owner['directory']), '非绑定会话或工作树')
        require(task['state'] == 'waiting' or task.get('delivery') == 'continue', '任务已变化')
        guard_worker(dict(owner,route='reuse'))
        task.update(standby='waiting', wait_pid=os.getpid(), expires=time.time() + seconds)
        save(db, task)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        task = snapshot(ledger)[key]
        if task['state'] == 'running' and task.get('delivery') == 'continue':
            require(task['thread'] == owner['thread'] and task['directory'] == owner['directory'], '目标已变')
            clean_start(task)
            prompt(task)
            return
        require(task['state'] == 'waiting' and not task.get('hold'), '任务已取消或需人工核对')
        time.sleep(min(1, max(0, deadline - time.monotonic())))
    with sqlite3.connect(ledger) as db:
        db.execute('BEGIN IMMEDIATE')
        task = latest_tasks(db)[key]
        if task.get('wait_pid') == os.getpid() and task.get('delivery') == 'continue':
            require(task['thread'] == owner['thread'] and task['directory'] == owner['directory'], '目标已变')
            clean_start(task)
            prompt(task)
            return
        if task.get('wait_pid') == os.getpid() and task['state'] == 'waiting':
            task.update(standby='expired', expires=0)
            save(db, task)
    raise SystemExit('限时等待结束，未认领，保留待办且不自动补发')


def rescue(ledger, task, call, status, stop, verify):
    """Reserve one continuation before sending. Never retry an ambiguous submission."""
    key = task['id']
    token = str(uuid.uuid4())
    with delivery_lock(key, nested=False):
        with sqlite3.connect(ledger) as db:
            db.execute('BEGIN IMMEDIATE')
            coordinator(control(db))
            check_review(task)
            require(latest_tasks(db)[key] == task and integration(task) == 'integrated',
                    '断点已变或整合未确认')
            require(inspect(task) == (task['head'], task['paths'])
                    and not git('status', '--porcelain', cwd=task['directory']), '验收对象变化')
            if stop.is_set():
                return 'stopped'
            verify()
            task['rescue'] = dict(token=token, failed=status['turn_id'], state='sending')
            save(db, task)
        text = (f"仅恢复 {key} 已整合的验收断点。先在主目录 {common.parent} 运行 "
                f"python3 {entry()} claim-recovery {key} {token}，失败即停。"
                "核实原进程、已验步骤及证据，只补缺失验证，不重复整合。使用 deliver --resume 持锁，"
                "遵守项目验收规则，只在本会话交付。")
        try:
            verify()
            require(snapshot(ledger).get(key) == task,'恢复对象已变，停止投递')
            turn = codex_desktop.start(call, dict(task, dispatch_id=token, idle_turn=status['turn_id']), text)
            result = dict(state='sent', turn_id=turn)
        except Exception:
            result = dict(state='uncertain')
        with sqlite3.connect(ledger) as db:
            db.execute('BEGIN IMMEDIATE')
            current = latest_tasks(db)[key]
            verify()
            if current == task:
                if result['state'] == 'sent' and known_turn(db, task, result['turn_id']):
                    result = dict(state='uncertain')
                current['rescue'].update(result)
                save(db, current)
        return result['state']


def patrol_task(ledger, task, apply, stop):
    if task['state'] not in ('review', 'running'):
        return task['state']
    target(task['thread'])
    if task.get('rescue'):
        return '恢复已登记 ' + task['rescue']['state']
    if task.get('delivery') in ('sending', 'uncertain', 'prepared', 'continue'):
        return '原会话待核对，不重发'
    verify = delivery_guard(ledger) if apply else None
    with codex_desktop.checked(task) as (call, status):
        if task['state'] == 'running':
            if (task.get('released_by') and task.get('follow') and status['idle']
                    and (task.get('delivery') == 'pending' or
                         task.get('delivery') == 'native' and status['turn_id']
                         and task.get('idle_turn') == status['turn_id'])):
                if not apply:
                    return '待首次投递'
                return send(ledger, task['id'], expected=task, stop=stop)['delivery']
            return status['status'] + '/' + str(status['last_turn']) + '，不重发'
        point = task.get('checkpoint', {})
        completed = status.get('completed')
        if not (point.get('recoverable') and status['recoverable'] and task.get('turn_id')
                and status['turn_id'] == task['turn_id'] and completed
                and point['at'] <= completed and 60 <= time.time() - completed <= 3600):
            return status['status'] + '/' + str(status['last_turn']) + '，保留断点'
        if not apply:
            return '可核实断点'
        return rescue(ledger, task, call, status, stop, verify)


def patrol(ledger, args):
    import signal
    from threading import Event
    require(1 <= args.ticks <= 288 and 1 <= args.interval <= 3600, '巡检次数或间隔超出范围')
    require(not args.apply or args.ticks == 1 or args.interval >= 30, '自动巡检间隔至少 30 秒')
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    delays = {}
    with (common / f'{policy.prefix}-patrol.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('已有巡检运行')
        for index in range(args.ticks):
            if stop.is_set():
                break
            coordinator(authority(ledger))
            tasks = snapshot(ledger)
            report = {}
            for key, task in tasks.items():
                if stop.is_set():
                    break
                if task['state'] in ('done', 'cancel'):
                    continue
                failures, retry = delays.get(key, (0, 0))
                if index < retry:
                    report[key] = '退避'
                    continue
                try:
                    report[key] = patrol_task(ledger, task, args.apply, stop)
                    delays.pop(key, None)
                except (SystemExit, Exception) as exc:
                    report[key] = '待核实 ' + str(exc)[:120]
                    delays[key] = (failures + 1, index + min(2 ** (failures + 1), 16))
            print(json.dumps(dict(tick=index + 1, tasks=report), ensure_ascii=False), flush=True)
            if not report or index + 1 == args.ticks or stop.wait(args.interval):
                break


def finish_init(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='init_pending'").fetchone():
        return
    token, = db.execute('SELECT token FROM init_pending').fetchone()
    require(re.fullmatch('[a-f0-9]{32}', token), '初始化记录无效')
    folder = common / ('.init-' + token)
    paths = board.files(common, policy.prefix)
    require(folder.resolve() == folder and folder.is_dir(), '初始化暂存目录异常')
    sources = [folder/name for name in ('board','flag','ledger')]
    for src in sources:
        require(src.is_file() and not src.is_symlink(), '初始化暂存文件异常')
    require(sources[2].samefile(paths[2]), '初始化台账已变化')
    for src, dst in zip(sources[:2], paths[:2]):
        require(not os.path.lexists(dst) or (dst.is_file() and not dst.is_symlink()), '黑板路径异常')
        if not os.path.lexists(dst):
            os.link(src, dst)
        elif dst == paths[0]:
            require(dst.samefile(src), '已有其他黑板，停止初始化')
    db.execute('DROP TABLE init_pending')
    db.commit()
    for src in sources:
        src.unlink()
    folder.rmdir()


def mark_ledger():
    marker = common / (policy.prefix+'-ledger.bound')
    if not os.path.lexists(marker):
        try:
            marker.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            pass


def initialize(ledger):
    actor = os.environ.get('CODEX_THREAD_ID', '').strip()
    require(actor and actor == os.environ['CODEX_THREAD_ID'] and Path.cwd() == common.parent, '请在主目录由当前总指挥设置 CODEX_THREAD_ID')
    with board.switch_lock(common):
        fresh = not os.path.lexists(ledger)
        require(fresh or (ledger.is_file() and not ledger.is_symlink()), '台账路径异常')
        pending = None
        if fresh:
            require(not os.path.lexists(common / (policy.prefix+'-ledger.bound')), '已有台账记录，须先核实恢复')
            dbfile, flag, _ = board.files(common, policy.prefix)
            for path in (dbfile, flag):
                require(not os.path.lexists(path) or (path.is_file() and not path.is_symlink()), '黑板路径异常')
            token = uuid.uuid4().hex
            folder = common / ('.init-' + token)
            folder.mkdir(mode=0o700)
            staged = folder/'ledger'
            staged.touch(mode=0o600)
            if not dbfile.exists() and not flag.exists():
                pending = token
                board.enable(folder/'board', folder/'flag', fresh=True)
        else:
            staged = ledger
        with closing(sqlite3.connect(staged)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            state = control(db)
            if state['current']:
                coordinator(state)
            else:
                db.execute('CREATE TABLE IF NOT EXISTS events (id TEXT, data TEXT, at TEXT DEFAULT CURRENT_TIMESTAMP)')
                require(not latest_tasks(db), '已有任务，拒绝重新指定总指挥')
                state['current'] = actor
                db.execute('CREATE TABLE IF NOT EXISTS coordinator (id INTEGER PRIMARY KEY, data TEXT)')
                db.execute('INSERT INTO coordinator VALUES (1,?)', (json.dumps(state),))
                if pending:
                    db.execute('CREATE TABLE init_pending(token TEXT)')
                    db.execute('INSERT INTO init_pending VALUES (?)', (pending,))
        if fresh:
            os.link(staged,ledger)
            if not pending:
                staged.unlink()
                folder.rmdir()
        with closing(sqlite3.connect(ledger)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            coordinator(control(db))
            finish_init(db)
        mark_ledger()
    print(json.dumps(state))


def main(project=Policy):
    global protected, common, policy
    policy = project
    from .smart import intercept
    if intercept(sys.argv[1:],policy.prefix):
        return
    if len(sys.argv) > 1 and sys.argv[1] in ('health','inspection-v2','route-check','resource-preview','v2-status','receipt-check'):
        from readonly_release import run
        return run(sys.argv[1], sys.argv[2:], adapter=policy.prefix)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('upgrade')
    commands.add_parser('core-status')
    independent = commands.add_parser('assurance')
    independent.add_argument('step')
    independent.add_argument('id')
    inspection_cmd = commands.add_parser('inspection')
    inspection_cmd.add_argument('--since',type=int,default=0)
    inspection_cmd.add_argument('--all',action='store_true')
    inspection_cmd.add_argument('--marker')
    status_cmd = commands.add_parser('task-status', allow_abbrev=False)
    status_cmd.add_argument('id')
    plan_cmd = commands.add_parser('integration-plan', allow_abbrev=False)
    plan_cmd.add_argument('id')
    drift_cmd = commands.add_parser('drift-diagnosis', allow_abbrev=False)
    drift_cmd.add_argument('id')
    replan_cmd = commands.add_parser('replan', allow_abbrev=False)
    replan_cmd.add_argument('id')
    commands.add_parser('integration-queue', allow_abbrev=False)
    commands.add_parser('dependency-graph', allow_abbrev=False)
    prepare_integration = commands.add_parser('integration-prepare', allow_abbrev=False)
    prepare_integration.add_argument('id')
    apply_integration = commands.add_parser('integration-apply', allow_abbrev=False)
    apply_integration.add_argument('id')
    apply_integration.add_argument('token')
    record=commands.add_parser('record-failures',allow_abbrev=False)
    record.add_argument('id')
    record.add_argument('--event',required=True,type=int)
    record.add_argument('--cases',required=True,nargs='+')
    record.add_argument('--evidence',required=True)
    record.add_argument('--tests-only',action='store_true')
    prepare=commands.add_parser('repair-base',allow_abbrev=False)
    prepare.add_argument('id')
    prepare.add_argument('--inputs',required=True,nargs='+')
    prepare.add_argument('--source',required=True,nargs='+')
    prepare.add_argument('--apply')
    group=commands.add_parser('coordinate')
    group.add_argument('id')
    group.add_argument('targets',nargs='+')
    check=commands.add_parser('recheck',allow_abbrev=False)
    check.add_argument('id')
    check.add_argument('--send',action='store_true')
    board.options(commands.add_parser('board'))
    commands.add_parser('review-stats').add_argument('--labels', type=Path)
    supplement = commands.add_parser('supplement')
    supplement.add_argument('id')
    resolve = commands.add_parser('resolve-fork')
    resolve.add_argument('id')
    resolve.add_argument('ticket')
    resolve.add_argument('--failed', action='store_true')
    resolve.add_argument('--reviewed-head')
    retry = commands.add_parser('retry-fork')
    retry.add_argument('id')
    retry.add_argument('ticket')
    retry.add_argument('evidence')
    swap = commands.add_parser('handoff')
    swap.add_argument('step', choices=('reserve', 'offer', 'accept'))
    swap.add_argument('thread', nargs='?')
    sync = commands.add_parser('sync')
    sync.add_argument('id')
    sync.add_argument('--desktop', action='store_true')
    sync.add_argument('--scope', nargs='+', required=True)
    lookup = commands.add_parser('candidates')
    lookup.add_argument('--desktop', action='store_true')
    lookup.add_argument('--goal', required=True)
    lookup.add_argument('--scope', nargs='+', required=True)
    withdraw = commands.add_parser('withdraw')
    withdraw.add_argument('id')
    withdraw.add_argument('evidence')
    commands.add_parser('list')
    commands.add_parser('brief')
    commands.add_parser('unread')
    ack = commands.add_parser('ack')
    ack.add_argument('event_id', type=int)
    ack.add_argument('--request-id')
    if policy.initial is None:
        commands.add_parser('init')
    if policy.command:
        collect=commands.add_parser(policy.command)
        collect.add_argument('id')
        collect.add_argument('--fresh',action='store_true')
    receipt = commands.add_parser('receipt')
    receipt.add_argument('id')
    receipt.add_argument('token')
    confirm = commands.add_parser('confirm-native')
    confirm.add_argument('id')
    confirm.add_argument('token')
    confirm.set_defaults(desktop=True)
    recover_cmd = commands.add_parser('recover-binding', allow_abbrev=False)
    for field in ('id','thread','head','ticket','evidence'):
        recover_cmd.add_argument(field)
    recover_cmd.add_argument('directory', type=Path)
    recover_cmd.add_argument('--include', nargs='+', default=[])
    arrival = commands.add_parser('arrive')
    arrival.add_argument('id')
    arrival.add_argument('ticket')
    rotation = commands.add_parser('rollover')
    rotation.add_argument('id')
    operation = rotation.add_mutually_exclusive_group()
    operation.add_argument('--create',action='store_true')
    operation.add_argument('--retry', nargs=2,metavar=('TOKEN','EVIDENCE'))
    commands.add_parser('desktop-target').add_argument('id')
    sender = commands.add_parser('send')
    sender.add_argument('id')
    sender.add_argument('--desktop', action='store_true')
    for name in ('probe', 'recover', 'audit'):
        commands.add_parser(name).add_argument('id')
    timer = commands.add_parser('patrol')
    timer.add_argument('--ticks', type=int, default=1)
    timer.add_argument('--interval', type=int, default=300)
    timer.add_argument('--apply', action='store_true')
    rescue_claim = commands.add_parser('claim-recovery')
    rescue_claim.add_argument('id')
    rescue_claim.add_argument('token')
    native = commands.add_parser('desktop')
    native.add_argument('id')
    native.add_argument('--prepare', action='store_true')
    wait = commands.add_parser('wait-ready')
    wait.add_argument('id')
    wait.add_argument('--seconds', type=int, default=600)
    commands.add_parser('reconcile', allow_abbrev=False).add_argument('id')
    delivery = commands.add_parser('deliver')
    delivery.add_argument('--resume', action='store_true')
    delivery.add_argument('id')
    delivery.add_argument('command', nargs=argparse.REMAINDER)
    for name in ['plan', 'activate', 'prompt', 'watch', 'claim', 'bind', 'review', 'checkpoint', 'blocked', 'resume', 'done', 'cancel']:
        cmd = commands.add_parser(name, allow_abbrev=False)
        cmd.add_argument('id')
        cmd.add_argument('--request-id')
        if name == 'plan':
            cmd.add_argument('--risk',choices=['high','scenario','decision','outside'])
            cmd.add_argument('--repair-for',nargs='+')
            cmd.add_argument('--auto-recheck',action='store_true')
            cmd.add_argument('--reason')
            start = cmd.add_mutually_exclusive_group()
            start.add_argument('--base')
            start.add_argument('--reuse', metavar='OWNER_TASK')
            start.add_argument('--follow', metavar='OWNER_TASK')
            cmd.add_argument('--after', nargs='+')
            cmd.add_argument('--dependency', nargs=2, action='append', metavar=('KIND', 'ID'))
            for key in ['goal', 'accept']:
                cmd.add_argument('--' + key, required=True)
            mode = cmd.add_mutually_exclusive_group(required=True)
            mode.add_argument('--scope', nargs='+')
            mode.add_argument('--readonly', action='store_true')
        if name == 'activate':
            cmd.add_argument('--reason')
            cmd.add_argument('--base', required=True)
        if name in ('plan', 'activate', 'bind'):
            cmd.add_argument('--send', action='store_true')
            cmd.add_argument('--desktop', action='store_true')
        if name == 'bind':
            cmd.add_argument('--ticket')
            cmd.add_argument('thread')
            cmd.add_argument('directory', type=Path)
        if name == 'done':
            cmd.add_argument('--regression')
            policy.options(cmd)
            if policy.prefix=='mobile':
                cmd.add_argument('--functional')
                cmd.add_argument('--ui')
        if name == 'checkpoint':
            cmd.add_argument('token')
            cmd.add_argument('verified')
            cmd.add_argument('next_step')
            cmd.add_argument('--recoverable', action='store_true')
        if name == 'blocked':
            cmd.add_argument('--needs-user', metavar='QUESTION')
            cmd.add_argument('--kind', choices=sorted(set(state_model.ISSUE_NEXT)-{'none'}))
        if name in ('review', 'done', 'blocked', 'resume', 'cancel'):
            cmd.add_argument('evidence')
    args = parser.parse_args()
    if getattr(args, 'request_id', None):
        require(os.getenv('CODEX_REQUEST_ID', args.request_id) == args.request_id, '请求号冲突')
        os.environ['CODEX_REQUEST_ID'] = args.request_id
    if args.action == 'blocked' and args.needs_user is not None:
        args.needs_user = args.needs_user.strip()
        require(0 < len(args.needs_user) <= 100 and args.kind != 'acceptance_deferred',
                '需要用户决定的具体问题须为 1–100 字，不能用于延后验收')
    if args.action in ('upgrade','core-status'):
        print(json.dumps(runtime.upgrade() if args.action=='upgrade' else runtime.status(),ensure_ascii=False))
        return
    common = Path(git('rev-parse', '--git-common-dir')).resolve()
    action = args.action
    ledger = common / f'{policy.prefix}-dispatch.sqlite3'
    runtime.guard(common, policy.prefix, action)
    if action == 'assurance':
        binary = core_binary()
        require(binary, '需要已校验核心')
        raise SystemExit(subprocess.run([binary,'core','--prefix',policy.prefix,action,args.step,args.id]).returncode)
    if policy.prefix == 'agent' and any(os.path.lexists(common/('mobile-'+suffix))
                                        for suffix in ('dispatch.sqlite3','pilot.json','ledger.bound')) and action not in runtime.READS:
        require(False, '项目写入须使用适配入口')
    if policy.prefix in ('agent','mobile') and action not in (
            'brief','tasks','task-status','list','unread','inspection','dependency-graph','integration-plan',
            'integration-queue','replan','drift-diagnosis','watch','audit'):
        require(core_binary(), '核心缺失或未校验，禁止写入')
    board_first = common / (policy.prefix+'-board.preledger')
    bound = common / (policy.prefix+'-ledger.bound')
    if action == 'board' and args.op:
        try:
            fresh_board = (policy.initial and args.op in ('on','off') and not os.path.lexists(ledger)
                           and not os.path.lexists(bound) and not os.path.lexists(board_first)
                           and not any(common.glob(policy.prefix+'-board.*')))
            role = authority(ledger) if args.op == 'add' else None
            result = board.command(common, policy.prefix, role, args)
            if fresh_board:
                board_first.touch(mode=0o600, exist_ok=False)
            print(result)
        except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
            raise SystemExit(str(exc) if type(exc) is ValueError else '黑板不可用或来源无效') from None
        return
    if action == 'review-stats':
        labels = json.loads(args.labels.read_text(), object_pairs_hook=reviewer.unique) if args.labels else {}
        print(json.dumps(reviewer.stats(snapshot(ledger), labels)))
        return
    if action == 'init':
        return initialize(ledger)
    coordinator_only = smart_transition = False
    if os.path.lexists(ledger):
        require(ledger.is_file() and not ledger.is_symlink() and ledger.stat().st_size > 0, '台账异常，仅可核实恢复')
        with closing(sqlite3.connect(ledger.as_uri()+'?mode=ro', uri=True)) as existing:
            tables = {row[0] for row in existing.execute("select name from sqlite_master where type='table'")}
            if action in ('blocked','resume') and 'smart_routes' in tables:
                smart_transition = existing.execute('SELECT 1 FROM smart_routes WHERE id=?', (args.id,)).fetchone() is not None
            # A legacy adapter may persist its initial role before the first
            # plan. An altered schema or any sign of past work is not bootstrap.
            coordinator_only = (action=='plan' and policy.initial and tables=={'coordinator'}
                                and not os.path.lexists(bound)
                                and existing.execute('pragma schema_version').fetchone()==(1,)
                                and existing.execute('select count(*) from coordinator').fetchone()==(1,)
                                and control(existing)==control_default())
            if 'coordinator' in tables and action not in runtime.READS:
                require(existing.execute('select count(*) from coordinator where id=1').fetchone()==(1,),
                        '总指挥记录缺失，须核实恢复')
            require('events' in tables or coordinator_only, '任务历史缺失，禁止创建空表')
    elif action not in runtime.READS and action not in ('candidates','board'):
        known_fresh = ((board_first.is_file() and not board_first.is_symlink()) or
                       (not any(common.glob(policy.prefix+'-*.enabled')) and
                        not os.path.lexists(common/(policy.prefix+'-board.sqlite3'))))
        require(policy.initial and action in ('plan','handoff') and known_fresh and not os.path.lexists(bound),
                '台账缺失，须先核实恢复或初始化')
    role = authority(ledger)
    require(role['current'], '请先在主目录执行 init')
    protected = {role['current'], *role['retired']}
    if go_control_command(ledger, args):
        return
    observed = checked_input() if getattr(args, 'desktop', False) else None
    if action in ('candidates', 'sync'):
        require(Path.cwd() == common.parent, '请在主目录执行')
        require(all(Path(x).parts and not Path(x).is_absolute() and '..' not in Path(x).parts
                    and str(Path(x)) == x for x in args.scope), '范围无效')
        if action == 'candidates':
            os.environ['GIT_OPTIONAL_LOCKS'] = '0'
            matched = go_read('matches', dict(goal=args.goal,scope=args.scope)) if ledger.exists() else None
            if matched:
                batch = json.loads(matched)
                tasks = {t['id']:t for t in batch['items']}
                _candidate_scores.update({id(tasks[k]):v for k,v in batch['scores'].items()})
            else:
                tasks = snapshot(ledger)
            try:
                print(json.dumps(candidates(tasks,args.scope,args.goal,observed),ensure_ascii=False))
            finally:
                _candidate_scores.clear()
            return
    if action == 'receipt':
        raw = sys.stdin.read()
        binary = core_binary()
        if binary and persisted_role(ledger):
            coordinator(role)
            try:
                result = subprocess.run([binary, 'dispatch-receipt', common, policy.prefix, args.id, args.token],
                                        input=raw, capture_output=True, text=True, timeout=8)
            except (OSError, subprocess.SubprocessError):
                raise SystemExit('回执状态待核，禁止重复投递') from None
            require(result.returncode == 0, result.stderr.strip() or '回执状态待核，禁止重复投递')
            print(result.stdout.strip())
            return
        try:
            args.reply = codex_desktop.parse_receipt(raw)
        except (ValueError, RecursionError):
            args.reply = None
    managing = action in ('recover-binding', 'resolve-fork', 'rollover','desktop-target', 'confirm-native', 'receipt', 'supplement', 'retry-fork', 'sync', 'withdraw', 'plan', 'activate', 'bind', 'prompt', 'send', 'ack', 'integration-apply')
    if managing:
        coordinator(role)
        if action in ('plan', 'send', 'activate', 'bind'):
            print(notice(role), file=sys.stderr)
    if action in ('inspection','coordinate','recheck','record-failures','repair-base'):
        os.environ['GIT_OPTIONAL_LOCKS']='0'
        require(Path.cwd()==common.parent,'请在主目录核查')
        if action=='repair-base':
            result=repair_base.prepare(ledger,args)
        elif action=='inspection':
            result=coordination.report(ledger,args.since,args.all,args.marker)
            if policy.prefix == 'mobile':
                from .field import annotate
                annotate(result, common)
        else:
            coordinator(role)
            if action=='record-failures':
                with delivery_lock(args.id,nested=False),sqlite3.connect(ledger) as db:
                    db.execute('BEGIN IMMEDIATE')
                    coordinator(control(db))
                    result=coordination.record_failures(db,latest_tasks(db),args)
            elif action=='coordinate':
                with delivery_lock(args.id,nested=False),sqlite3.connect(ledger) as db:
                    db.execute('BEGIN IMMEDIATE')
                    coordinator(control(db))
                    tasks=latest_tasks(db)
                    fix=tasks.get(args.id)
                    require(not fix or fix.get('route')!='smart','智能单的修复目标须在计划时固定')
                    before=digest(fix)
                    result=coordination.coordinate(tasks,fix,args.targets)
                    if before!=digest(fix):
                        save(db,fix)
            else:
                result=coordination.recheck(ledger,args.id,args.send)
        print(json.dumps(result,ensure_ascii=False))
        return
    if action in ('task-status', 'integration-plan', 'drift-diagnosis', 'replan',
                  'integration-queue', 'dependency-graph'):
        require(Path.cwd() == common.parent, '请在主目录核查')
        tasks = snapshot(ledger)
        if action in ('integration-queue', 'dependency-graph'):
            if action == 'dependency-graph':
                result = state_model.dependency_graph(tasks)
            else:
                result = state_model.integration_queue(tasks, common.parent)
            print(json.dumps(result, ensure_ascii=False))
            return
        task = tasks.get(args.id)
        require(task, '未知任务')
        with sqlite3.connect(ledger.as_uri() + '?mode=ro', uri=True) as lifecycle_db:
            row = None
            if lifecycle_db.execute("SELECT 1 FROM sqlite_master WHERE name='task_lifecycle'").fetchone():
                row = lifecycle_db.execute(
                    "SELECT data FROM task_lifecycle WHERE id=?", (args.id,)).fetchone()
        if row:
            task.update(json.loads(row[0]))
        # Native writers append authoritative events without updating this projection.
        projection = task.get('lifecycle', {})
        if (projection.get('state') != state_model._state(task) or
                projection.get('evidence') != state_model._evidence(dict(task, legacy_state=task['state']))):
            task = state_model.enrich(task, task)
        if action == 'task-status':
            result = dict(id=args.id, legacy_state=task.get('state'),
                          lifecycle=task.get('lifecycle'),
                          lifecycle_history=task.get('lifecycle_history', []),
                          dependencies=state_model.dependency_report(task, tasks))
            result.update(state_model.issue_projection(task, coordination.cases(task)))
            if policy.prefix == 'mobile':
                from .field import annotate
                annotate(result, common, task)
            if task['state'] == 'blocked':
                integration_state = recovery_plan(task, tasks).get('delta', {}).get('status','unknown')
                result['integration'] = integration_state
                result.update(state_model.issue_projection(task, coordination.cases(task), integration_state))
            if observed_work := unbound_work(task):
                result['observed_work'] = observed_work
            if task.get('recovered_work'):
                result['recovered_work'] = task['recovered_work']
        elif action == 'integration-plan':
            result = state_model.integration_plan(task, tasks, common.parent)
        elif action == 'replan':
            result = state_model.replan(task, tasks, common.parent)
        else:
            result = state_model.drift_diagnosis(task, common.parent)
        print(json.dumps(result, ensure_ascii=False))
        return
    if action == 'integration-prepare':
        integration_command(args.id)
        return
    if action == 'integration-apply':
        integration_command(args.id, args.token)
        return
    if action == 'desktop-target':
        tasks = snapshot(ledger)
        target_task = tasks.get(args.id)
        require(target_task, '未知目标任务')
        if target_task.get('related') and not target_task.get('thread'):
            target_task = tasks[target_task['related']]
        count = codex_desktop.worker_compactions(target_task) if target_task.get('thread') and target_task['scope'] else None
        print(json.dumps(dict(threadId=target_task.get('thread'), worker_count=count)))
        return
    if action == 'patrol':
        return patrol(ledger, args)
    if action == 'desktop':
        return desktop(ledger, args.id, args.prepare)
    if action == 'wait-ready':
        return wait_ready(ledger, args.id, args.seconds)
    if action == 'send':
        print(json.dumps(send(ledger, args.id, observed=observed), ensure_ascii=False))
        return
    if action=='audit':
        require(Path.cwd()==common.parent,'请在主目录核查')
        os.environ['GIT_OPTIONAL_LOCKS']='0'
        tasks=snapshot(ledger)
        t=tasks.get(args.id)
        require(t,'未知任务')
        result=recovery_plan(t,tasks)
        if t['state']=='done' and t.get('scope') and t.get('directory'):
            try:
                tip,paths,proof=reconcile(tasks,t)
                result.update(tip=tip,paths=paths,proof=proof,requires='同步时重新核实所有权、空闲和交付锁')
            except (SystemExit,OSError,subprocess.SubprocessError) as exc:
                result['drift']=str(exc)[:160]
        print(json.dumps(result,ensure_ascii=False))
        return
    if action in ('probe', 'recover'):
        os.environ['GIT_OPTIONAL_LOCKS']='0'
        return recover(ledger, args.id, action == 'probe')
    if action == policy.command:
        return collect_receipt(ledger, args.id,args.fresh)
    if action == 'reconcile':
        tasks = snapshot(ledger)
        task = tasks.get(args.id)
        require(task, '未知任务')
        require_owner(task)
        dependency_gate(task, tasks)
        binary = core_binary()
        require(binary, '请先 upgrade 核心')
        raise SystemExit(subprocess.run([binary,'core','--prefix',policy.prefix,'reconcile',args.id]).returncode)
    if action == 'deliver':
        return deliver(ledger, args.id, args.command, args.resume)
    if action == 'brief':
        return brief(ledger)
    if action in ('board','list') and not ledger.exists():
        return
    if action == 'list' and ledger.exists():
        rows = go_read('tasks')
        if rows:
            print(git('-c', 'core.quotePath=false', 'worktree', 'list'))
            for item in json.loads(rows):
                print(json.dumps(item,ensure_ascii=False))
            return
    # Smart acceptance belongs to the original coordinator. Numbered retries
    # must also use the acceptance transaction, never the worker transition.
    if action in ('ack','blocked','resume') and not smart_transition and go_transition(ledger,args):
        return
    if action == 'unread':
        for item in unread(snapshot(ledger)):
            print(json.dumps({k: item[k] for k in ('event_id', 'id', 'head', 'done')}, ensure_ascii=False))
        return
    if action == 'watch':
        return watch(ledger, args.id)
    lock = delivery_lock(args.id) if action in ('recover-binding', 'sync', 'done', 'withdraw', 'resume', 'blocked', 'cancel') else nullcontext()
    if action == 'handoff':
        from .smart import selected
        if selected(common,policy.prefix):
            from .route_flow import lock as role_lock
            lock = role_lock(common / (policy.prefix+'-route-owner.lock'))
    fresh = not ledger.exists() and policy.initial and action in ('plan','handoff')
    uri = ledger.as_uri() + ('?mode=rwc' if fresh else '?mode=rw')
    with lock, sqlite3.connect(uri, uri=True, timeout=1) as db:
        try:
            db.execute('BEGIN IMMEDIATE')
        except sqlite3.OperationalError as exc:
            if 'locked' in str(exc):
                raise SystemExit('资源等待，台账写锁忙，未执行') from None
            raise
        if managing:
            coordinator(control(db))
        if coordinator_only:
            require(not os.path.lexists(bound) and db.execute('pragma schema_version').fetchone()==(1,)
                    and control(db)==control_default(), '初始身份已变化，须核实台账')
        if fresh or coordinator_only:
            db.execute('CREATE TABLE IF NOT EXISTS events (id TEXT, data TEXT, at TEXT DEFAULT CURRENT_TIMESTAMP)')
            db.execute('CREATE INDEX IF NOT EXISTS events_by_task ON events(id)')
            db.execute("CREATE INDEX IF NOT EXISTS by_thread ON events(json_extract(data,'$.thread'))")
            db.commit()
            db.execute('BEGIN IMMEDIATE')
            if managing:
                coordinator(control(db))
        if policy.initial and action in ('plan','handoff'):
            mark_ledger()
        role = control(db)
        protected = {role['current'], *role['retired']}
        if action == 'handoff':
            print(json.dumps(handoff(db, args)))
            return
        tasks = latest_tasks(db)
        if action == 'ack':
            matches = [t for t in tasks.values() if t.get('event_id') == args.event_id]
            require(len(matches) <= 1, '完成事件归属不唯一')
            task = matches[0] if matches else None
            require(task and task['state'] == 'done', '未知完成事件')
            operation, prior = requests.begin(db, ledger, args, task['id'], task, observed)
            if prior:
                print(json.dumps(prior))
                return
            if not task.get('acked'):
                task['acked'] = True
                db.execute('INSERT INTO events(id,data) VALUES (?,?)', (task['id'], json.dumps(task)))
            requests.record(db, operation, task)
            db.commit()
            print('已确认', args.event_id, task['id'])
            return
        if action == 'board':
            for item in tasks.values():
                state = item['state']
                if state in ('done', 'cancel'):
                    continue
                note = item.get('thread', '')
                if state == 'waiting':
                    note = waiting_note(item, tasks)
                if state == 'blocked':
                    note += ' ' + item['blocked']
                print(item['id'], state, item['goal'], note, sep=' | ')
            return
        if action == 'list':
            print(git('-c', 'core.quotePath=false', 'worktree', 'list'))
            for item in tasks.values():
                print(json.dumps(item, ensure_ascii=False))
            return
        key = args.id
        task = tasks.get(key)
        operation = None
        if action in ('plan','activate','bind','claim','review','checkpoint','done','cancel','withdraw','resume','blocked'):
            if not managing:
                require(task, '未知任务')
                if action == 'claim':
                    require(task.get('thread'), '尚未绑定，禁止开发、提交或修改分支，通知总指挥核查 rollover')
                    target(task['thread'])
                    require(task.get('thread') == os.getenv('CODEX_THREAD_ID')
                            and str(Path.cwd()) == task.get('directory'), '非绑定会话或工作树')
                elif action == 'cancel' and (not task.get('thread') or role['current'] == os.getenv('CODEX_THREAD_ID')):
                    coordinator(role)
                else:
                    require_owner(task)
            operation, prior = requests.begin(db, ledger, args, key, task, observed)
            if prior:
                print(json.dumps(prior, ensure_ascii=False))
                return
        if action == 'resolve-fork':
            return resolve_fork(db, task, tasks, args)
        if action == 'recover-binding':
            return recover_binding(db, task, tasks, args)
        if action in ('arrive','rollover'):
            return rotation_step(db,task,tasks,args)
        if action == 'confirm-native':
            return confirm_native(db, task, args, observed)
        if action == 'receipt':
            if native_result(db, task, args):
                save(db, task)
            print(json.dumps(dict(id=key, delivery=task['delivery'], result=task['native_result'])))
            return
        if action == 'sync':
            print(json.dumps(sync_baseline(db, tasks, task, args.scope, observed), ensure_ascii=False))
            return
        active = [t for t in tasks.values() if t['state'] not in ('done', 'cancel', 'waiting')]
        if action in ('plan', 'bind', 'activate'):
            for queued in tasks.values():
                if queued['state'] == 'waiting' and reserved(queued) and not cancelled(queued, tasks) and queued['id'] != key:
                    owner = tasks[queued['reuse']]
                    active.append(dict(id=queued['id'], scope=[], thread=owner['thread'], directory=owner['directory']))
        if action == 'plan':
            require(not task and re.fullmatch('[a-z0-9][a-z0-9-]*', key), '任务名重复或无效')
            scope = args.scope or []
            for s in scope:
                require(s and s != '.' and not Path(s).is_absolute() and '..' not in Path(s).parts
                        and str(Path(s)) == s, '范围须为仓库相对路径')
            task = dict(id=key, state='waiting', goal=args.goal, accept=args.accept, scope=scope)
            require(not (args.after and args.base), '显式依赖完成后在 activate 选择基线')
            if args.risk:
                require(args.risk not in ('decision','outside'), '请先取得明确决定或范围授权，再接单')
                task['risk'] = args.risk
            task.update(parallel=True)
            overlaps_at_plan = sorted(t['id'] for t in tasks.values() if t['state'] in ('planned','running','review')
                                      and overlaps(scope, t['scope']))
            if overlaps_at_plan:
                task['overlap_at_plan'] = overlaps_at_plan
            if args.reason and args.reason.strip():
                task['reason_override'] = args.reason.strip()
            related = args.follow or args.reuse
            if not related and not args.base and not args.after and scope:
                with preflight_read(db):
                    matches = candidates(tasks, scope, args.goal, observed)
                if matches:
                    require(matches[0]['decision'] != '人工核对' or (args.desktop and not matches[0]['risks']), '候选不明确，先核对 candidates 再指定来源或 --base')
                    related = matches[0]['id']
            if related:
                owner = tasks.get(related)
                require(owner and owner['state'] in ('running', 'review', 'blocked', 'done')
                        and owner.get('thread') and owner['scope'] and scope, '需指定已绑定的写任务')
                task['related'] = related
            if args.after:
                for dep in args.after:
                    require(dep in tasks and tasks[dep]['state'] != 'cancel', '依赖不存在或已取消 ' + dep)
                task['after'] = args.after
            if args.dependency:
                records = []
                for kind, dep in args.dependency:
                    require(kind in state_model.DEPENDENCY_KINDS, '依赖类型无效 ' + kind)
                    if kind != 'external':
                        require(dep in tasks and tasks[dep]['state'] != 'cancel', '依赖不存在或已取消 ' + dep)
                    records.append(dict(kind=kind, id=dep, reason='explicit CLI dependency'))
                task['dependencies'] = records
            external_wait = bool(args.dependency and any(kind == 'external' for kind, _ in args.dependency))
            if external_wait:
                task['hold'] = 'external dependency deferred'
            elif not args.after and not args.dependency:
                route(db, task, tasks, active, args.base, observed)
            require(not args.auto_recheck or args.repair_for, '--auto-recheck 需要 --repair-for')
            if args.repair_for:
                coordination.coordinate(tasks,task,args.repair_for)
                if args.auto_recheck:
                    task['repair']['continuation'] = dict(coordinator=role['current'],
                                                          pins=dict(task['repair']['targets']))
        else:
            require(task, '未知任务')
            state = task['state']
            if action == 'supplement':
                require(state in ('running', 'blocked', 'review') and task.get('delivery', 'claimed') == 'claimed',
                        '仅可补充原会话已认领的在办任务')
                target(task['thread'])
                print(json.dumps(dict(id=key, threadId=task['thread'], directory=task['directory'])))
                return
            if action == 'withdraw':
                require(state == 'running' and task.get('delivery') in
                        ('sent', 'prepared', 'sending', 'uncertain', 'continue', 'failed')
                        and args.evidence.strip(), '仅可核实后撤销未认领投递')
                clean_start(task)
                action = 'cancel'
            if action == 'prompt':
                require(state in ('planned', 'running'), '当前状态不可派发')
                if state == 'planned' and task.get('route') == 'rollover':
                    raise SystemExit('已预留换班，使用 rollover，禁止重复创建')
                if state == 'planned' and task.get('route') == 'fork':
                    raise SystemExit('已预留分叉，核对原生结果后绑定，不重复创建')
                if state == 'running':
                    require(task.get('delivery') != 'native', '需先核对桌面状态并用 desktop --prepare')
                    require(task.get('delivery') == 'pending', '已派发或状态不明，禁止重复投递')
                    if task.get('rotation'):
                        check_rotation(db, task,tasks)
                    if task['scope'] and task.get('route') in ('new', 'reuse', 'fork','rollover'):
                        proof = {}
                        with preflight_read(db):
                            require(availability(task, {}, proof=proof) == 'idle', '桌面未确认空闲，请核实后 desktop --prepare')
                        require(not task.get('routed_turn') or task['routed_turn'] == proof.get('routed_turn'), '上轮已变')
                    clean_start(task)
                    if task.get('route_check') and not task.get('recovered_work'):
                        require(not drift(task['directory'], task['scope']), '派发前主目录变化')
                    task['delivery'] = 'prepared'
                    save(db, task)
                prompt(task)
                return
            if action == 'activate':
                require(state == 'waiting', '仅能激活等待中的任务')
                if args.reason and args.reason.strip():
                    task['reason_override'] = args.reason.strip()
                require(not reserved(task), '已预留，核实原会话后再激活')
                if task.get('parallel'):
                    # Keep the waiting snapshot intact during occupancy checks.
                    task = task.copy()
                    route(db, task, tasks, active, args.base, observed)
                elif task.get('reuse') and worker_count(tasks[task['reuse']]) >= 2:
                    owner = tasks[task['reuse']]
                    reserve_rotation(task,tasks,owner,worker_count(owner),active,args.base)
                else:
                    activate(task, tasks, active, args.base)
                task.pop('hold', None)
            elif action == 'claim-recovery':
                require_owner(task)
                check_review(task)
                record = task.get('rescue', {})
                require(state == 'review' and record.get('token') == args.token
                        and record.get('state') in ('sending', 'sent', 'uncertain'), '断点失效或已认领')
                require(integration(task) == 'integrated' and inspect(task) == (task['head'], task['paths'])
                        and not git('status', '--porcelain', cwd=task['directory']), '验收对象变化')
                record['state'] = 'claimed'
            elif action == 'claim':
                dependency_gate(task,tasks)
                require(task.get('thread'), '尚未绑定，禁止开发、提交或修改分支，通知总指挥核查 rollover')
                target(task.get('thread'))
                require(task.get('thread') == os.environ.get('CODEX_THREAD_ID')
                        and Path.cwd() == Path(task['directory']), '非绑定会话或工作树')
                require(state == 'running' and task.get('delivery') in ('prepared', 'sending', 'sent', 'continue', 'uncertain'),
                        '未送达或已认领，禁止重复执行')
                clean_start(task)
                if task.get('route_check') and not task.get('recovered_work'):
                    require(not drift(task['directory'], task['scope']), '派发后主目录变化，需复核再接单')
                if task.get('rotation'):
                    check_rotation(db, task,tasks)
                if task['delivery']=='continue':
                    guard_worker(task)
                task['delivery'] = 'claimed'
                task.pop('reason', None)
            elif action == 'retry-fork':
                require(state == 'planned' and task.get('route') == 'fork' and args.ticket == task['ticket']
                        and args.evidence.strip(), '仅可确认失败后恢复原分叉')
                task['retry'] = args.evidence.strip()
                owner = tasks[task['related']]
                if worker_count(owner)>=2:
                    reserve_rotation(task,tasks,owner,worker_count(owner),active)
                else:
                    reserve_fork(task,owner)
            elif action == 'bind':
                dependency_gate(task,tasks)
                require(state == 'planned', '任务已派发或已结束')
                if task.get('route')=='fork':
                    require(args.ticket==task['ticket'],'分叉凭据无效')
                    owner=tasks[task['related']]
                    count=worker_count(owner)
                    if count>=2:
                        reserve_rotation(task,tasks,owner,count,active)
                        save(db,task)
                        requests.record(db, operation, task)
                        db.commit()
                        print(json.dumps(dict(id=key,route='rollover',state='planned',phase='reserved')))
                        return
                if task.get('route')=='rollover':
                    prepare_rotation(db, task,tasks,args)
                if task.get('route') == 'fork' and args.desktop:
                    root = str(args.directory.resolve())
                    incoming = dict(task,thread=args.thread,directory=root)
                    require(observation(incoming, observed) == 'idle', '分叉桌面未确认空闲')
                    verify_child(db, incoming,tasks,args.ticket)
                    guard_worker(incoming)
                    require('worktree '+root in git('worktree','list','--porcelain','-z').split('\0')
                            and Path(root,'.git').is_file() and root != str(common.parent), '分叉工作树不符')
                    if not git('branch','--show-current',cwd=root):
                        require(git('rev-parse','HEAD',cwd=root)==task['base']
                                and not git('status','--porcelain','--untracked-files=all',cwd=root),'分叉基线不符')
                        git('checkout','--no-overwrite-ignore','-q','-b',branch(task),cwd=root)
                bind(task, args.thread, args.directory, active)
                if task.get('route') == 'fork':
                    verify_child(db, task, tasks, args.ticket)
                    task.pop('existing_trees')
                elif task.get('route')!='rollover':
                    require(not args.ticket, '非分叉任务')
                    if task['scope'] and task.get('route') == 'new':
                        require(not any(t.get('thread') == task['thread'] or t.get('directory') == task['directory']
                                        for t in tasks.values() if t['id'] != key), '新建须使用新会话和新工作树')
                        try:
                            with preflight_read(db), codex_desktop.checked(task) as (_, status):
                                task['routed_turn'] = status['turn_id']
                                require(not status['parent'] and status['bindable'], '新会话来源或状态不符')
                        except Exception as exc:
                            raise SystemExit('无法核实新会话与工作树') from exc
                        clean_start(task)
                if task['scope']:
                    task['worker_count']=guard_worker(task)
            else:
                if action == 'cancel' and (args.action == 'withdraw' or not task.get('thread') or
                        (os.environ.get('CODEX_THREAD_ID') == role['current']
                         and task.get('delivery') in ('pending', 'native', 'mismatch'))):
                    coordinator(control(db))
                else:
                    require_owner(task)
                if action=='done' and state=='blocked' and policy.prefix=='mobile' and args.viewed and not args.simulators:
                    require(matching_build(task,tasks),'状态不符或三端证据失效')
                    state=task['state']='review'
                    task.pop('blocked',None)
                if action in ('checkpoint', 'done') and task.get('rescue'):
                    require(task['rescue']['state'] == 'claimed', '须先认领断点恢复')
                if action == 'review':
                    require(task.get('delivery', 'claimed') == 'claimed', '请先在绑定工作树 claim')
                allowed = {'review': ['running'], 'done': ['review'], 'resume': ['blocked', 'review'],
                           'blocked': ['running', 'review'], 'cancel': ['waiting', 'planned', 'running', 'blocked', 'review']}
                if action in ('resume','blocked'):
                    if task.get('delivery') not in (None,'','claimed'):
                        require(task.get('directory') and task.get('dispatch_id') and
                                task.get('native_token', task['dispatch_id']) == task['dispatch_id'],
                                '投递绑定不完整')
                if action == 'resume':
                    dependency_gate(task, tasks)
                if action == 'checkpoint':
                    require(state == 'review' and args.verified.strip() and args.next_step.strip(),
                            '仅验收中可记录断点，须填写已验摘要和下一步')
                    require(args.token == review_token(task), '断点令牌过期或提交不符')
                else:
                    require(state in allowed[action] and args.evidence.strip(), '状态不符或缺少证据')
                if action in ('review', 'checkpoint', 'done'):
                    repair_base.verify_inputs(task)
                    head, paths = inspect(task)
                    require(not git('status', '--porcelain', cwd=task['directory']), '工作树仍有未提交改动')
                    require(not task['scope'] or paths, '写任务无差异')
                    if action != 'review':
                        require(head == task['head'] and paths == task['paths'], '验收对象变化')
                    task.update(head=head, paths=paths)
                    if action == 'review' and task['scope']:
                        require(not os.environ.get(policy.env + '_DELIVERY_TASK'), '交付锁内禁止 review')
                        task['local_review'] = reviewer.binding(task)
                    elif action != 'review':
                        check_review(task)
                if action == 'done':
                    dependency_gate(task, tasks)
                    assurance('final', task)
                    if task['scope']:
                        if task.get('integration_proof'):
                            require(integration(task)=='integrated','净增量或模式变化')
                        if task.get('recheck') or task.get('repair'):
                            require((args.regression or '').strip(),'须附 --regression 实际回归证据')
                            if task.get('recheck'):
                                fix=tasks[task['recheck']['fix']]
                                coordination.verified_fix(fix)
                                require(fix['event_id']==task['recheck']['event'],'公共修复变化')
                            task['regression']=args.regression.strip()
                        verify_delivery(task,tasks,args)
                    task['acked'] = True
                if action == 'checkpoint':
                    task.setdefault('review_id', task.get('review_revision', 'legacy'))
                    task['checkpoint'] = dict(verified=args.verified.strip(), next=args.next_step.strip())
                    if args.recoverable:
                        require(task['scope'] and task.get('turn_id') and task.get('delivery') == 'claimed'
                                and integration(task) == 'integrated', '未核实执行轮次或整合结果，不可自动恢复')
                        task['checkpoint'].update(recoverable=True, at=int(time.time()))
                else:
                    task.update(state='running' if action == 'resume' else action)
                    task[action] = args.evidence
                    if action in ('blocked','resume'):
                        for field in ('issue_class','deferred_kind','failure_record'):
                            task.pop(field,None)
                        task.pop('needs_user', None)
                        task.pop('decision_id', None)
                        if action == 'blocked' and args.needs_user:
                            task['needs_user'] = args.needs_user
                            task['decision_id'] = str(uuid.uuid4())
                        if action=='blocked' and args.kind:
                            task['issue_class']=args.kind
                            if args.kind=='test_blocked':
                                task['failed_rounds']=task.get('failed_rounds',0)+1
                    if action == 'resume':
                        task.pop('blocked',None)
                        for field in ('rescue', policy.receipt, 'checkpoint', 'review_id'):
                            task.pop(field, None)
                        if task.get('smart_id'):
                            require(state == 'blocked', '智能单仅能从已暂停的验收恢复')
                            task['state'] = 'review'
                            task['review_revision'] = db.execute('SELECT max(rowid)+1 FROM events').fetchone()[0]
                        else:
                            for field in ('review_revision', 'review', 'local_review', 'head', 'paths'):
                                task.pop(field, None)
                if action in ('review', 'checkpoint', 'done'):
                    field = 'event_id' if action == 'done' else 'review_revision'
                    task[field] = db.execute('SELECT max(rowid) + 1 FROM events').fetchone()[0]
        if action in ('plan','claim','review','blocked','resume','bind'):
            assurance('assess',task)
        save(db, task)
        if action not in ('done', 'cancel'):
            requests.record(db, operation, dict(task, review_token=review_token(task))
                            if action in ('review', 'checkpoint') else task)
        if task.get('route')=='rollover' and task['state']=='planned':
            print(json.dumps(dict(id=key,state='planned',route='rollover',base=task['base'],
                                  phase=task['rotation']['phase'],next='rollover '+key),ensure_ascii=False))
            return
        if task.get('route') == 'new' and task['scope'] and task['state'] == 'planned':
            task = dict(task, request=dict(tool='create_thread', environment=task['environment'],
                                         branch=branch(task), base=task['base'], prompt=message(task)))
        if task.get('route') == 'fork' and task['state'] == 'planned':
            task = dict(task, request=fork_request(task))
            task.pop('existing_trees')
        if getattr(args, 'send', False) and task['state'] == 'running':
            db.commit()
            result = send(ledger, key, expected=task, observed=observed)
            if result.get('route')=='rollover':
                print(json.dumps(result))
                return
            print(json.dumps(dict(result, route=task.get('route'), thread=task['thread'], base=task['base']),
                             ensure_ascii=False))
            return
        if action in ('review', 'checkpoint'):
            task = dict(task, review_token=review_token(task))
            if action=='review' and task.get('local_review') and (task.get('resume') or policy.prefix=='mobile'):
                db.commit()
                task['recovery']=recovery_plan(task,snapshot(ledger))
        if action in ('done', 'cancel'):
            task = release(db, task)
            requests.record(db, operation, task)
            effects = ['wake/' + k for k in task.get('wake', [])]
            if action == 'done':
                effects.append('notice')
                if task.get('paths'):
                    effects.append('board')
            ref = notifications.reserve(db, task, effects)
            db.commit()
            if action == 'done':
                if policy.prefix == 'mobile':
                    from .field import observe_delivery
                    observe_delivery(common, task)
                notifications.consume(db, ref, 'notice', lambda: notifications.committed(common, policy.prefix, task))
            for next_id in task.get('wake', []):
                def wake():
                    reply = send(ledger, next_id)
                    task.setdefault('dispatch', []).append(reply)
                    return 'submitted' if reply.get('delivery') in ('sent','claimed') else 'unknown'
                notifications.consume(db, ref, 'wake/' + next_id, wake)
        if action == 'blocked' and args.needs_user:
            ref = notifications.reserve(db, task, ['notice'])
            db.commit()
            notifications.consume(db, ref, 'notice', lambda: notifications.committed(common, policy.prefix, task, args.needs_user))
        if action in ('claim', 'checkpoint', 'review', 'done'):
            db.commit()
            if action == 'done' and task.get('paths'):
                context = ''
                def publish():
                    nonlocal context
                    context = board.automatic(common, policy.prefix, task, done=True)
                    return 'unknown'  # optional projection has no durable acknowledgement
                notifications.consume(db, ref, 'board', publish)
            else:
                context = board.automatic(common, policy.prefix, task, done=action == 'done')
            if context:
                task = dict(task, board=context)
        # Keep legacy command response shapes stable.  The lifecycle projection
        # is persisted in the ledger and is available through task-status.
        display = dict(task)
        display.pop('lifecycle', None)
        display.pop('lifecycle_history', None)
    # End the repair transaction before contacting the original workers. A
    # delivery subprocess may still hold the outer lock, so reuse its FD.
    if action == "done" and display.get("repair", {}).get("continuation"):
        try:
            display["rechecks"] = coordination.recheck(ledger, args.id, True, automatic=True)
        except coordination.ERRORS as exc:
            display["recheck_hold"] = str(exc)[:160]
    print(json.dumps(display, ensure_ascii=False))
