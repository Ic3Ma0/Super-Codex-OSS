"""Versioned, disposable projections. Only notes is authoritative for knowledge."""
from functools import lru_cache
import hashlib
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

MODULE = Path(__file__).resolve().with_name('search')
try:
    QUERY = (MODULE/'query.sql').read_text()
except OSError:
    QUERY = ''  # The legacy dispatcher must also work without the optional module.
TRIGGERS = "SELECT count(*) FROM sqlite_master WHERE type='trigger' AND name IN ('kb_add','kb_edit','kb_remove')"


def binary():
    h = hashlib.sha256()
    # Include every production Go file, even when a new command is split out.
    sources = [p.relative_to(MODULE).as_posix() for p in MODULE.rglob('*.go') if not p.name.endswith('_test.go')]
    for name in sorted(sources + ['go.mod','go.sum','panel.html','query.sql','schema.sql']):
        data = (MODULE/name).read_bytes()
        h.update(name.encode() + b'\0' + len(data).to_bytes(8, 'big') + data)
    return Path.home()/'.cache'/'super-codex'/h.hexdigest()[:20]/'boardsearch'


@lru_cache(maxsize=4)
def _checksum(path, identity):
    return hashlib.sha256(path.read_bytes()).hexdigest().encode()


def executable():
    path = binary()
    stamp = path.with_suffix('.sha256')
    if path.is_symlink() or not path.is_file() or stamp.is_symlink() or not stamp.is_file():
        raise OSError('核心或校验文件缺失，请运行 python3 dispatch.py upgrade')
    stat = path.stat()
    identity = (stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns)
    if stamp.read_bytes() != _checksum(path,identity):
        raise OSError('核心校验失败，请运行 python3 dispatch.py upgrade')
    return path


def tokenize(text):
    identifiers = set(re.findall('[a-zA-Z0-9]+', text.casefold()))
    text = re.sub('([a-z])([A-Z])', r'\1 \2', text)
    parts = re.findall('[a-z0-9]+|[一-鿿]+', text.casefold())
    terms = set()
    for p in parts:
        if '一' <= p[0] <= '鿿':
            terms.update(p[i:i+2] for i in range(len(p)-1))
            if len(p) == 1:
                terms.add(p)
        else:
            terms.add(p)
    return (terms | identifiers) - {'lib','test','dart','js','md','assets','用户','实现','调整','功能','项目','优化','修改','开发'}


def parents(scope):
    return [s for s in (scope.casefold(), *(str(p) for p in Path(scope.casefold()).parents)) if s != '.']


def projection(key, seq, raw):
    n = json.loads(raw)
    kind, scope = n['kind'], n['scope']
    state = ('policy' if kind in ('rule','decision','reject') else 'history' if kind=='delivery'
             else 'pending' if kind in ('intent','contract') else 'accepted'
             if n.get('event') and n.get('source') != '执行端备注' else 'reported')
    mode, blob = n.get('stamp', (None,None))
    item = (key,seq,kind,n['topic'],scope.casefold(),n.get('task'),n.get('event'),n.get('head'),
            n.get('file'),mode,blob,state,hashlib.sha256(raw.encode()).hexdigest())
    links = {('depends', dep) for dep in n.get('deps', [])}
    if n.get('replaces'):
        links.add(('replaces', n['replaces']))
    if kind == 'delivery':
        links.add(('summary', n['task']))
    text = ' '.join((n['topic'], n['text'], n['why'], scope, n.get('file','')))
    terms = tokenize(text) | set(re.findall('[一-鿿]', text)) | {'@'+p for p in parents(scope)}
    return item, links, terms


def refresh(db, full=False):
    # Must run under the caller's write transaction, including DDL.
    if not db.in_transaction:
        raise ValueError('索引更新必须持有事务')
    if full:
        statement = ''
        for line in (MODULE/'schema.sql').read_text().splitlines(True):
            statement += line
            if sqlite3.complete_statement(statement):
                db.execute(statement)
                statement = ''
        db.execute("INSERT OR IGNORE INTO kb_meta VALUES(1,0,'python')")
    if not db.execute('SELECT 1 FROM kb_meta WHERE version=1').fetchone() or db.execute(TRIGGERS).fetchone()[0]!=3:
        raise ValueError('索引版本不符')
    if full:
        for table in ('kb_item','kb_term','kb_edge'):
            db.execute('DELETE FROM '+table)
        db.execute('UPDATE kb_meta SET revision=revision+1')
        rows = db.execute('SELECT id,rowid,data FROM notes')
    else:
        for table in ('kb_item','kb_term','kb_edge'):
            db.execute('DELETE FROM '+table+' WHERE id IN (SELECT id FROM kb_dirty)')
        rows = db.execute('SELECT d.id,n.rowid,n.data FROM kb_dirty d LEFT JOIN notes n ON n.id=d.id')
    count = 0
    for key, seq, raw in rows:
        if raw is not None:
            item, edges, terms = projection(key,seq,raw)
            db.execute('INSERT INTO kb_item VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',item)
            db.executemany('INSERT INTO kb_edge VALUES(?,?,?)', ((key,r,v) for r,v in edges))
            db.executemany('INSERT INTO kb_term VALUES(?,?,?)', ((v,seq,key) for v in terms))
        count += 1
    db.execute('DELETE FROM kb_dirty')
    return count


def verify(db):
    if db.execute(TRIGGERS).fetchone()[0]!=3 or db.execute('SELECT 1 FROM kb_dirty LIMIT 1').fetchone():
        raise ValueError('索引待刷新')
    count = 0
    for k, seq, raw in db.execute('SELECT id,rowid,data FROM notes'):
        item, links, terms = projection(k,seq,raw)
        if (db.execute('SELECT * FROM kb_item WHERE id=?',(k,)).fetchone()!=item or
                set(db.execute('SELECT rel,target FROM kb_edge WHERE id=?',(k,)))!=links or
                set(db.execute('SELECT term,seq FROM kb_term WHERE id=?',(k,)))!={(t,seq) for t in terms}):
            raise ValueError('索引不一致')
        count += 1
    if db.execute('SELECT count(*) FROM kb_item').fetchone()[0]!=count:
        raise ValueError('索引数量异常')
    return count


def request(query, scopes, direct):
    terms = {t: 1 if t=='3d' else 4 for t in sorted(tokenize(query))[:64]}
    paths = {p for s in scopes for p in parents(s)}
    terms.update({'@'+s.casefold(): 20 for s in scopes})
    return dict(terms=terms, tasks=sorted(direct), parents=sorted(paths), recent=not query and not scopes)


def candidates(db, req, engine=None):
    rev, default = db.execute('SELECT revision,engine FROM kb_meta WHERE version=1').fetchone()
    engine = engine or default
    if engine == 'python':
        return None
    if (not QUERY or engine not in ('indexed','go') or db.execute(TRIGGERS).fetchone()[0]!=3
            or db.execute('SELECT 1 FROM kb_dirty LIMIT 1').fetchone()):
        raise ValueError('索引失效')
    payload = json.dumps(req)
    if engine == 'go':
        path = db.execute('PRAGMA database_list').fetchone()[2]
        result = json.loads(subprocess.check_output([executable(),path], input=payload.encode(),
                                                    timeout=.15, stderr=subprocess.DEVNULL))
        if result['revision'] != rev or result['plan'] != hashlib.sha256(QUERY.encode()).hexdigest():
            raise ValueError('索引版本变化')
        ids = result['ids']
        if not isinstance(ids,list) or not all(isinstance(k,str) for k in ids):
            raise ValueError('无效结果')
    else:
        ids = [k for k, in db.execute(QUERY,(payload,))]
    # Include conflicting decisions and successors even when their wording changed.
    ids.extend(k for k, in db.execute("""SELECT b.id FROM kb_item a JOIN kb_item b
          ON b.topic=a.topic WHERE a.id IN (SELECT value FROM json_each(?))
          AND a.kind IN ('rule','decision','reject') AND b.kind IN ('rule','decision','reject')""",
          (json.dumps(ids),)))
    return {k:json.loads(v) for k,v in db.execute(
        'SELECT id,data FROM notes WHERE id IN (SELECT value FROM json_each(?)) ORDER BY rowid',(json.dumps(ids),))}
