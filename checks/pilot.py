"""Offline read-only rollout drill. All project pointers live in TemporaryDirectory."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from baseline import sandbox, seed, snapshot, git

BASE = os.getenv('SC_BASELINE_COMMIT', 'HEAD')
SOURCE = Path(__file__).resolve().parents[1]


def digest(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('unverified file')
    return hashlib.sha256(path.read_bytes()).hexdigest()


def release(folder, rev):
    folder.mkdir()
    archive = subprocess.check_output(['git', 'archive', rev], cwd=SOURCE)
    subprocess.run(['tar', '-xf', '-'], input=archive, cwd=folder, check=True)
    status = json.loads(subprocess.check_output(
        [sys.executable, '-B', 'dispatch.py', 'core-status'], cwd=folder,
        env={'PATH': os.environ['PATH'], 'HOME': str(Path.home())}))
    if status['state'] != 'ready' or digest(Path(status['path'])) != status['sha256']:
        raise ValueError('upgrade and verify this revision separately')
    return Path(status['path'])


def manifest(binary, repo):
    return {str(p): digest(p) for p in [binary, *sorted((repo/'tools').glob('*.py'))]}


def publish(pointer, data, interrupt=False):
    with tempfile.NamedTemporaryFile(dir=pointer.parent, mode='w', delete=False) as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    if not interrupt:
        os.replace(f.name, pointer)


def inspect(repo, pin):
    binary = Path(pin['binary'])
    if manifest(binary, repo) != pin['files']:
        raise ValueError('changed release or adapter')
    return json.loads(subprocess.check_output(
        [binary, 'core', 'inspection'], cwd=repo,
        env={'PATH': os.environ['PATH'], 'CODEX_HOME': str(repo.parent/'offline'),
             'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}, timeout=10))


def run(root, mobile):
    candidate = git(SOURCE, 'rev-parse', 'HEAD')
    old, new = (release(root/name, rev) for name, rev in [('old', BASE), ('new', candidate)])
    assert old != new
    projects = [sandbox(root/name, mobile) for name in ('pilot', 'control')]
    def pin(repo, binary):
        return dict(binary=str(binary), files=manifest(binary, repo))
    def active(repo):
        return json.loads((repo/'.git/active').read_text())
    for repo in projects:
        db = seed(repo)
        db.close()
        publish(repo/'.git/active', pin(repo, old))
    repo, control = projects
    pointer = repo/'.git/active'
    before = active(repo)
    task = repo/'.git/inflight'
    publish(task, before)
    import sqlite3
    db = sqlite3.connect(repo/'.git/mobile-dispatch.sqlite3')
    rows = snapshot(db)
    after = pin(repo, new)
    publish(pointer, after, interrupt=True)
    assert active(repo) == before
    inspect(repo, before)
    publish(pointer, after)
    assert active(repo) == after and active(control) == pin(control, old)
    inspect(repo, active(repo))
    assert json.loads(task.read_text()) == before
    inspect(repo, json.loads(task.read_text()))
    inspect(control, active(control))
    publish(pointer, before)
    assert active(repo) == before
    inspect(repo, active(repo))
    assert rows == snapshot(db)
    db.close()
    with (repo/'tools/dispatch_project.py').open('a') as adapter:
        adapter.write('\n# changed in sandbox\n')
    try:
        inspect(repo, before)
    except ValueError as err:
        assert str(err) == 'changed release or adapter'
    else:
        raise AssertionError('adapter drift allowed')
    print(candidate, old.parent.name, new.parent.name, 'interruption, pin, control, rollback, drift OK')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp).resolve(), Path(sys.argv[1]).resolve())


def select_fixture_health(project, binary, prefix="mobile"):
    """Install health only on a private copy created by sandbox()."""
    import shutil
    import readonly_release as rr

    root = project.parent/'Super-Codex'
    if prefix == 'mobile':
        assert root.is_symlink() and root.resolve() == SOURCE
        root.rename(root.with_name('original-fixture-source'))
    else:
        assert prefix == 'agent'
        root = project.parent/('health-'+project.name)
    root.mkdir()
    for name in ('dispatch.py', 'readonly_release.py'):
        shutil.copyfile(SOURCE/name, root/name)
    shutil.copytree(SOURCE/'agent_dispatch', root/'agent_dispatch',
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    releases = root/'.git/readonly-releases'
    target = releases/binary.parent.name/binary.name
    target.parent.mkdir(parents=True)
    shutil.copy2(binary, target)
    shutil.copyfile(binary.with_suffix('.sha256'), target.with_suffix('.sha256'))
    common = project/'.git'
    selection = dict(prefix=prefix, health=True, generation=rr.identity(common/(prefix+'-dispatch.sqlite3')),
                     adapter={name:digest(project/'tools'/name) for name in
                              ('dispatch.py', 'dispatch_project.py', 'simulator_delivery.py')} if prefix == 'mobile' else {})
    selection['adapter-info'] = True
    sources = {name:digest(root/'agent_dispatch'/(name+'.py')) for name in
               ('cli','board','board_index','evaluation','field','blind','bundle_restore')}
    publish(releases/'active.json', dict(launcher=digest(root/'readonly_release.py'), sources=sources,
              entry=digest(root/'dispatch.py'), projects={rr.identity(common):selection},
              commit='fixture', version=target.parent.name, sha256=digest(target)))
    return root
