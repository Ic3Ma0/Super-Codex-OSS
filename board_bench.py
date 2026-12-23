"""Reproducible process-inclusive benchmark. Synthetic data stays in temporary repos."""
import argparse
import json
import math
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from tests.test_board_index import BASE, CASES, TASKS, seed

def bench(root, script, cases, rule, rounds):
    for engine in ('python','indexed','go'):
        times, counts, lengths, fallback = [], [], [], 0
        hits = misses = noise = 0
        diffs = []
        for i in range(1+rounds*len(cases)):
            q, paths, labels = cases[max(0,i-1)%len(cases)]
            cmd = [sys.executable,'-B',script,'board','find',q,'--engine',engine,'--trace']
            if paths:
                cmd += ['--scope',*paths]
            start = time.perf_counter()
            proc = subprocess.run(cmd,cwd=root,text=True,capture_output=True,check=True,timeout=5)
            ms = (time.perf_counter()-start)*1000
            trace = json.loads(proc.stderr.splitlines()[-1])
            out = proc.stdout.strip()
            result = {l.split()[1] for l in out.splitlines() if l.startswith('- ')}
            if not i:
                cold = round(ms,1),trace['engine']
                continue
            times.append(ms)
            lengths.append(len(out))
            counts.append(trace.get('candidates'))
            fallback += trace['engine'] not in (engine, 'native-go')
            if i<=len(cases):
                assert rule in result and len(out)<=780, out
                assert 'old' not in result or '漂移待核' in out
                assert 'live-next' not in result or '未交付' in out
                assert 'base' not in result or 'local' not in result
                result.discard(rule)
                hits+=len(result&labels)
                misses+=len(labels-result)
                noise+=len(result-labels)
                if result!=labels:
                    diffs.append((q,sorted(labels-result),sorted(result-labels)))
        print(json.dumps(dict(engine=engine, first_ms_engine=cold, n=len(times),
               p50=round(statistics.median(times),1),p95=round(sorted(times)[math.ceil(.95*len(times))-1],1),
               over450=sum(t>450 for t in times),fallback=fallback,max_chars=max(lengths),
               max_candidates=max((c for c in counts if c is not None),default=None),hits=hits,miss=misses,noise=noise,diffs=diffs),ensure_ascii=False),flush=True)


def synthetic(size, rounds):
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        subprocess.run(['git','init','-q'],cwd=root,check=True)
        folder = root/'.git'
        with sqlite3.connect(folder/'agent-dispatch.sqlite3') as db:
            db.execute('CREATE TABLE events(id TEXT,data TEXT)')
            db.execute('INSERT INTO events VALUES(?,?)',('next',json.dumps(TASKS['next'])))
        with sqlite3.connect(folder/'agent-board.sqlite3') as db:
            seed(db,size)
        (folder/'agent-board.enabled').write_text('1')
        print('synthetic',size,flush=True)
        bench(root,BASE/'dispatch.py',CASES,'global',rounds)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--rounds',type=int,default=2)
    a=parser.parse_args()
    for size in (1000,10000):
        synthetic(size,a.rounds)
