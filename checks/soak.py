"""Bounded synthetic stability run. No external repositories, polling service or scheduler."""
import argparse
import concurrent.futures
from contextlib import closing
import json
import os
from pathlib import Path
import resource
import select
import shutil
import subprocess
import sys
import sqlite3
import tempfile
import time

import capacity

HORIZON = 72 * 3600


def prepare_admission(root, projects):
    # A private HOME and a copied, validated binary isolate even the shared
    # reservations database. No emulators, sockets or external tools run.
    home = root/'home'
    binary = Path(capacity.binary)
    target = home/'.cache/super-codex'/binary.parent.name/binary.name
    target.parent.mkdir(parents=True)
    for path in (binary, binary.with_suffix('.sha256')):
        shutil.copyfile(path, target.parent/path.name)
    target.chmod(0o700)
    for project in projects:
        common = project/'.git'
        with closing(sqlite3.connect(common/'agent-dispatch.sqlite3')) as db:
            db.execute('create table coordinator(id integer primary key,data text)')
            db.execute('insert into coordinator values(1,?)', (json.dumps(dict(current='boss',retired=[])),))
            db.commit()
        pin = dict(readonly=False, release=capacity.runtime.manifest(common,'agent'),
                   routing='off', review='off', learning='off', resources='enforce',
                   device='fixture-only', reserve_bytes=1024, peak_bytes=1024)
        (common/'agent-pilot.json').write_text(json.dumps(pin))
    return dict(PATH=os.environ['PATH'], HOME=str(home), CODEX_HOME=str(home/'offline'),
                GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', CODEX_THREAD_ID='w0')


def exercise_admission(env, first, other):
    # The real launcher must exclude a competing holder in a separate project.
    cmd = [sys.executable, '-B', capacity.CORE/'dispatch.py', 'resource-hold', '0']
    with subprocess.Popen(cmd, cwd=first, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as proc:
        if not select.select([proc.stdout], [], [], 15)[0]:
            raise TimeoutError('admission handshake')
        if proc.stdout.readline() != 'reserved\n':
            _, error = proc.communicate(timeout=15)
            if '资源等待 wait' in error:
                return False
            raise RuntimeError(error[:200])
        rival = subprocess.run(cmd, cwd=other, env=env, capture_output=True, text=True,
                               input='finished\n', timeout=15)
        assert rival.returncode and '资源等待 wait' in rival.stderr
        _, error = proc.communicate('finished\n', timeout=15)
        assert not proc.returncode and not error, error[:200]
    path = Path(env['HOME'])/'.local/share/super-codex/reservations.sqlite3'
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        assert db.execute('select holders from preview_pool').fetchall()==[('{}',)]
    return True


def observe(root, duration):
    capacity.binary = str(capacity.runtime.index.executable())
    projects = [root/str(i) for i in range(20)]
    for project in projects:
        capacity.fixture(project, 500)
    big = root/'large'
    capacity.fixture(big, 10000)
    env = prepare_admission(root, projects)
    build = capacity.runtime.status()
    assert build['state']=='ready'
    started = time.monotonic()
    wall_start = time.time()
    print(json.dumps(dict(start=wall_start, seconds_requested=duration, version=build['version'], sha256=build['sha256'],
                          pid=os.getpid(), mode='isolated')),flush=True)
    acquired = [0]*len(projects)
    last = started
    gap = 0
    start_fds = len(os.listdir('/dev/fd'))
    visits = [0]*len(projects)
    maximum = 0
    committed = 0
    tick = 0
    while True:
        now = time.monotonic()
        gap = max(now-last, gap)
        last = now
        i = tick % len(projects)
        acquired[i] += exercise_admission(env, projects[i], projects[(i+1)%len(projects)])
        dbpath = projects[i]/'.git/agent-dispatch.sqlite3'
        # Exercise both a committed event and a rolled-back tail on every pass.
        with closing(sqlite3.connect(dbpath,timeout=1)) as db:
            db.execute("insert into events(id,data) select id,data from events where id='1' order by rowid desc limit 1")
            db.commit()
            committed += 1
            db.execute("insert into events(id,data) values('incomplete','{}')")
            db.rollback()
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            order = list(range(i,len(projects))) + list(range(i))
            results = pool.map(lambda n:capacity.sample(projects[n],'inspection'),order)
            for index,result in zip(order,results):
                assert result['action_required_count']==50
                visits[index]+=1
        assert capacity.sample(big,'inspection')['action_required_count']==1000
        maximum=max(maximum,time.monotonic()-now)
        tick+=1
        elapsed=time.monotonic()-started
        if tick<=3 or tick%15==0:
            print(json.dumps(dict(seconds=elapsed,cycles=tick,minimum_visits=min(visits),
                                  handles=len(os.listdir('/dev/fd')),longest_gap=gap,reservations=sum(acquired))),flush=True)
        if elapsed>=duration or time.time()-wall_start>duration+120:
            break
        time.sleep(min(60,duration-elapsed))
    rows=0
    for project in projects:
        with closing(sqlite3.connect(project/'.git/agent-dispatch.sqlite3')) as db:
            assert db.execute('pragma integrity_check').fetchall()==[('ok',)]
            rows+=db.execute('select count(*) from events').fetchone()[0]
            assert not db.execute("select 1 from events where id='incomplete'").fetchone()
    assert rows==len(projects)*1000+committed and min(visits)==max(visits)
    usage=resource.getrusage(resource.RUSAGE_CHILDREN)
    assert build == capacity.runtime.status()
    print(json.dumps(dict(sha256=build['sha256'], real_elapsed_seconds=elapsed, wall_elapsed_seconds=time.time()-wall_start,
                          cycles=tick,longest_cycle=maximum,maximum_gap=gap,
                          committed=committed,fd_delta=len(os.listdir('/dev/fd'))-start_fds,
                          child_maxrss=usage.ru_maxrss,cpu_seconds=usage.ru_utime+usage.ru_stime,
                          duration_observed=elapsed>=HORIZON and time.time()-wall_start>=HORIZON and gap<120 and maximum<120 and min(acquired)>0 and len(os.listdir('/dev/fd'))==start_fds,
                          fixture_reservations=acquired, admission_waits=tick-sum(acquired), activation=False)),flush=True)


if __name__=='__main__':
    if not __debug__:
        raise SystemExit('assertions required')
    parser=argparse.ArgumentParser()
    parser.add_argument('--seconds',type=int,required=True)
    args=parser.parse_args()
    if not 1<=args.seconds<=HORIZON:
        parser.error('choose 1 to 259200 seconds')
    with tempfile.TemporaryDirectory() as d:
        observe(Path(d).resolve(),args.seconds)
