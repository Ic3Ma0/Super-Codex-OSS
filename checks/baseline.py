"""Offline recovery drill. Never open a project database."""
import json, os, shutil, sqlite3, subprocess, sys, tempfile
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]


def git(root, *args):
    return subprocess.check_output(['git', *args], cwd=root, text=True,
                                   env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull,
                                            GIT_CONFIG_NOSYSTEM='1')).strip()


def sandbox(root, mobile):
    repo = root / 'mobile'
    tools = repo / 'tools'
    tools.mkdir(parents=True)
    git(repo, 'init', '-q')
    (root / 'Super-Codex').symlink_to(CORE, target_is_directory=True)
    for pattern in ('dispatch.py','dispatch_project.py','simulator_delivery.py',
                    'test_dispatch.py','device_tests/*.py','device_tests/UIT.swift',
                    'device_tests/search.dart.in','device_tests/UIT.xcodeproj/project.pbxproj'):
        for src in (mobile / 'tools').glob(pattern):
            dst = tools / src.relative_to(mobile / 'tools')
            dst.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(src, dst)
    git(repo, '-c','user.name=fixture','-c','user.email=fixture@invalid',
        'commit','--allow-empty','-qm','fixture')
    return repo


def seed(repo):
    db = sqlite3.connect(repo/'.git/mobile-dispatch.sqlite3')
    db.executescript("""create table coordinator(id integer primary key,data text);
    insert into coordinator values(1,'{"current":"boss","retired":[],"pending":null}');
    create table events(id text,data text,at text default current_timestamp);""")
    for k in 'abcdefg':
        t = dict(id=k,state='running',thread='worker',scope=['x'],delivery='claimed',dispatch_id='d'+k)
        if k=='f':
            t.update(state='done',acked=False,event_id=12,panel={'revision':1},after=['a'])
        db.execute('insert into events(id,data) values (?,?)',(k,json.dumps(t)))
    db.commit()
    return db


def call(repo, route, *args, request=''):
    entry = repo/'tools/dispatch.py' if route=='project' else CORE/'dispatch.py'
    env = dict(PATH=os.environ['PATH'], HOME=str(Path.home()), GIT_CONFIG_GLOBAL=os.devnull,
               CODEX_HOME=str(repo.parent/'offline'),CODEX_REQUEST_ID=request,
               CODEX_THREAD_ID='boss' if args[0]=='ack' else 'worker')
    if route=='python':
        env['SUPER_CODEX_CORE']='python'
    return subprocess.run([sys.executable,'-B',entry,*args],cwd=repo,env=env,
                          capture_output=True,text=True,timeout=10)


def snapshot(db):
    assert db.execute('pragma integrity_check').fetchall()==[('ok',)]
    return {name:db.execute('select rowid,* from "'+name+'" order by rowid').fetchall()
            for name, in db.execute("select name from sqlite_master where type='table'")}


def drill(root, mobile):
    repo = sandbox(root, mobile)
    git(repo,'update-ref','refs/recovery/start','HEAD')
    db = seed(repo)
    compat = root/'compat'
    compat.mkdir()
    git(compat,'init','-q')
    legacy = sqlite3.connect(compat/'.git/agent-dispatch.sqlite3')
    db.backup(legacy)
    notes = sqlite3.connect(repo/'.git/mobile-board.sqlite3')
    notes.executescript("create table notes(id,data); insert into notes values('n','original')")
    for phase in ('legacy','current'):
        if phase=='current':
            for k,route in zip('abc',('go','python','project')):
                r = call(compat if route=='python' else repo,route,'blocked',k,'fixture',request=k)
                assert r.returncode==0, (route,r.stderr)
                src = legacy if route=='python' else db
                assert json.loads(src.execute('select data from events where id=? order by rowid desc limit 1',(k,)).fetchone()[0])['state']=='blocked'
            assert db.execute('select count(*) from request_receipts').fetchone()[0]>=2
        bundle = root/(phase+'.bundle')
        git(repo,'bundle','create',str(bundle),'--all')
        other = root/phase
        git(root,'clone','-q',str(bundle),str(other))
        git(other,'fetch','-q',str(bundle),'refs/recovery/start:refs/recovery/start')
        assert git(other,'rev-parse','refs/recovery/start')==git(repo,'rev-parse','HEAD')
        for source,kind in ((db,'dispatch'),(notes,'board'),(legacy,'compat')):
            dst=sqlite3.connect(other/'.git'/('mobile-'+kind+'.sqlite3'))
            source.backup(dst)
            assert snapshot(dst)==snapshot(source)
            dst.close()
        print(phase,'restored',len(snapshot(db)['events']),'events, refs and notes')
    legacy.close()
    db.close()
    notes.close()


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:
        drill(Path(tmp).resolve(),Path(sys.argv[1]).resolve())
