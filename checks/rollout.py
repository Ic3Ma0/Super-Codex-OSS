"""Run the actual entry points against a temporary project and a simulated reader."""
from pathlib import Path
import json
import os
import select
import subprocess
import sys
import tempfile
from baseline import CORE, git, sandbox, seed, snapshot
from pilot import publish, select_fixture_health

sys.path.insert(0, str(CORE))
from agent_dispatch import runtime


def run(root, mobile):
    project = sandbox(root/'trial', mobile)
    other = sandbox(root/'control', mobile)
    data = seed(project)
    control = seed(other)
    pristine = snapshot(control)
    common = project/'.git'
    git(project,'add','tools')
    git(project,'-c','user.name=test','-c','user.email=test@example.invalid','commit','-qm','base')
    base = git(project,'rev-parse','HEAD')
    worker = root/'worker'
    git(project,'worktree','add','-qb','codex/a',str(worker))
    (worker/'lib').mkdir()
    # Data-only fixtures: the first change is wrong. A preview-only check of
    # the last change passes despite both a stale session and a frozen notice.
    def commit(name, values):
        (worker/'lib'/name).write_text('// PATCH_ONLY '+json.dumps(values)+'\n')
        git(worker,'add','lib')
        git(worker,'-c','user.name=test','-c','user.email=test@example.invalid','commit','-qm','private')
    commit('storage.dart',dict(yesterday='resume',same_day='resume',actual=[0,0,0]))
    commit('settings.kt',dict(preview=[0,1,2]))
    commit('view.swift',dict(expected=[0,1,2]))
    assert 'yesterday' not in git(worker,'diff','HEAD~1','HEAD')
    t = dict(id='a',state='running',goal='store data',accept='history across days, active today\ncompact frames match preview',scope=['lib'],
             thread='worker',delivery='claimed',dispatch_id='r1',base=base,directory=str(worker))
    data.execute("insert into events(id,data) values('a',?)",(json.dumps(t),))
    data.commit()
    pin = dict(release=runtime.manifest(common,'mobile'), readonly=False,
               routing='enforce',review='enforce',learning='off',resources='shadow',device='fixture',reserve_bytes=1024,peak_bytes=1024)
    pointer = common/'mobile-pilot.json'
    publish(pointer,pin,interrupt=True)
    assert not pointer.exists()

    source = CORE
    def cli(*args, who='worker', payload=None, cap='', fail='', generic=False, compat=False):
        env = dict(PATH=os.environ['PATH'],HOME=str(Path.home()),CODEX_HOME=str(root/'offline'),
                   CODEX_THREAD_ID=who,GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM='1',
                   SUPER_CODEX_REVIEW_CAPABILITY=cap)
        if compat:
            env['SUPER_CODEX_CORE']='python'
        tool = source/'dispatch.py' if generic else project/'tools/dispatch.py'
        r = subprocess.run([sys.executable,'-B',tool,*args],cwd=project,env=env,timeout=25,
                           text=True,capture_output=True,input=json.dumps(payload or {}))
        if fail:
            assert r.returncode and fail in r.stderr, (args,r.returncode,r.stderr[:300])
            return
        assert r.returncode==0, (args,r.stderr[:400])
        return json.loads(r.stdout)

    publish(pointer,pin)
    decision=cli('resource-shadow','a',generic=True)
    assert decision['mode']=='shadow' and decision['reserved'] is False
    assert cli('review','a','AUTHOR_ONLY preview passes')['assurance']['next']=='independent_review'
    cli('deliver','a',fail='独立复核待验')
    cli('integration-prepare','a',who='boss',generic=True,fail='独立复核待验')
    cli('done','a','skip',generic=True,fail='适配入口')
    grant = cli('assurance','grant','a',who='boss',payload=dict(reviewer='reader',readonly_context=True))
    reader='reader'
    def read(step, **values):
        return cli('assurance',step,'a',who=reader,cap=grant['capability'],payload=values)
    cli('assurance','brief','a',who='reader',fail='身份')
    assert 'ONLY' not in str(read('brief'))
    def inspect():
        read('lock',trigger='reopen next day and play compact notification',
             expected='history and matching frames',consequence='stale session or frozen rest')
        evidence=read('reveal')
        assert evidence['diff'].count('PATCH_ONLY')==3
        parts=[json.loads(row.split('PATCH_ONLY ')[1]) for row in evidence['diff'].splitlines()
               if row.startswith('+// PATCH_ONLY ')]
        observed={name:value for part in parts for name,value in part.items()}
        assert observed['same_day']=='resume' and observed['preview']==observed['expected']
        return evidence,observed

    evidence,broken=inspect()
    assert broken['yesterday']!='history' and broken['actual']!=broken['preview']
    outcome=read('verdict',fingerprint=evidence['fingerprint'],requirements='violation',quality='violation',
                 checks=[dict(index=1,status='violation',evidence='old session resumes'),
                         dict(index=2,status='violation',evidence='only one frame')],
                 experience='violation',location='lib/storage.dart:1',reproduce='reopen tomorrow, compare frames',
                 severity='high',verify='history and moving frames')
    assert outcome['next']=='repair'
    cli('deliver','a',fail='原作者修复')
    assert not (project/'lib').exists()
    cli('resume','a','reproduced')
    commit('storage.dart',dict(yesterday='history',same_day='resume',actual=[0,1,2]))
    review=cli('review','a','AUTHOR_ONLY regression passes')
    cli('assurance','brief','a',who='reader',cap=grant['capability'],fail='已变化')
    grant=cli('assurance','grant','a',who='boss',payload=dict(reviewer='new-reader',readonly_context=True))
    reader='new-reader'
    # Break the authorized reader before it supplies a counterexample. The
    # next session must see only the same brief. No dispatch or secret echo.
    command=[sys.executable,'-B',project/'tools/dispatch.py','assurance','session','a']
    env=dict(PATH=os.environ['PATH'],HOME=str(Path.home()),CODEX_HOME=str(root/'offline'),
             CODEX_THREAD_ID=reader, SUPER_CODEX_REVIEW_CAPABILITY=grant['capability'],
             GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM='1')
    first=subprocess.run(command,cwd=project,env=env,capture_output=True,text=True,input='',timeout=15)
    assert first.returncode and '复核中断' in first.stderr and 'ONLY' not in first.stdout
    cli('deliver','a',fail='独立复核待验')
    with subprocess.Popen(command,cwd=project,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE,text=True) as proc:
        def receive():
            assert select.select([proc.stdout],[],[],15)[0]
            line=proc.stdout.readline()
            assert grant['capability'] not in line and 'AUTHOR_ONLY' not in line
            return json.loads(line)
        def send(**values):
            print(json.dumps(values),file=proc.stdin,flush=True)
        try:
            brief=receive()
            assert 'ONLY' not in str(brief) and len(brief['criteria'])==2
            data.execute('begin immediate')
            data.rollback()
            send(trigger='reopen next day and play compact notification',
                 expected='history and matching frames',consequence='stale session or frozen rest')
            evidence=receive()
            assert evidence['diff'].count('PATCH_ONLY')==3
            parts=[json.loads(row.split('PATCH_ONLY ')[1]) for row in evidence['diff'].splitlines()
                   if row.startswith('+// PATCH_ONLY ')]
            fixed={k:v for part in parts for k,v in part.items()}
            assert fixed['same_day']=='resume' and fixed['yesterday']=='history'
            assert fixed['actual']==fixed['preview']==fixed['expected']
            send(fingerprint=evidence['fingerprint'],requirements='verified',quality='verified',
                 checks=[dict(index=1,status='verified',evidence='history and resume'),
                         dict(index=2,status='verified',evidence='matching frames')],
                 experience='verified',location='fixture',reproduce='reload',severity='none',verify='restart')
            assert receive()['next']=='project_acceptance' and proc.wait(10)==0
        finally:
            if proc.poll() is None: proc.terminate()
    cli('assurance','session','a',who=reader,cap=grant['capability'],fail='禁止另行重放',generic=True)
    (project/'dirty').write_text('dependency')
    cli('deliver','a',fail='复核证据已变化')
    (project/'dirty').unlink()
    cli('deliver','a')
    checkpoint=cli('checkpoint','a',review['review_token'],'integrated','verify devices')
    assert checkpoint['review_token']!=review['review_token']
    cli('done','a','no devices',fail='缺少模拟器')
    cli('done','a','bypass','--exempt','docs',compat=True,fail='应用改动不可免验')
    cli('assurance','revoke','a',who='boss')
    cli('done','a','stale',fail='独立复核待验')
    assert json.loads(data.execute("select data from events where id='a' order by rowid desc limit 1").fetchone()[0])['state']=='review'
    publish(pointer,dict(pin,readonly=True))
    source = select_fixture_health(project, runtime.index.executable())
    before=snapshot(data)
    for generic in (True, False):
        cli('blocked','a','changed',generic=generic,fail='只读')
        assert cli('health',generic=generic)['mode']=='readonly'
    publish(pointer,pin)
    with (project/'tools/dispatch_project.py').open('a') as f:
        f.write('\n# altered\n')
    cli('blocked','a','drift',fail='只读')
    cli('blocked','a','drift',fail='只读',generic=True)
    assert before==snapshot(data) and pristine==snapshot(control)
    control.close()
    data.close()
    print('Fixture only: real shims, first-commit faults, repair, new reader, checkpoint, dirty main, revocation, adapter veto, read-only rollback, unchanged control OK')


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as d:
        run(Path(d).resolve(),Path(sys.argv[1]).resolve())
