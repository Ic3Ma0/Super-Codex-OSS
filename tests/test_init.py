"""First attachment contract. All repositories, bindings and notes are disposable."""
import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from agent_dispatch.board_index import binary

ROOT = Path(__file__).resolve().parents[1]
PY = [sys.executable, '-B', ROOT/'dispatch.py']
GO = [binary(), 'core']
ADD = ['board','add','decision','--scope','*','--topic','color','--text','blue','--why','confirmed']


class FirstAttachment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.bin = self.base/'bin'
        self.bin.mkdir()
        (self.bin/'git').symlink_to(shutil.which('git'))
        self.a = self.repo('one')
        self.b = self.repo('two')

    def repo(self, name):
        path = self.base/name
        subprocess.check_call(['git','init','-q',path])
        subprocess.check_call(['git','-c','user.name=fixture','-c','user.email=test@invalid',
                               '-c','core.hooksPath=/dev/null','-c','commit.gpgsign=false',
                               'commit','--allow-empty','-qm','root'],cwd=path)
        return path

    def invoke(self, path, who, *args, entry=PY, fail=False, stdin=None):
        env = dict(os.environ, CODEX_THREAD_ID=who, PYTHONPATH=str(ROOT), GIT_OPTIONAL_LOCKS='0')
        if entry==GO:
            env['PATH']=str(self.bin)
        result=subprocess.run([*entry,*args],env=env,cwd=path,input=stdin,text=True,
                              capture_output=True,timeout=15)
        self.assertEqual(result.returncode!=0,fail,result.stderr)
        return result.stdout.strip()

    def test_isolation(self):
        call=self.invoke
        for repo,who,entry in [(self.a,'alice',PY),(self.b,'bob',GO)]:
            call(repo,'','init',entry=entry,fail=True)
            self.assertFalse(list((repo/'.git').glob('agent-*')))
            self.assertEqual(json.loads(call(repo,who,'init',entry=entry))['current'],who)
            self.assertEqual(call(repo,who,'board','status',entry=entry),'on 0')
            call(repo,who,'board','index','check',entry=entry)
        call(self.a,'bob',*ADD,fail=True)
        key=call(self.a,'alice',*ADD)
        worker=self.base/'worker'
        subprocess.check_call(['git','worktree','add','-q','--detach',worker],cwd=self.a)
        call(worker,'alice','init',entry=GO,fail=True)
        self.assertIn(key,call(worker,'alice','board','find','color'))
        self.assertNotIn(key,call(self.b,'bob','board','find','color'))
        call(self.b,'bob','board','add',entry=GO,stdin=json.dumps(dict(kind='decision',
             scope='*',topic='shape',text='round',why='confirmed')))
        self.assertIn('round',call(self.b,'bob','board','find','shape',entry=GO))
        for repo,who,entry in [(self.a,'alice',GO),(self.b,'bob',PY)]:
            call(repo,who,'board','off')
            db=repo/'.git/agent-board.sqlite3'
            before=db.read_bytes()
            call(repo,'other','init',entry=entry,fail=True)
            call(repo,who,'init',entry=entry)
            self.assertEqual(call(repo,who,'board','status'),'off')
            self.assertEqual(db.read_bytes(),before)
            self.assertEqual(call(repo,who,'board','on'),'on 1')

    def test_prefix_and_history(self):
        custom=[sys.executable,'-B','-c',
                'from agent_dispatch.cli import main,Policy; main(type("Other",(Policy,),dict(prefix="other")))']
        self.invoke(self.a,'alice','init',entry=custom)
        self.invoke(self.a,'alice',*ADD,entry=custom)
        self.invoke(self.a,'bob','init',entry=GO)
        self.assertEqual(self.invoke(self.a,'bob','board','status'),'on 0')
        self.assertEqual(self.invoke(self.a,'alice','board','status',entry=custom),'on 1')
        with sqlite3.connect(self.b/'.git/agent-dispatch.sqlite3') as db:
            db.execute('create table coordinator(id integer primary key,data text)')
            db.execute('insert into coordinator values(1,?)',(json.dumps(dict(current='old',retired=[],pending=None)),))
        for entry in [PY,GO]:
            self.invoke(self.b,'old','init',entry=entry)
            self.assertFalse(list((self.b/'.git').glob('agent-board*')))

    def test_interrupted(self):
        crash=[sys.executable,'-B','-c',"""
import os
from agent_dispatch.cli import main
link=os.link
def interrupted(src,dst):
    if str(dst).endswith('.enabled'):os._exit(73)
    link(src,dst)
os.link=interrupted
main()
"""]
        for repo in [self.a,self.b]:
            self.invoke(repo,'alice','init',entry=crash,fail=True)
            self.assertTrue((repo/'.git/agent-board.sqlite3').exists())
            self.invoke(repo,'bob','init',entry=GO,fail=True)
            self.assertEqual(self.invoke(repo,'alice','board','status'),'off')
        self.invoke(self.a,'alice','init',entry=GO)
        self.assertEqual(self.invoke(self.a,'alice','board','status'),'on 0')
        self.invoke(self.b,'alice','board','off')
        self.invoke(self.b,'alice','init')
        self.assertEqual(self.invoke(self.b,'alice','board','status'),'off')

    def test_prior_board_and_failed_setup(self):
        for repo,entry in [(self.a,PY),(self.b,GO)]:
            flag=repo/'.git/agent-board.enabled'
            db=repo/'.git/agent-board.sqlite3'
            flag.mkdir()
            self.invoke(repo,'owner','init',entry=entry,fail=True)
            self.assertFalse((repo/'.git/agent-dispatch.sqlite3').exists())
            flag.rmdir()
            self.invoke(repo,'owner','board','on',entry=GO)
            self.invoke(repo,'owner','board','off')
            db.chmod(0o600)
            before=db.read_bytes(),db.stat().st_mode,flag.stat().st_mode
            self.invoke(repo,'owner','init',entry=entry)
            self.assertEqual(self.invoke(repo,'owner','board','status'),'off')
            self.assertEqual(before,(db.read_bytes(),db.stat().st_mode,flag.stat().st_mode))

    def test_handoff_does_not_reenable(self):
        self.invoke(self.a,'owner','init')
        self.invoke(self.a,'owner','board','off')
        self.invoke(self.a,'owner','handoff','reserve',entry=GO)
        for entry in [PY,GO]:
            self.invoke(self.a,'owner','init',entry=entry,fail=True)
            self.assertEqual(self.invoke(self.a,'owner','board','status',entry=entry),'off')

    def test_concurrent(self):
        def start(i):
            cmd=PY if i%2 else GO
            return subprocess.run([*cmd,'init'],cwd=self.a,capture_output=True,text=True,timeout=15,
                                  env=dict(os.environ,CODEX_THREAD_ID=str(i)))
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            results=list(pool.map(start,range(6)))
        winners=[i for i,r in enumerate(results) if r.returncode==0]
        self.assertEqual(len(winners),1)
        self.assertEqual(self.invoke(self.a,str(winners[0]),'board','status'),'on 0')
        self.assertFalse(list((self.a/'.git').glob('.init-*')))

if __name__=='__main__':
    unittest.main()
