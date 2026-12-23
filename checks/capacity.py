"""One bounded offline sample series. No real repository paths accepted."""
from contextlib import closing
import concurrent.futures
import json
import math
import os
import resource
import sqlite3
import subprocess
import sys
import tempfile
import shutil
import platform
import time
from pathlib import Path
from baseline import CORE, git

sys.path.insert(0,str(CORE))
from agent_dispatch import runtime


def sample(repo, *args):
    result = subprocess.run([binary,'core',*args],cwd=repo,capture_output=True,timeout=15,
                            env=dict(PATH=os.environ['PATH'],CODEX_HOME=str(repo/'empty')))
    if result.returncode:
        raise RuntimeError(result.stderr[:200])
    return json.loads(result.stdout)


def elapsed(start):
    return round((time.perf_counter()-start)*1000,3)


def fixture(repo, count):
    repo.mkdir()
    git(repo,'init','-q')
    path=repo/'.git/agent-dispatch.sqlite3'
    with closing(sqlite3.connect(path)) as db:
        db.execute('create table events(id text,data text,at text default current_timestamp)')
        db.executemany('insert into events(id,data) values(?,?)',(
            (str(i),json.dumps(dict(id=str(i),thread='w'+str(i%80),state=state,scope=[])))
            for i in range(count) for state in ('running','blocked' if i%10==0 else 'done')))
        db.commit()
        size=path.stat().st_size
        start=time.perf_counter()
        db.execute('create index events_by_task on events(id)')
        db.execute("create index by_thread on events(json_extract(data,'$.thread'))")
        db.commit()
        return dict(rows=count*2,initial_bytes=size,extra_bytes=path.stat().st_size-size,build_ms=elapsed(start))


def report(name, samples):
    print(json.dumps(dict(metric=name,n=len(samples),p95_ms=sorted(samples)[math.ceil(.95*len(samples))-1],
                          max_ms=max(samples),first_ms=samples[0])),flush=True)


def measure(home,n):
    one=home/'single'
    print(fixture(one,10000),flush=True)
    many=[home/str(i) for i in range(20)]
    for repo in many:
        fixture(repo,500)
    def inspect(repo):
        result=sample(repo,'inspection')
        assert result['action_required_count']==(1000 if repo==one else 50)
    print(dict(parent_fds_before=len(os.listdir('/dev/fd'))),flush=True)
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        for name,fn in [('status',lambda:sample(one,'task-status','42')),
                        ('single',lambda:inspect(one)),('overview',lambda:list(pool.map(inspect,many)))]:
            for phase in ('fresh_copy','repeated'):
                times=[]
                timeouts=0
                for i in range(n):
                    try:
                        if phase=='fresh_copy':
                            with tempfile.TemporaryDirectory(dir=home) as tmp:
                                roots=[]
                                for src in (many if name=='overview' else [one]):
                                    dst=Path(tmp)/src.name
                                    shutil.copytree(src,dst)
                                    roots.append(dst)
                                start=time.perf_counter()
                                if name=='status':
                                    assert sample(roots[0],'task-status','42')['id']=='42'
                                elif name=='single':
                                    assert sample(roots[0],'inspection')['action_required_count']==1000
                                else:
                                    list(pool.map(inspect,roots))
                                times.append(elapsed(start))
                        else:
                            start=time.perf_counter()
                            fn()
                            times.append(elapsed(start))
                    except subprocess.TimeoutExpired:
                        timeouts+=1
                        times.append(elapsed(start))
                print(name,phase,'timeouts',timeouts,flush=True)
                report(name+'_'+phase,times)
                assert timeouts==0
    times=[]
    path=one/'.git/agent-dispatch.sqlite3'
    before=path.stat().st_size
    with closing(sqlite3.connect(path)) as db:
        for i in range(n):
            db.execute('begin immediate')
            start=time.perf_counter()
            db.execute("insert into events(id,data) select id,data from events where id='42' order by rowid desc limit 1")
            db.commit()
            times.append(elapsed(start))
    report('sqlite_append_lock',times)
    print(dict(parent_fds_after=len(os.listdir('/dev/fd')),growth_bytes=path.stat().st_size-before,
               reservations='not used in read benchmark'),flush=True)
    r=resource.getrusage(resource.RUSAGE_CHILDREN)
    print(dict(cpu_seconds=r.ru_utime+r.ru_stime,child_maxrss=r.ru_maxrss))


if __name__=='__main__':
    status=runtime.status()
    assert status['state']=='ready'
    binary=status['path']
    print(dict(version=status['version'],machine=platform.machine(),system=platform.system(),
               cpu_count=os.cpu_count(),processes='fresh CLI per read',disk_cache='uncontrolled'),flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        measure(Path(tmp).resolve(),100)
