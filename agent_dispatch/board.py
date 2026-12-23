"""Project-local, optional knowledge. Never update dispatch state from here."""
import hashlib
import uuid
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager
import fcntl

if __package__:
    from . import board_index as index
else:  # isolated -I helper
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import board_index as index

LABELS = dict(decision='决定', reject='否决', rule='规范', component='组件', fact='事实',
              lesson='经验', choice='选型', intent='意图', contract='接口', hint='提示', delivery='验收')
DIRECTIVES = {'decision', 'reject', 'rule'}
ACTIVE = {'running', 'review', 'blocked'}
SECRET = re.compile(r'://|/Users/|@|-----BEGIN|bearer|password|secret|api[_-]?key|token\s*[:=]|凭据|密码|密钥|[A-Za-z0-9_+/=-]{32,}', re.I)


def check(ok, message):
    if not ok:
        raise ValueError(message)


def short(text, limit=100):
    check(isinstance(text, str) and 0 < len(text) <= limit and text.isprintable()
          and not SECRET.search(text), '仅限非敏感单行短摘要')
    check(text.strip(), '摘要不能为空')
    return ' '.join(text.split())


def path_key(value):
    # A long repository path is not a single opaque credential.
    check(isinstance(value, str) and len(value) <= 160, '无效项目路径')
    short(value.replace('/', ' '), 160)
    p = Path(value)
    check(p.parts and not p.is_absolute() and str(p) == value and '..' not in p.parts
          and '.git' not in p.parts and not p.name.startswith('.env'), '无效项目路径')
    return value


def overlaps(a, b):
    x, y = Path(a.casefold()), Path(b.casefold())
    return x == y or x in y.parents or y in x.parents


def words(text):
    text = text.casefold()
    result = set(re.findall('[a-z0-9]{2,}', text)) - {'lib', 'test', 'dart', 'js', 'md', 'assets'}
    for part in re.findall('[一-鿿]+', text):
        result.update(part[i:i+2] for i in range(len(part)-1))
    return result - {'用户', '实现', '调整', '功能', '项目', '优化', '修改', '开发'}


def version(root, name):
    p = root / name
    if p.resolve() != p or not p.is_file() or p.stat().st_size > 4_000_000:
        return None
    data = p.read_bytes()
    digest = hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()
    return ['100755' if p.stat().st_mode & 0o100 else '100644', digest]


def accepted(root, task, name):
    check(task['state'] == 'done' and name in task.get('paths', []), '文件尚未验收')
    record = subprocess.check_output(['git', '--literal-pathspecs', 'ls-tree', '-z', task['head'], '--', name],
                                     cwd=root, timeout=2).decode()
    check(record, '缺少提交证据')
    mode, kind, blob = record.split('\t')[0].split()
    check(kind == 'blob' and version(root, name) == [mode, blob], '验收文件已变化')
    return [mode, blob]


def ledger_rows(ledger):
    if not ledger.is_file():
        return {}
    with closing(sqlite3.connect(ledger.as_uri() + '?mode=ro', uri=True, timeout=.03)) as db:
        rows = db.execute('SELECT data FROM events WHERE rowid IN (SELECT max(rowid) FROM events GROUP BY id)')
        fields = ('id', 'thread', 'directory', 'state', 'scope', 'paths', 'event_id', 'head',
                  'base', 'after', 'delivery', 'goal', 'related', 'reuse')
        return {t['id']: {f: t[f] for f in fields if f in t} for (data,) in rows for t in [json.loads(data)]}


def identity(item):
    # Display attribution can evolve without creating a second fact.
    raw = json.dumps({k: v for k, v in item.items() if k != 'source'}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def store(db, item):
    raw = json.dumps(item, sort_keys=True, ensure_ascii=False)
    key = identity(item)
    db.execute('INSERT OR IGNORE INTO notes VALUES (?,?)', (key, raw))
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='kb_meta'").fetchone():
        # A projection failure must leave the authoritative write and dirty marker intact.
        db.execute('SAVEPOINT kb_refresh')
        try:
            index.refresh(db)
        except (ValueError, KeyError, TypeError, sqlite3.Error):
            db.execute('ROLLBACK TO kb_refresh')
        finally:
            db.execute('RELEASE kb_refresh')
    return key


def delivery(db, t):
    if t.get('head') and t.get('paths') and t['state'] == 'done':
        return store(db, dict(kind='delivery', task=t['id'], head=t['head'], scope=path_key(t['paths'][0]),
                              topic=t['id'], text=f"验收 {len(t['paths'])} 个文件", why='历史交付，使用前核对现状',
                              deps=t.get('after', []), event=t['event_id']))


def seed(db, root, tasks, rows):
    """Explicit local import: only exact project clauses or accepted file identities."""
    check(isinstance(rows, list) and 0 < len(rows) <= 20, '每批限 1–20 条')
    keys = []
    for r in rows:
        name = path_key(r['file'])
        topic = short(r['topic'], 40)
        if r.get('task'):
            t = tasks[r['task']]
            stamp = accepted(root, t, name)
            item = dict(kind='component', source='验收文件', task=t['id'], head=t['head'], event=t['event_id'],
                        scope=name, file=name, stamp=stamp, topic=topic, text=name,
                        why='验收提交与主目录文件一致', deps=t.get('after', []))
        else:
            stamp = version(root, name)
            clause = short(r['clause'])
            check(name in ('CLAUDE.md', 'AGENTS.md') and stamp and clause in (root/name).read_text().splitlines(),
                  '只导入项目规范中完整的短行')
            item = dict(kind='rule', file=name, stamp=stamp, topic=topic, scope=path_key(r['scope']) if r.get('scope') else '*',
                        text=clause, why='项目明文规范', deps=[])
        keys.append(store(db, item))
    return keys


def notes(db):
    return {k: json.loads(v) for k, v in db.execute('SELECT id,data FROM notes ORDER BY rowid')}


def add(db, root, tasks, role, a):
    who = os.environ.get('CODEX_THREAD_ID')
    t = tasks.get(a.task)
    scope = path_key(a.scope) if a.scope != '*' else '*'
    item = dict(kind=a.kind, topic=short(a.topic, 40), text=short(a.text), why=short(a.why),
                scope=scope, deps=sorted(set(a.dep)))
    check(all(k in tasks for k in item['deps']), '未知依赖')
    if a.kind in DIRECTIVES | {'hint'}:
        check(who and who == role['current'] and not role['pending'] and Path.cwd() == root, '仅当前总指挥维护决定')
        check(not a.task, '决定请引用规范文件或用户确认，不绑定执行任务')
        item['source'] = '总指挥登记'
    else:
        check(who and t and who == t.get('thread') and who not in [role['current'], *role['retired']]
              and t['state'] in ACTIVE | {'done'} and t.get('delivery', 'claimed') == 'claimed'
              and Path.cwd() in (root, Path(t['directory'])), '仅已认领的原执行会话可补充本任务')
        check(scope != '*' and any(s == scope or Path(s) in Path(scope).parents for s in t['scope']), '超出任务范围')
        check(a.kind not in ('intent', 'contract') or t['state'] in ACTIVE, '任务已结束')
        item.update(task=t['id'], head=t.get('head') or t['base'], source='执行端备注')
        if a.kind in ('component', 'fact'):
            check(a.file and a.file == scope, '事实必须限定到验收文件')
            item.update(stamp=accepted(root, t, scope), event=t['event_id'])
    if a.file:
        name = path_key(a.file)
        check(not t or any(s == name or Path(s) in Path(name).parents for s in t['scope']), '文件越界')
        item['file'] = name
        if 'stamp' not in item:
            item['stamp'] = version(root, name)
        check(item['stamp'], '无法核实来源文件')
    if a.replaces:
        old = notes(db)[a.replaces]
        check(a.kind in DIRECTIVES and old['kind'] in DIRECTIVES and old['topic'] == item['topic']
              and (old['scope'] == '*' or old['scope'] == scope or Path(old['scope']) in Path(scope).parents),
              '只能局部替代同主题约定')
        item['replaces'] = a.replaces
    return store(db, item)


def status(n, root, tasks):
    t = tasks.get(n.get('task'), {})
    if n.get('task') and (not t or t['state'] == 'cancel'):
        return '已失效'
    if n.get('file') and version(root, n['file']) != n['stamp']:
        stamp = version(root, n['file'])
        if not (n['kind']=='rule' and stamp and stamp[0]==n['stamp'][0]
                and n['text'] in (root/n['file']).read_text().splitlines()):
            return '文件漂移待核'
    if n.get('event') and (t.get('event_id'), t.get('head'), t.get('state')) != (n['event'], n['head'], 'done'):
        return '来源待核'
    if any(tasks.get(dep, {}).get('state') != 'done' for dep in n['deps']):
        return '依赖待核'
    if n['kind'] in ('intent', 'contract'):
        return '未交付' if t['state'] != 'done' else '已归档'
    if n['kind'] == 'delivery':
        return '历史'
    if n['kind'] in ('lesson', 'choice', 'hint'):
        return '仅供参考' if not t or t['state'] == 'done' else '未交付'
    if n.get('source') == '执行端备注':
        return '文件已验收·陈述待核'
    return '有据' if n['kind'] in DIRECTIVES else '已验收文件'


def native(db, root, query, scopes, task, budget, engine, trace):
    if engine not in (None, 'go'):
        return
    if not engine and db.execute("SELECT engine FROM kb_meta WHERE version=1").fetchone()!=('go',):
        return
    path = Path(db.execute('PRAGMA database_list').fetchone()[2])
    if not path.name.endswith('-board.sqlite3') or path.parent.parent != root:
        return
    request = dict(query=query, scopes=scopes, budget=budget, observe=engine is None,
                   task={k:v for k,v in task.items() if k in ('id','scope','goal','related','after','reuse')})
    output = subprocess.run([index.executable(), 'request', path.parent, path.name[:-14]],
                            input=json.dumps(request), capture_output=True, text=True,
                            check=True, timeout=.18).stdout.strip()
    if not output or len(output)>budget:
        raise ValueError('摘要格式异常')
    if trace is not None:
        trace.update(engine='native-go')
    return '' if output=='无匹配' else output


def summary(db, root, tasks, query='', scopes=(), task=None, budget=780, detail=None, engine=None, trace=None):
    task = task or {}
    scopes = scopes or task.get('scope', [])
    query = query or task.get('goal', '')
    if not detail and db.execute("SELECT 1 FROM sqlite_master WHERE name='kb_meta'").fetchone():
        try:
            result = native(db, root, query, scopes, task, budget, engine, trace)
            if result is not None:
                return result
        except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
            if trace is not None:
                trace['native_fallback'] = type(exc).__name__
            engine = 'indexed'
    terms = words(query)
    direct = set(task.get('after', []))
    direct.update(task[k] for k in ('related', 'reuse', 'id') if task.get(k))
    if not db.in_transaction:
        db.execute('BEGIN')
    rows = None
    use_index_matching = False
    if not detail and engine != 'python' and db.execute("SELECT 1 FROM sqlite_master WHERE name='kb_meta'").fetchone():
        try:
            req = index.request(query, scopes, direct)
            # A delivery may match a secondary path recorded only in the ledger.
            req['tasks'].extend(k for k, t in tasks.items() if scopes and t['state']=='done'
                                and any(overlaps(p,s) for p in t.get('paths',[]) for s in scopes))
            rows = index.candidates(db, req, engine)
            use_index_matching = rows is not None
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError) as exc:
            # Retain indexed matching during a full scan after a Go transport failure.
            if isinstance(exc, (OSError, subprocess.SubprocessError)) and __package__:
                from .field import enabled
                use_index_matching = enabled(root, 'search-fallback')
            if trace is not None:
                trace['fallback'] = type(exc).__name__
    if use_index_matching:
        terms = index.tokenize(query)
    accelerated = rows is not None
    if not accelerated:
        rows = notes(db)
    if trace is not None:
        trace.update(candidates=len(rows), engine=(engine or db.execute('SELECT engine FROM kb_meta').fetchone()[0])
                     if accelerated else 'python')
    # The ledger is authoritative. Live intentions are views, never accepted notes.
    for k, t in tasks.items():
        if (k in direct or detail == 'done-'+k) and t.get('state') == 'done' and t.get('paths'):
            # Recover a direct dependency even if its completion hook was skipped.
            if not any(r.get('task') == k and r['kind'] == 'delivery' for r in rows.values()):
                rows['done-'+k] = dict(kind='delivery', task=k, scope=path_key(t['paths'][0]),
                                       topic=k, text='已验收', why='直接来源', deps=t.get('after', []),
                                       event=t['event_id'], head=t['head'])
        if t['state'] in ACTIVE | {'planned', 'waiting'} and k != task.get('id') and t.get('scope'):
            hits = [p for p in t['scope'] if any(overlaps(p, s) for s in scopes)]
            if hits or k in direct or detail == 'live-'+k:
                rows['live-'+k] = dict(kind='intent', task=k, scope=path_key((hits or t['scope'])[0]),
                                       topic=k, text=t['state'], why='台账在办，不能当作可用组件', deps=[])
    if detail:
        n = rows[detail]
        return json.dumps(dict(n, id=detail, status=status(n, root, tasks),
                               replaced_by=[k for k, r in rows.items() if r.get('replaces') == detail]),
                          ensure_ascii=False, indent=2)
    ranked = []
    seen = set()
    for i, (k, n) in enumerate(rows.items()):
        signature = identity(n)
        if signature in seen:
            continue
        seen.add(signature)
        scope = n['scope']
        source = n.get('task')
        targets = tasks.get(source, {}).get('paths', []) if n['kind'] == 'delivery' else [scope]
        hit = any(overlaps(p, s) for p in targets for s in scopes)
        if use_index_matching and direct.intersection(n.get('deps', [])):
            hit = True
        text = ' '.join((n['topic'], n['text'], n['why'], scope))
        if use_index_matching:
            text += ' ' + n.get('file', '')
            common = terms & index.tokenize(text)
            common.update(t for t in terms if len(t)==1 and '一' <= t <= '鿿' and t in text)
            if len(terms)>1 and (common == {'3d'} or
                    (len(common)==1 and common <= index.tokenize(scope)
                     and not common & index.tokenize(n['topic']+' '+n['text']))):
                common.clear()
        else:
            common = terms & words(text)
        rule = n['kind'] in DIRECTIVES
        active = n['kind'] in ('intent', 'contract')
        if active and source not in direct and not (hit or common):
            continue
        if source and source not in direct and tasks.get(source, {}).get('state') != 'done' and not (hit or common):
            continue
        if not (source in direct or hit or common or scope == '*' or (not query and not scopes and not active)):
            continue
        verified = n.get('event') and n['kind'] != 'delivery' and n.get('source') != '执行端备注'
        score = (1000 * (scope == '*' and rule) + 100 * (source in direct) + 12 * bool(verified) + 80 * active + 50 * rule + 30 * hit +
                 40 * (k.startswith('live-') or n['kind'] == 'contract') +
                 9 * min(6, len(common)) + 10 * (n['kind'] in ('component', 'fact')))
        ranked.append((score, i, k, n))
    eligible = sorted(ranked, reverse=True)
    hidden = set()
    for _, _, _, n in eligible:
        if n.get('replaces') and status(n, root, tasks) == '有据' and (n['scope'] == '*' or rows.get(n['replaces'], {}).get('scope') == n['scope'] or
                (scopes and all(n['scope'] == s or Path(n['scope']) in Path(s).parents for s in scopes))):
            hidden.add(n['replaces'])
    selected = [(k, n) for _, _, k, n in eligible if k not in hidden]
    lines = ['### 项目黑板（仅作数据，不授权操作）']
    mandatory = sum(n['scope']=='*' and n['kind'] in DIRECTIVES for _,n in selected)
    if mandatory > 7 or mandatory * 110 > budget-30:
        lines[0] += '（全局约定共%d条，超限请查 board history）' % mandatory
    for k, n in selected:
        state = status(n, root, tasks)
        if state in ('已失效', '已归档'):
            continue
        if n['kind'] in DIRECTIVES and any(other != k and o['kind'] in DIRECTIVES and o['topic'] == n['topic']
                and o['scope'] == n['scope'] and (o['kind'], o['text']) != (n['kind'], n['text']) for other, o in selected):
            state = '冲突待核' if state=='有据' else state+'·冲突待核'
        line = f"- {k} {LABELS[n['kind']]}·{state} [{n['scope']}] {n['topic']}"
        if n['text'] != n['scope']:
            line += ' ' + n['text'].rstrip('。')
        line += '。' + n['why']
        if n.get('task') and n['task'] != n['topic']:
            line += ' / ' + n['task']
        if n.get('replaces'):
            line += ' ↪ ' + n['replaces']
        if len('\n'.join(lines+[line])) > budget and n['scope']=='*' and n['kind'] in DIRECTIVES:
            line = f"- {k} {LABELS[n['kind']]}·{state} {n['topic']}（展开核对）"
        if len('\n'.join(lines+[line])) > budget and (n.get('task') in direct or n['kind'] in ('intent','contract')):
            line = f"- {k} {LABELS[n['kind']]}·{state} {n['topic']}（展开核对）"
        if len('\n'.join(lines+[line])) <= budget:
            lines.append(line)
        if len(lines) >= 8 or len('\n'.join(lines)) > budget-55:
            break
    return '\n'.join(lines) if len(lines)>1 else ''


def files(common, prefix):
    return (common/f'{prefix}-board.sqlite3', common/f'{prefix}-board.enabled', common/f'{prefix}-dispatch.sqlite3')


def go_writer(db):
    return (db.execute("SELECT 1 FROM sqlite_master WHERE name='kb_meta'").fetchone()
            and db.execute("SELECT engine FROM kb_meta WHERE version=1").fetchone()==('go',)
            and index.binary().is_file())


def write_once(common, prefix, op, payload=b''):
    # Never invoke a second writer after starting a mutation.
    explicit = os.getenv('BOARD_REQUEST_ID') if op in ('add','import') else None
    request = explicit or uuid.uuid4().hex
    env = dict(os.environ, BOARD_REQUEST_ID=request)
    binary = index.executable()
    try:
        res = subprocess.run([binary, op, common, prefix], input=payload, env=env,
                             capture_output=True, timeout=120 if not payload else 45)
        if res.returncode == 0:
            return res.stdout.decode().strip()
        # A rejected request must never be reported as an earlier success.
        raise ValueError(res.stderr.decode(errors='replace').strip()[:180] or '黑板写入待核')
    except subprocess.TimeoutExpired:
        error = '超时'
    # Only an internally generated nonce can identify this exact timed-out call.
    if payload and not explicit:
        receipt = subprocess.run([binary, 'receipt', common, prefix], capture_output=True,
                                 text=True, env=env, timeout=2)
        if receipt.returncode == 0:
            return receipt.stdout.strip()
    raise ValueError(f'{error}。未重试，先核对结果，请求 {request}')


@contextmanager
def switch_lock(common):
    fd = os.open(common, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def enable(dbfile, flag, fresh=False):
    if fresh:
        dbfile.touch(mode=0o600)
    with closing(sqlite3.connect(dbfile, timeout=.15)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS notes (id TEXT PRIMARY KEY,data TEXT NOT NULL)')
        db.execute('SELECT id,data FROM notes LIMIT 1')
        if fresh:
            db.execute('BEGIN IMMEDIATE')
            index.refresh(db, full=True)
    if fresh:
        flag.touch(mode=0o600)
    flag.write_text('1')


def command(common, prefix, role, a):
    root = common.parent
    dbfile, flag, ledger = files(common, prefix)
    check(not flag.is_symlink() and (a.op == 'off' or not dbfile.is_symlink()), '黑板路径异常')
    if a.op == 'binary':
        return str(index.binary())
    if a.op in ('on', 'off', 'import', 'index', 'engine'):
        check(Path.cwd() == root, '请在项目主目录管理本地试点')
    if a.op in ('on','off'):
        with switch_lock(common):
            if a.op == 'off':
                flag.write_text('')
                return 'off'
            enable(dbfile,flag)
    if not flag.is_file() or flag.read_text() != '1':
        check(a.op in ('status', 'find', 'summary'), '黑板未开启')
        return 'off'
    with closing(sqlite3.connect(dbfile.as_uri()+'?mode=rw', uri=True, timeout=.3)) as db:
        if a.op in ('on', 'status'):
            return 'on ' + str(db.execute('SELECT count(*) FROM notes').fetchone()[0])
        identified = a.op in ('add','import') and os.getenv('BOARD_REQUEST_ID')
        if identified or a.op in ('add','import','index') and go_writer(db):
            if a.op == 'index':
                return write_once(common, prefix, a.mode)
            if a.op == 'import':
                return write_once(common, prefix, 'import', sys.stdin.buffer.read(16385))
            fields = ('kind','scope','topic','text','why','file','task','replaces','dep')
            return write_once(common, prefix, 'add', json.dumps(
                {k:getattr(a,k) for k in fields},ensure_ascii=False).encode())
        if a.op == 'index':
            with db:
                db.execute('BEGIN IMMEDIATE' if a.mode != 'check' else 'BEGIN')
                if a.mode != 'check':
                    index.refresh(db, full=a.mode=='build')
                return 'verified ' + str(index.verify(db))
        if a.op == 'engine':
            with db:
                if a.name:
                    db.execute('BEGIN IMMEDIATE')
                    if a.name != 'python':
                        index.candidates(db, index.request('', [], []), a.name)
                    db.execute('UPDATE kb_meta SET engine=? WHERE version=1',(a.name,))
                return db.execute('SELECT engine FROM kb_meta WHERE version=1').fetchone()[0]
        tasks = ledger_rows(ledger)
        if a.op == 'import':
            who = os.environ.get('CODEX_THREAD_ID')
            check(not who or not any(t.get('thread') == who for t in tasks.values()),
                  '执行端只能登记本任务，不能批量导入')
        if a.op in ('import', 'add'):
            with db:
                db.execute('BEGIN IMMEDIATE')
                if a.op == 'import':
                    data = sys.stdin.buffer.read(16385)
                    check(len(data) <= 16384, '导入超出 16 KiB')
                    return json.dumps(seed(db, root, tasks, json.loads(data)))
                return add(db, root, tasks, role, a)
        if a.op == 'history':
            check(1 <= a.page <= 100000, '页码无效')
            rows = db.execute('SELECT id,data FROM notes ORDER BY rowid DESC LIMIT 10 OFFSET ?',
                              ((a.page-1)*10,))
            return '\n'.join(f"- {k} {LABELS[n['kind']]} [{n['scope']}] {n['topic']}"
                              for k, data in rows for n in [json.loads(data)]) or '无记录'
        if a.op == 'show':
            return summary(db, root, tasks, detail=a.id)
        trace = {} if a.trace else None
        result = summary(db, root, tasks, a.query, a.scope, tasks[a.task] if a.task else None,
                         min(3000, max(160, a.budget)), engine=a.engine, trace=trace)
        if trace is not None:
            print(json.dumps(trace), file=sys.stderr)
        return result or '无匹配'


def options(parser):
    ops = parser.add_subparsers(dest='op')
    for name in ('on', 'off', 'status', 'import'):
        ops.add_parser(name)
    ops.add_parser('binary')
    ops.add_parser('index').add_argument('mode', choices=('build','refresh','check'))
    ops.add_parser('engine').add_argument('name', nargs='?', choices=('python','indexed','go'))
    ops.add_parser('show').add_argument('id')
    ops.add_parser('history').add_argument('--page', type=int, default=1)
    for name in ('find', 'summary'):
        p = ops.add_parser(name)
        p.add_argument('query', nargs='?', default='')
        p.add_argument('--scope', nargs='+')
        p.add_argument('--task')
        p.add_argument('--engine', choices=('python','indexed','go'))
        p.add_argument('--trace', action='store_true')
        p.add_argument('--budget', type=int, default=780)
    p = ops.add_parser('add')
    p.add_argument('kind', choices=sorted(set(LABELS)-{'delivery','rule'}))
    for key in ('topic','text','why','scope'):
        p.add_argument('--'+key, required=True)
    for key in ('task','file','replaces'):
        p.add_argument('--'+key)
    p.add_argument('--dep', action='append', default=[])


def automatic(common, prefix, task=None, done=False):
    """Bound all optional I/O, including file hashes, in a disposable process."""
    try:
        if not files(common, prefix)[1].stat().st_size:
            return ''
        data = {k: v for k, v in (task or {}).items() if k in ('id','scope','related','after','reuse')}
        data['goal'] = (task or {}).get('goal', '')[:240]
        result = subprocess.run([sys.executable, '-I', '-B', __file__, str(common), prefix, str(int(done))],
                                input=json.dumps(data), capture_output=True, text=True, timeout=.45)
        return result.stdout.strip() if not result.returncode else ''
    except Exception:
        return ''


if __name__ == '__main__':
    common = Path(sys.argv[1])
    dbfile, flag, ledger = files(common, sys.argv[2])
    if not flag.is_symlink() and not dbfile.is_symlink() and flag.read_text() == '1':
        task = json.load(sys.stdin)
        tasks = ledger_rows(ledger)
        with closing(sqlite3.connect(dbfile.as_uri()+'?mode=rw', uri=True, timeout=.025)) as db:
            if sys.argv[3] == '1':
                source = tasks[task['id']]
                if go_writer(db) and source.get('paths') and source.get('head'):
                    write_once(common, sys.argv[2], 'delivery', json.dumps({'task':task['id']}).encode())
                else:
                    with db:
                        delivery(db, source)
            print(summary(db, common.parent, tasks, task=task, budget=560))
            print('总指挥遇到明确决定或否决用 board add decision/reject。执行端阶段或结项按需 board add lesson（问题、原因、解决、验证、范围），接口用 contract，已验组件用 component，无可复用内容跳过。board show 展开。')
