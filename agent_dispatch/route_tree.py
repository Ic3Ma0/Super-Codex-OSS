"""Only stage regular, scoped text from the reserved, registered worktree."""
from pathlib import Path
import os
import hashlib
import re
import subprocess
import tempfile

from .route_store import check, identity, digest


def git(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    cmd = ['git', '--no-optional-locks', '--literal-pathspecs', '-c', 'core.hooksPath=/dev/null',
           '-c', 'core.fsmonitor=false', '-c', 'submodule.recurse=false', '-c', 'commit.gpgSign=false',
           '-c', 'core.quotePath=false', *args]
    result = subprocess.run(cmd, cwd=root, env=env, capture_output=True, timeout=45)
    check(result.returncode == 0, 'Git 核验失败，保留现场 ' + args[0])
    return result.stdout.decode('utf8')


def paths(text):
    return sorted(filter(None, text.split('\0')))


def safe(name):
    p = Path(name)
    return (name and str(p) == name and not p.is_absolute() and p.parts
            and not re.search(r'[\x00-\x1f\\]', name)
            and not any(s.lower() in ('..', '.git', '.env', '.ssh', '.codex') for s in p.parts)
            and not p.name.lower().endswith(('.pem', '.key', '.p12')))


def baseline(root, task):
    check(git(root, 'rev-parse', 'HEAD').strip() == task['base'], '主目录基线已变化')
    scope = task['scope']
    if scope:
        check(all(safe(s) and (root / s).resolve() == root / s for s in scope), '范围或路径不安全')
        check(not git(root, 'status', '--porcelain', '--untracked-files=all', '--', *scope),
              '主目录范围内有未提交变更')
    return task['base']


def temp(label):
    parent = Path.home() / '.codex' / 'worktrees'
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    check(parent.resolve() == parent, '工作树根目录异常')
    return Path(tempfile.mkdtemp(prefix='sc-' + label + '-', dir=parent))


def create(store, task):
    root = temp('work') / store.root.name
    branch = 'codex/' + task['id']
    opts = ['-b',branch] if task['scope'] else ['--detach']
    if not task['scope']:
        branch = ''
    git(store.root, 'worktree', 'add', '-q', *opts, str(root), baseline(store.root, task))
    return dict(directory=str(root), tree_id=identity(root), branch=branch)


def tree(store, r, clean=True):
    root = Path(r['directory'])
    check(identity(root) == r['tree_id'] and root != store.root
          and (root / '.git').is_file() and not (root / '.git').is_symlink()
          and git(root, 'rev-parse', '--show-toplevel').strip() == str(root)
          and git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip() == str(store.common)
          and 'worktree ' + str(root) in git(store.root, 'worktree', 'list', '--porcelain', '-z').split('\0')
          and git(root, 'branch', '--show-current').strip() == r['branch']
          and git(root, 'rev-parse', 'HEAD').strip() == r.get('head', r['task']['base']),
          '工作树、提交或分支已变')
    if clean:
        check(not git(root, 'status', '--porcelain', '--untracked-files=all'), '工作树仍有未提交内容')
    return root


def covered(root, name, scope):
    item = root / name
    check(safe(name) and any(name == s or name.startswith(s + '/') for s in scope)
          and item.resolve() == item and item.is_file() and item.stat().st_nlink == 1,
          '有越界、删除、链接或非普通文件，保留现场')


def verify_files(root, changed, result, revision=None):
    files = result['files']
    check(sorted(item['path'] for item in files) == changed, '交付路径与执行回执不同')
    for item in files:
        name = item['path']
        p = root / name
        mode = '100755' if p.stat().st_mode & 0o100 else '100644'
        check(item['mode'] == mode and item['sha256'] == hashlib.sha256(p.read_bytes()).hexdigest(),
              '工作文件与执行回执不符')
        if revision:
            row = git(root, 'ls-tree', '-z', revision, '--', name)
            check(row.split()[:3] == [mode,'blob',git(root,'hash-object','--no-filters','--',name).strip()],
                  '提交与在树文件不一致')


def commit(store, r):
    task = r['task']
    root = tree(store, r, clean=False)
    check(not git(root, 'diff', '--cached', '--name-only', '-z'), '意外暂存内容')
    changed = paths(git(root, 'ls-files', '--modified', '--others', '--exclude-standard', '-z'))
    for name in changed:
        covered(root, name, task['scope'])
    check(bool(changed) == bool(task['scope']), '缺少交付内容或只读任务有变更')
    verify_files(root,changed,r['evidence'])
    if changed:
        git(root, 'add', '--', *changed)
        check(paths(git(root, 'diff', '--cached', '--no-renames', '--name-only', '-z')) == changed,
              '暂存路径已变')
        git(root, 'diff', '--cached', '--check')
        store.fence(r)
        git(root, '-c', 'user.name=Super-Codex', '-c', 'user.email=local@invalid',
            'commit', '-q', '-m', 'Scoped delivery ' + r['id'] + ' by ' + r['worker'])
    head = git(root, 'rev-parse', 'HEAD').strip()
    verify_files(root,changed,r['evidence'],head)
    check(paths(git(root,'diff','--no-renames','--name-only','-z',r.get('head',task['base']),head,'--')) == changed,
          '针对上轮提交出现额外路径')
    return head


def inspect(store, r):
    root = tree(store, r)
    task = r['task']
    base, head = task['base'], r['head']
    git(root, 'merge-base', '--is-ancestor', base, head)
    git(root, 'diff', '--check', base, head, '--')
    names = paths(git(root, 'diff', '--no-renames', '--name-only', '-z', base, head, '--'))
    check(bool(names) == bool(task['scope']), '任务与净差异不符')
    for name in names:
        covered(root, name, task['scope'])
    diff = git(root, 'diff', '--no-ext-diff', '--no-textconv', '--no-renames',
               '--full-index', '--binary', base, head, '--')
    check(len(diff.encode()) <= 8 * 1024 * 1024 and not re.search(
        r'^(?:GIT binary patch|Binary files |(?:new|old)(?: file)? mode (?:120000|160000))', diff, re.M),
        '材料过大或不透明，需单独核实')
    return names, diff, digest([task, head, names, diff])


def integrated(store, r, working=False):
    """Only an exact integration (including modes) can satisfy an approved route."""
    root = store.root
    task = r.get('task',r)
    base, head = task['base'], r['head']
    check(r['paths'] and all(safe(p) for p in r['paths']), '依赖缺少实际文件')
    git(root, 'merge-base', '--is-ancestor', base, 'HEAD')
    if working:
        allowed = set(r['paths'])
        scope = task['scope']
        for name in allowed:
            covered(root,name,scope)
            p = root / name
            mode = '100755' if p.stat().st_mode & 0o100 else '100644'
            blob = git(root,'hash-object','--no-filters','--',name).strip()
            check(git(root,'ls-tree','-z',head,'--',name).split()[:3] == [mode,'blob',blob],
                  '主目录内容或模式与已复核提交不符')
        extra = paths(git(root,'diff','--no-renames','--name-only','-z',head,'--',*scope))
        extra += paths(git(root,'ls-files','--others','--exclude-standard','-z','--',*scope))
        check(set(extra)<=allowed, '授权范围有额外变化')
        staged = paths(git(root,'diff','--cached','--no-renames','--name-only','-z','HEAD','--',*scope))
        check(set(staged)<=allowed and (not staged or not git(root,'diff','--cached','--name-only',head,'--',*staged)),
              '暂存区存在其他变化')
        return
    if r['paths']:
        check(not git(root, 'diff', '--no-ext-diff', '--name-only', head, 'HEAD', '--', *r['paths'])
              and not git(root, 'status', '--porcelain', '--untracked-files=all', '--', *task['scope']),
              '整合结果或主目录范围已变')
