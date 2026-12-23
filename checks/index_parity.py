"""Compare indexed and unindexed reads on the same disposable SQLite file."""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

from unittest.mock import patch
import baseline
from baseline import sandbox, seed, call, snapshot
from pilot import select_fixture_health

sys.path.insert(0, str(baseline.CORE))
from agent_dispatch import runtime


def run(root, mobile):
    repo = sandbox(root, mobile)
    db = seed(repo)
    source = select_fixture_health(repo, runtime.index.executable())
    def read(*args):
        with patch.object(baseline, 'CORE', source):
            r = call(repo, 'go', *args)
        if r.returncode:
            raise RuntimeError(r.stderr[:300])
        return json.loads(r.stdout)
    def queries():
        info = read('health')
        info.pop('events_index')
        assert info.pop('database_bytes')['dispatch'] == (repo/'.git/mobile-dispatch.sqlite3').stat().st_size
        return [info, read('inspection','--all'), read('inspection','--since','7'),
                read('task-status','a'), read('dependency-graph'),
                list(db.execute("""select rowid,id,data from events
                   where json_extract(data,'$.thread')=? order by rowid""", ('worker',)))]
    for stage in ('legacy','current'):
        if stage == 'current':
            r = call(repo,'project','blocked','a','fixture',request='one')
            assert r.returncode == 0, r.stderr
            assert db.execute("select count(*) from operation_bindings").fetchone()[0] == 1
        saved = snapshot(db)
        expected = queries()
        db.executescript("""create index events_by_task on events(id);
        create index by_thread on events(json_extract(data,'$.thread'));""")
        assert read('health')['events_index']
        assert expected == queries() and snapshot(db) == saved
        db.executescript('drop index by_thread; drop index events_by_task;')
        assert not read('health')['events_index']
        assert expected == queries() and snapshot(db) == saved
        print(stage, 'index parity, rollback, original rows OK')
    db.close()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp).resolve(), Path(sys.argv[1]).resolve())
