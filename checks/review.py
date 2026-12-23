"""Independent public-entry counterexamples. Only synthetic ledgers and fake effects."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from baseline import CORE, git, seed, sandbox
sys.path.insert(0, str(CORE))
from agent_dispatch import cli, state_model, notifications, runtime


class Independent(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = sandbox(self.root, mobile)
        self.db = seed(self.project)
        self.addCleanup(self.db.close)
        self.generic = self.root / 'generic'
        self.generic.mkdir()
        git(self.generic, 'init', '-q')
        self.other = sqlite3.connect(self.generic/'.git/agent-dispatch.sqlite3')
        self.addCleanup(self.other.close)
        self.db.backup(self.other)

    def run_cli(self, *args, error=False, project=False, **env):
        repo = self.project if project else self.generic
        tool = repo/'tools/dispatch.py' if project else CORE/'dispatch.py'
        proc = subprocess.run([sys.executable, '-B', tool, *args], cwd=repo,
            env=dict(dict(os.environ, CODEX_THREAD_ID='worker'), **env),
            text=True, capture_output=True, timeout=10)
        self.assertEqual(bool(proc.returncode), error, (args, proc.stderr, proc.stdout[:120]))
        return proc.stdout

    def test_compat_without_binary(self):
        for adapter in (True, False):
            with self.subTest(adapter=adapter):
                self.run_cli('blocked','a','evidence', project=adapter, HOME=str(self.root),
                             SUPER_CODEX_CORE='python', error=True)

    def test_legacy_gate(self):
        self.other.execute("""update events set data=json_set(data,'$.state','blocked',
                               '$.after',json('["missing"]')) where id='a'""")
        self.other.commit()
        self.run_cli('resume','a','old', SUPER_CODEX_CORE='python',error=True)

    def test_prepared_not_claimed(self):
        self.other.execute("update events set data=json_set(data,'$.delivery','prepared') where id='a'")
        self.other.commit()
        self.run_cli('blocked','a','old', error=True)

    def test_replaced_receipt(self):
        self.run_cli('blocked','a','why',CODEX_REQUEST_ID='q')
        self.other.execute("update request_receipts set result=json_set(result,'$.state','done')")
        self.other.commit()
        self.run_cli('blocked','a','why',CODEX_REQUEST_ID='q',error=True)

    def test_ack_ambiguous(self):
        self.other.execute("insert into events(id,data) values('other',json_set((select data from events where id='f'),'$.id','other'))")
        self.other.commit()
        self.run_cli('ack','12',CODEX_THREAD_ID='boss',error=True)

    def test_lost_coordinator(self):
        self.db.execute('delete from coordinator')
        self.db.commit()
        self.run_cli('blocked','a','old', project=True,error=True)

    def test_changed_round_at_same_row(self):
        env = dict(CODEX_REQUEST_ID='old')
        self.run_cli('blocked','a','why',**env)
        self.run_cli('resume','a','recovered')
        self.other.execute("update events set data=json_set(data,'$.dispatch_id','other') where rowid=8")
        self.other.commit()
        self.run_cli('blocked','a','why',error=True,**env)

    def test_dependency_consistency(self):
        d = dict(kind='external',id='x')
        for edges in [[dict(d,satisfied=False),dict(d,satisfied=True)], [dict(d,kind=[],satisfied=True)]]:
            with self.subTest(edges=edges):
                self.assertFalse(state_model.dependency_report(dict(dependencies=edges),{})['satisfied'])
        self.assertIn('lost',cli.waiting_note(dict(after=['lost'],scope=[]),{}))
        self.assertTrue(state_model.dependency_report(dict(behind=['old']),{'old':dict(state='cancel')})['satisfied'])

    def test_invalid_pilot(self):
        common = self.project/'.git'
        pin = dict(release=runtime.manifest(common,'mobile'),readonly=False,resources='off',
                   review='typo',learning='off',routing='off')
        (common/'mobile-pilot.json').write_text(json.dumps(pin))
        self.run_cli('blocked','a','why',project=True,SUPER_CODEX_CORE='python',error=True)

    def test_acked_completion_does_not_drop_intent(self):
        db = self.db
        ref = notifications.reserve(db,dict(id='f'),['notice'])
        db.execute("insert into events(id,data) select id,json_set(data,'$.acked',json('true')) from events where id='f'")
        db.commit()
        with patch.object(notifications,'post',return_value='submitted') as post:
            for _ in range(2):
                notifications.consume(db,ref,'notice',post)
            self.assertEqual(post.call_count,1)


if __name__ == '__main__':
    mobile = Path(sys.argv.pop(1)).resolve()
    unittest.main()
