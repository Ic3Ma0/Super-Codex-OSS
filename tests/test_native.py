"""Disposable Git and SQLite only. Native processes see Git but no Python."""
import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from agent_dispatch import board, board_index

SCRIPT = Path(__file__).resolve().parents[1] / 'dispatch.py'


class Native(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base=Path(folder.name).resolve()
        self.root=base/'main'
        self.root.mkdir()
        self.common=self.root/'.git'
        self.peer=base/'worker'
        self.path=base/'bin'
        self.path.mkdir()
        (self.path/'git').symlink_to(shutil.which('git'))
        self.assertIsNone(shutil.which('python3',path=str(self.path)))
        def git(*args):
            return subprocess.check_output(['git',*args],cwd=self.root,text=True).strip()
        git('init','-q')
        (self.root/'CLAUDE.md').write_text('Use small steps\n')
        (self.root/'src').mkdir()
        (self.root/'src/file').write_text('content')
        git('add','.')
        git('-c','user.name=fixture','-c','user.email=fixture@invalid','commit','-qm','base')
        git('worktree','add','-q','--detach',str(self.peer))
        self.head=git('rev-parse','HEAD')
        b,flag,self.ledger=board.files(self.common,'agent')
        flag.write_text('1')
        self.flag=flag
        self.db=sqlite3.connect(b,timeout=1)
        self.addCleanup(self.db.close)
        self.db.execute('create table notes(id text primary key,data text not null)')
        self.t=dict(id='old',head=self.head,event_id=1,thread='one',directory=str(self.peer),
                    state='done',paths=['src/file'],scope=['src'],delivery='claimed',goal='frame rendering')
        with sqlite3.connect(self.ledger) as db:
            db.executescript('create table events(id,data,at default current_timestamp); create table coordinator(id,data);')
            db.execute('insert into coordinator values(1,?)',(json.dumps(dict(current='boss',retired=[],pending=None)),))
            db.execute('insert into events(id,data) values(?,?)',('old',json.dumps(self.t)))
        self.assertEqual(self.run_go('build'),'verified 0')
        self.add=dict(kind='lesson',topic='肩部',text='转动 "a,b: c" <&>',why='核对',task='old',scope='src')

    def run_go(self,op,*args,payload=None,who='one',cwd=None,fail=False,req=''):
        result=subprocess.run([board_index.binary(),op,self.common,'agent',*args],
            cwd=cwd or self.root,env=dict(os.environ,PATH=str(self.path),CODEX_THREAD_ID=who,BOARD_REQUEST_ID=req),
            input=json.dumps(payload,ensure_ascii=False),text=True,capture_output=True,timeout=10)
        self.assertEqual(result.returncode!=0,fail,result.stderr)
        return result.stdout.strip()

    def test_writes(self):
        def insert(i):
            return self.run_go('add',payload=self.add,cwd=self.peer if i%2 else self.root,req='same-123')
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            keys=list(pool.map(insert,range(8)))
        key=keys[0]
        self.assertEqual(set(keys),{key})
        self.assertEqual(self.run_go('receipt',req='same-123'),key)
        self.run_go('add',payload=dict(self.add,text='changed'),req='same-123',fail=True)
        for changes in [dict(text='secret=x'),dict(scope='outside'),dict(kind='intent'),dict(kind='decision')]:
            self.run_go('add',payload=dict(self.add,**changes),fail=True)
        self.run_go('add',payload=self.add,who='other',fail=True)
        self.assertIn(key,self.run_go('find','肩部'))
        self.assertIn('肩部',self.run_go('show',key))
        self.run_go('feedback','verify',key,req='verified1')
        self.run_go('feedback','verify',key,req='verified1')
        self.assertEqual(self.db.execute('select count from kb_feedback').fetchone()[0],1)
        self.assertEqual(self.run_go('check'),'verified 1')
        self.run_go('delivery',payload=dict(task='old'))
        with self.db:
            self.assertIn(board.delivery(self.db,self.t),board.notes(self.db))
        self.assertEqual(board_index.verify(self.db),2)
        self.assertEqual(self.run_go("engine","indexed"),"indexed")
        self.assertEqual(self.run_go("engine","go"),"go")
        decision=dict(kind='decision',topic='主题',scope='*',text='蓝色',why='规范')
        old=self.run_go('add',payload=decision,who='boss')
        self.run_go('add',payload=dict(decision,replaces=old,text='绿色'),who='boss')
        self.assertNotIn('蓝色',self.run_go('summary','主题'))
        for k,n in board.notes(self.db).items():
            self.assertEqual(k,board.identity(n))
        self.flag.write_text('')
        self.run_go('add',payload=self.add,fail=True)

    def test_tasks(self):
        import fcntl
        run=self.run_go
        self.assertIn('未读完成',run('brief'))
        self.assertEqual(json.loads(run('task-status','old')),self.t)
        self.assertEqual(json.loads(run('tasks')),[self.t])
        self.assertEqual(json.loads(run('candidates','frame','src/file'))[0]['id'],'old')
        self.assertEqual(run('route',payload=dict(count=None,status='idle')),'人工核对')
        self.assertEqual(run('route',payload=dict(count=2,status='busy')),'换班新建')
        run('ack','1',fail=True)
        run('ack','1',who='boss')
        run('ack','1',who='boss')
        self.assertEqual(run('unread'),'')
        live=dict(self.t,id='work',state='review',checkpoint=dict(verified='fixture'),
                  review_revision=42,turn_id='prior',dispatch_id='keep',values=[2**60+1])
        del live['event_id']
        with sqlite3.connect(self.ledger) as db:
            self.assertEqual(db.execute('select count(*) from events').fetchone()[0],2)
            db.execute('insert into events(id,data) values(?,?)',('work',json.dumps(live)))
        run('blocked','work',who='other',payload='reason',fail=True)
        run('blocked','work',cwd=self.peer,payload='reason',fail=True)
        with (self.common/'agent-delivery.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            run('blocked','work',payload='reason',fail=True)
        run('blocked','work',payload='blocked')
        run('blocked','work',payload='again',fail=True)
        resumed=json.loads(run('resume','work',payload='resume'))
        self.assertEqual(resumed['values'],live['values'])
        self.assertEqual(resumed['dispatch_id'],'keep')
        self.assertEqual(resumed['turn_id'],'prior')
        self.assertEqual(resumed['state'],'running')
        self.assertNotIn('head',resumed)
        self.assertNotIn('checkpoint',resumed)
        run('resume','work',payload='again',fail=True)
        self.assertEqual(json.loads(run('task-status','work')),resumed)

    def test_inspection_parity(self):
        import sys
        tool = str(SCRIPT)
        env = dict(os.environ, CODEX_THREAD_ID="one")
        def call(*args, native=False):
            cmd = [board_index.binary(), "core"] if native else [sys.executable, "-B", tool]
            return json.loads(subprocess.check_output([*cmd, *args], cwd=self.root, text=True,
                              env=dict(env, SUPER_CODEX_CORE="python" if not native else "go")))
        with sqlite3.connect(self.ledger) as db:
            for i,reason in enumerate(["仍要求旧标签","补丁冲突","剩余仅验收","等待公钥","无证据",None]):
                item = dict(id="t"+str(i),scope=[],thread="one",state="blocked" if reason else "running",
                            blocked=reason or "",accept="验收 UI 三端 设备")
                db.execute("insert into events(id,data) values(?,?)",(item["id"],json.dumps(item)))
        call("blocked","t5","reason","--kind","code_blocked",native=True)
        for cursor in ("0","7","8","999"):
            args=("inspection","--all","--since",cursor)
            py,go=call(*args),call(*args,native=True)
            for field in ("cursor","cursor_invalid","state_counts","lifecycle_counts","issue_counts",
                          "change_counts","action_required_count"):
                self.assertEqual(py[field],go[field],field)
            self.assertEqual(go["cursor"],8)
            self.assertEqual(set(go["issue_counts"].values()),{1})
        self.assertEqual(call("inspection","--since","7",native=True)["change_counts"]["new"],1)
        self.assertEqual(call("inspection","--since","8",native=True)["change_counts"]["known"],7)

    def test_core_parity(self):
        import sys
        legacy=[sys.executable,'-B',str(SCRIPT)]
        native=[str(board_index.binary()),'core']
        for action,who,success in [('blocked','other',False),('blocked','one',True),('resume','one',True)]:
            results=[]
            for key,cmd in [('left',legacy),('right',native)]:
                if action=='blocked' and who=='other':
                    task=dict(self.t,id=key,state='running',marker=2**60+1)
                    del task['event_id']
                    with sqlite3.connect(self.ledger) as db:
                        db.execute('insert into events(id,data) values(?,?)',(key,json.dumps(task)))
                env=dict(os.environ,CODEX_THREAD_ID=who,SUPER_CODEX_CORE='python')
                if cmd==native: env['PATH']=str(self.path)
                proc=subprocess.run([*cmd,action,key,'evidence'],cwd=self.root,env=env,
                                    capture_output=True,text=True,timeout=10)
                self.assertEqual(proc.returncode==0,success,proc.stderr)
                with sqlite3.connect(self.ledger) as db:
                    events=[json.loads(row[0]) for row in db.execute('select data from events where id=? order by rowid',(key,))]
                for item in events: item.pop('id')
                results.append((proc.returncode,events))
            self.assertEqual(*results)

    def test_lost_reply(self):
        # Commit once, then simulate loss of stdout. Recovery must be read-only.
        from unittest.mock import patch
        invoke=subprocess.run
        calls=[]
        def lose(argv,**kw):
            calls.append(argv[1])
            result=invoke(argv,**kw)
            if argv[1]=='add':
                self.assertEqual(result.returncode,0,result.stderr)
                raise subprocess.TimeoutExpired(argv,kw['timeout'])
            return result
        previous=Path.cwd()
        try:
            os.chdir(self.root)
            with patch.dict(os.environ,CODEX_THREAD_ID='one'), patch.object(subprocess,'run',side_effect=lose):
                key=board.write_once(self.common,'agent','add',json.dumps(self.add).encode())
        finally:
            os.chdir(previous)
        self.assertEqual(calls,['add','receipt'])
        self.assertEqual(list(board.notes(self.db)),[key])

    def test_compatibility(self):
        script=SCRIPT
        def cli(*args):
            return subprocess.check_output([shutil.which('python3'),'-B',script,'board',*args],
                cwd=self.root,text=True,env=dict(os.environ,CODEX_THREAD_ID='one')).strip()
        args=['add','lesson','--task','old','--scope','src','--topic','肩部','--text','转动','--why','核对']
        key=cli(*args)
        self.assertEqual(self.db.execute('select result from kb_receipt').fetchone()[0],key)
        self.assertEqual(cli('index','check'),'verified 1')
        from unittest.mock import patch
        previous=Path.cwd()
        try:
            os.chdir(self.root)
            with patch.dict(os.environ,CODEX_THREAD_ID='one'):
                self.assertIn('历史',board.automatic(self.common,'agent',self.t,done=True))
        finally:
            os.chdir(previous)
        self.assertEqual(self.db.execute('select count(*) from kb_receipt').fetchone()[0],2)
        cli('engine','indexed')
        self.assertEqual(cli(*args),key)
        self.assertEqual(board_index.verify(self.db),2)
        self.assertEqual(cli('engine','go'),'go')

    def test_import_repair(self):
        rows=[dict(topic='约定',file='CLAUDE.md',clause='Use small steps'),
              dict(topic='实现',file='src/file',task='old')]
        self.run_go('import',payload=rows,fail=True)
        self.run_go('import',payload=rows+[dict(rows[0],clause='no')],who='boss',fail=True)
        self.assertFalse(board.notes(self.db))
        keys=json.loads(self.run_go('import',payload=rows,who='boss'))
        with self.db:
            self.assertEqual(keys,board.seed(self.db,self.root,{'old':self.t},rows))
            self.db.execute('delete from kb_term')
        self.run_go('check',fail=True)
        self.assertEqual(self.run_go('rebuild'),'verified 2')
        with self.db:
            self.db.execute('update notes set data=data')
        self.run_go('check',fail=True)
        self.run_go('refresh')
        self.assertEqual(board_index.verify(self.db),2)
        self.assertEqual(self.run_go("engine","indexed"),"indexed")
        self.assertEqual(self.run_go("engine","go"),"go")
        (self.root/'src/file').write_text('drift')
        self.run_go('import',payload=rows,who='boss',fail=True)
        self.assertIn('漂移',self.run_go('show',keys[1]))

if __name__=='__main__':
    unittest.main()
