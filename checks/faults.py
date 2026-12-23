"""End-to-end fault probes. Every file and notification sink is a disposable fixture."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from contextlib import closing

from baseline import CORE, git
from observation import assess, DAY

sys.path.insert(0,str(CORE))
from agent_dispatch import notifications, runtime
from pilot import select_fixture_health


class Faults(unittest.TestCase):
    def setUp(self):
        scratch=tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root=Path(scratch.name).resolve()
        self.repo=self.root/'test'
        self.repo.mkdir()
        git(self.repo,'init','-q')
        git(self.repo,'-c','user.name=test','-c','user.email=fixture@invalid','commit','-qm','fixture','--allow-empty')
        self.ledger=self.repo/'.git/agent-dispatch.sqlite3'
        self.source = CORE
        self.cli('init')
        self.source = select_fixture_health(self.repo, runtime.index.executable(), 'agent')
        self.assertEqual(json.loads(self.cli('health'))['mode'], 'readonly')

    def cli(self,*args,cwd=None,python=False,fail=False,request=''):
        env=dict(PATH=os.environ['PATH'],HOME=str(Path.home()),GIT_CONFIG_GLOBAL=os.devnull,
                 GIT_CONFIG_NOSYSTEM='1',CODEX_THREAD_ID='boss',CODEX_HOME=str(self.root/'offline'),
                 BOARD_REQUEST_ID=request)
        if python:
            env['SUPER_CODEX_CORE']='python'
        res=subprocess.run([sys.executable,'-B',self.source/'dispatch.py',*args],cwd=cwd or self.repo,
                           capture_output=True,env=env,text=True,timeout=15)
        self.assertEqual(res.returncode!=0,fail,res.stderr[:300])
        return res.stdout

    def test_damaged_or_absent(self):
        before=self.ledger.read_bytes()
        self.ledger.rename(self.root/'backup')
        for python in (False,True):
            self.cli('init',python=python,fail=True)
            self.cli('health',python=python,fail=True)
            self.cli('plan','x','--goal','sample','--accept','test','--readonly',python=python,fail=True)
            self.assertFalse(self.ledger.exists())
        self.ledger.write_bytes(b'invalid')
        for python in (False,True):
            self.cli('health',python=python,fail=True)
            self.cli('plan','x','--goal','sample','--accept','test','--readonly',python=python,fail=True)
            self.assertEqual(self.ledger.read_bytes(),b'invalid')
        self.assertEqual((self.root/'backup').read_bytes(),before)

    def test_shared_worktree_separate_clone(self):
        peer=self.root/'peer'
        git(self.repo,'worktree','add','-q','--detach',str(peer))
        clone=self.root/'clone'
        git(self.root,'clone','-q','--no-local',str(self.repo),str(clone))
        self.cli('init',cwd=clone)
        original=json.loads(self.cli('health'))['generation']
        self.assertEqual(original,json.loads(self.cli('health',cwd=peer))['generation'])
        self.cli('health',cwd=clone,fail=True)
        self.source = select_fixture_health(clone, runtime.index.executable(), 'agent')
        self.assertNotEqual(original,json.loads(self.cli('health',cwd=clone))['generation'])

    def test_panel_and_board_retry(self):
        a=['board','add','decision','--topic','theme','--scope','*','--why','confirmed','--text']
        key=self.cli(*a,'blue',request='board-first')
        self.assertEqual(self.cli(*a,'blue',request='board-first'),key)
        self.cli(*a,'green',request='board-first',fail=True)
        self.assertNotEqual(self.cli(*a,'green'),key)
        self.assertEqual(self.cli('board','status').strip(),'on 2')
        html=self.cli('board','panel')
        self.assertIn('最后记录',html)
        self.assertNotIn('__HEALTH__',html)
        self.assertNotIn('__NOTES__',html)
        js=html.split('<script>')[1].split('</script>')[0]
        subprocess.run(['node','--check'],input=js,cwd=self.repo,text=True,timeout=10,check=True)

    def test_explicit_board_request_cross_entry(self):
        args = ['board','add','decision','--topic','theme','--scope','*','--why','confirmed','--text']
        for i,first in enumerate((True,False)):
            key = 'board-fixed-'+str(i)
            value = 'light'+str(i)
            before = self.cli(*args,value,request=key,python=first)
            self.assertEqual(self.cli(*args,value,request=key,python=not first),before)
            self.cli(*args,'changed'+str(i),request=key,python=not first,fail=True)
            self.cli(*args,'changed'+str(i),request=key,python=first,fail=True)
        self.assertEqual(self.cli('board','status').strip(),'on 2')

    def test_notifications_after_interruption(self):
        task=dict(id='t',state='blocked',decision_id='one',needs_user='same')
        common=self.ledger.parent
        (common/'agent-notifications.enabled').touch()
        with closing(sqlite3.connect(self.ledger)) as db, patch.object(notifications,'post') as sink:
            for decision in ['one','two']:
                task['decision_id']=decision
                db.execute('insert into events(id,data) values(?,?)',('t',json.dumps(task)))
                ref=notifications.reserve(db,task,['notice'])
                db.commit()
                def crash():
                    notifications.committed(common,'agent',task,'same')
                    raise RuntimeError('after submission')
                with self.assertRaises(RuntimeError):
                    notifications.consume(db,ref,'notice',crash)
                notifications.consume(db,ref,'notice',crash)
            self.assertEqual(sink.call_count,2)
            self.assertEqual([r['status'] for r in json.loads(self.cli('health'))['pending_or_unknown']],
                             ['unknown','unknown'])

    def test_observation_boundaries(self):
        # Unit inputs exercise both sides of the predicate. No observations
        # from this test may be appended to any real journal.
        rows=[dict(at=10+i*DAY,valid_until=11+i*DAY,delivery=str(i),policy=2,
                   synthetic=False,recovery_verified=True,paused=False,revoked=False,false_selection=False,
                   items=1,bytes=42,max_items=2,max_bytes=100,
                   expected_candidate=i%2==0,selected=i%2==0,protected_object=i%2!=0) for i in range(50)]
        self.assertEqual(assess(rows)['status'],'independent_review_required')
        self.assertFalse(assess(rows)['activation'])
        self.assertEqual(assess(rows[:-1])['status'],'observe')
        self.assertEqual(assess([dict(r,at=1) for r in rows])['status'],'observe')
        self.assertEqual(assess([dict(r,synthetic=True) for r in rows])['distinct_deliveries'],0)
        self.assertEqual(assess(rows+[dict(rows[-1],policy=3)])['status'],'observe')
        compact=[dict(r,at=1) for r in rows]
        self.assertEqual(assess(compact+[rows[-1]])['elapsed'],0)
        for invalid in (dict(delivery=' '),dict(bytes=101),dict(items=3),dict(paused=None),dict(synthetic=None)):
            self.assertEqual(assess(rows+[dict(rows[-1],**invalid)])['status'],'stop_and_investigate')
        for key in ('false_selection','revoked','paused','selected'):
            self.assertEqual(assess(rows+[dict(rows[-1],**{key:True})])['status'],'stop_and_investigate')


if __name__=='__main__':
    unittest.main()
