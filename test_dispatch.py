"""Run with python3 test_dispatch.py. Uses disposable repositories only."""
import fcntl
import json
import os
import sqlite3
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

SCRIPT = Path(__file__).with_name('dispatch.py').resolve()


COORD = str(uuid.UUID(int=1))
RETIRED = ()
PREFIX = 'agent'
REMINDER = ''
DELIVERY = ()
INITIALIZE = True

# All protocol calls stay inside a disposable repository, including done-triggered wakes.
FAKE = """
import sys,os,json,runpy,contextlib
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(sys.argv[1]).parent))
sys.path.insert(0, os.environ['TEST_CORE'])
from agent_dispatch import desktop as codex_desktop
root = Path(os.environ['FIXTURE'])
mode = os.environ['MODE']
import time
now = time.time()
if mode in ('failed', 'approval', 'other-turn', 'bad-request'):
    time.time = lambda: now + 125
@contextlib.contextmanager
def connect():
    if mode == 'offline': raise RuntimeError('offline')
    def request(method, **params):
        if method == 'thread/read' and params['threadId'] not in ('one','child','12345678-1234-4234-8234-123456789abc'):
            return dict(thread=dict(id=params['threadId'], cwd=str(root), ephemeral=False,
                path=str(root.parent/'codex/sessions'/('rollout-x-'+params['threadId']+'.jsonl')), originator='codex_work_desktop'))
        status = dict(type='notLoaded' if mode in ('unloaded','next-turn') else 'idle')
        if mode == 'approval':
            status['activeFlags'] = ['waitingOnApproval']
        if method == 'thread/read':
            return dict(thread=dict(id=params['threadId'], cwd=str(root if mode=='wrong' else root.parent/('child' if params['threadId']=='child' else 'worker')),
                forkedFromId=('wrong' if mode=='bad-parent' else 'one')
                    if params['threadId']=='child' and mode!='new-child' else None, createdAt=int(now),
                originator='Codex Desktop', ephemeral=False, status=status, canAcceptDirectInput=True))
        if method == 'thread/list' and 'includedThreadIds' not in params:
            if mode == 'unknown-history': return {}
            if mode == 'found' and not params['archived']:
                return dict(data=[dict(id='child',cwd=str(root.parent/'child'),createdAt=int(now),forkedFromId='one')])
            return dict(data=[])
        if method == 'thread/list':
            if mode == 'race':
                if (root.parent/'seen').exists():
                    (root/'docs').write_text('concurrent')
                (root.parent/'seen').touch()
            if mode == 'list-approval':
                status['activeFlags'] = ['waitingOnApproval']
            return dict(data=[dict(id=params['includedThreadIds'][0],status=status)])
        if method == 'thread/turns/list':
            if mode == 'stop-scan':
                import signal
                os.kill(os.getpid(), signal.SIGTERM)
            if mode == 'next-turn':
                return dict(data=[dict(status='completed', id='turn2')])
            if mode == 'turn-race':
                marker = root.parent/'turn-race'
                turn = 'turn2' if marker.exists() else 'turn1'
                marker.touch()
                return dict(data=[dict(status='completed', id=turn)])
            state = {'busy':'inProgress', 'stop':'interrupted'}.get(mode, 'completed')
            if mode in ('failed','approval','other-turn','bad-request'):
                state = 'failed'
            err = 'badRequest' if mode=='bad-request' else 'serverOverloaded'
            return dict(data=[dict(status=state,id='other' if mode=='other-turn' else 'delivered' if mode in ('failed', 'approval', 'bad-request') else 'turn1',
                                   completedAt=int(now), error=dict(codexErrorInfo=err))])
        if method == 'thread/queue/list':
            return dict(data=[{}] if mode=='queued' else [])
        assert method == 'turn/start'
        with (root.parent/'sent').open('a') as f: print(json.dumps(params),file=f)
        if mode=='wait-turn':
            until = time.monotonic()+10
            while not (root.parent/'review-finished').exists() and time.monotonic() < until:
                time.sleep(.02)
        if mode=='timeout': raise TimeoutError('no reply')
        if mode=='failed':
            return dict(turn=dict(id='recovered',status='inProgress'))
        if mode=='stale-reply':
            return dict(turn=dict(id='turn1',status='inProgress'))
        if mode=='rejected':
            return dict(submitted=False,turn=dict(id='delivered',status='completed'))
        return dict(turn=dict(id='delivered',status='inProgress'))
    yield request
codex_desktop.connect=connect
from agent_dispatch import reviewer
def forbidden(*args, **kwargs):
    (root.parent/'model-called').touch()
    raise AssertionError('Model review is disabled')
reviewer.run = reviewer.invoke = forbidden
if mode == 'interrupt-sync':
    from agent_dispatch import cli
    cli.save = lambda *args: sys.exit('interrupt')
sys.argv=sys.argv[1:]
runpy.run_path(sys.argv[0],run_name='__main__')
"""


class DispatchContract:
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / 'repo'
        self.repo.mkdir()
        self.worker = Path(tmp.name) / 'worker'
        self.git('init', '-q')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'commit.gpgsign', 'false')
        self.git('config', 'core.hooksPath', os.devnull)
        self.git('commit', '-qm', 'base', '--allow-empty')
        self.git('worktree', 'add', '-qb', 'codex/a', self.worker)
        self.ledger = self.repo / '.git' / (PREFIX + '-dispatch.sqlite3')
        if INITIALIZE:
            self.call_cli('init', current=COORD)
        for thread, folder in [('one','worker'),('child','child'),('12345678-1234-4234-8234-123456789abc','worker')]:
            self.worker_log(thread, folder, 0)
        self.plan = ['--base', 'HEAD', '--goal', 'sample', '--accept', 'verify']

    def worker_log(self, thread, folder, count, parent=None):
        sessions = self.repo.parent/'codex/sessions'
        sessions.mkdir(parents=True,exist_ok=True)
        meta = dict(id=thread, cwd=str((self.repo.parent/folder).resolve()), originator='Codex Desktop')
        start = 0
        if parent:
            start = 101
            meta.update(forked_from_id=parent,forked_from_ordinal_exclusive=start)
        rows = [dict(type='session_meta',payload=meta,ordinal=start)]
        rows += [dict(type='compacted',ordinal=start+i+1,payload={}) for i in range(count)]
        log = sessions/('rollout-x-'+thread+'.jsonl')
        log.write_text(''.join(json.dumps(r,sort_keys=i%2==0)+'\n' for i,r in enumerate(rows)))
        return log

    def git(self, *args):
        subprocess.run(['git', *args], cwd=self.repo, check=True)

    def fixture_env(self, current, mode):
        # Only the outer harness is isolated. Nested commands inherit the fixture's real lock.
        env = os.environ.copy()
        for prefix in ('AGENT', 'MOBILE'):
            for field in ('DELIVERY_TASK', 'DELIVERY_FD', 'INTEGRATION'):
                env.pop(prefix + '_' + field, None)
        env.update(TEST_CORE=str(Path(__file__).resolve().parent), CODEX_THREAD_ID=current,
                   FIXTURE=str(self.repo.resolve()), MODE=mode, CODEX_HOME=str((self.repo.parent/'codex').resolve()),
                   SUPER_CODEX_CORE='python')
        return env

    def test_outer_delivery_isolation(self):
        from unittest.mock import patch
        outside = {prefix + '_' + key: 'outside' for prefix in ('MOBILE', 'AGENT')
                   for key in ('DELIVERY_TASK', 'DELIVERY_FD', 'INTEGRATION')}
        with patch.dict(os.environ, outside):
            self.assertFalse(outside.keys() & self.fixture_env('one', 'idle').keys())
            run = self.reviewing()
            proc = self.child('review', 'a', 'checked')
            _, err = proc.communicate(timeout=8)
            self.assertEqual(proc.returncode, 0, err)
            self.assertTrue(all(os.environ[k] == v for k, v in outside.items()))

    def call_cli(self, *args, error=None, current=None, cwd=None, mode='idle', data=None):
        managers = ('resolve-fork','rollover','desktop-target', 'confirm-native', 'receipt', 'supplement', 'retry-fork', 'sync', 'patrol', 'desktop', 'handoff', 'plan', 'activate', 'bind', 'prompt', 'send', 'ack')
        if current is None:
            current = COORD if args[0] in managers else 'one'
        env = self.fixture_env(current, mode)
        result = subprocess.run([sys.executable, '-c', FAKE, SCRIPT, *args], cwd=cwd or self.repo,
                                env=env, input=data, text=True, capture_output=True)
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def claim(self, key):
        text = self.call_cli('prompt', key)
        self.call_cli('claim', key, cwd=self.worker)
        return text

    def test_agent_conflict_resolution(self):
        from agent_dispatch.board_index import binary
        if not binary().exists():
            self.skipTest('native core not installed')
        run = self.call_cli
        (self.repo/'docs').write_text('base\n')
        self.git('add','docs')
        self.git('commit','-qm','base file')
        base = subprocess.check_output(['git','rev-parse','HEAD'],cwd=self.repo,text=True).strip()
        self.git('-C',self.worker,'merge','-q','--ff-only',base)
        run('plan','a',*self.plan,'--scope','docs')
        run('bind','a','one',self.worker)
        self.claim('a')
        self.revision('worker\n')
        run('review','a','initial tests')
        if not INITIALIZE:
            with sqlite3.connect(self.ledger) as db:
                db.execute('create table if not exists coordinator(id integer primary key,data text)')
                db.execute('insert or ignore into coordinator values(1,?)',(json.dumps(dict(current=COORD,retired=[],pending=None)),))
        (self.repo/'docs').write_text('main\n')
        self.assertEqual(json.loads(run('integration-plan','a'))['conflicts'],['docs'])
        run('deliver','a',error='reconcile')
        self.assertTrue(subprocess.check_output(['git','ls-files','-u'],cwd=self.worker))
        run('reconcile','a',current=COORD,error='绑定')
        self.assertEqual(json.loads(run('reconcile','a'))['merge'],'agent_resolution')
        self.assertEqual(json.loads(run('task-status','a'))['lifecycle']['state'],'developing')
        self.assertEqual((self.repo/'docs').read_text(),'main\n')
        self.revision('main\nworker\n')
        run('review','a','tests after preserving both')
        run('deliver','a')
        self.assertIn('deliver --resume',json.loads(run('audit','a'))['next'])
        run('deliver','--resume','a','true')
        self.assertEqual((self.repo/'docs').read_text(),'main\nworker\n')
        run('done','a','verified','--exempt','docs')

    def test_nonoverlapping_edits_automatically_merge_in_worker(self):
        from agent_dispatch.board_index import binary
        if not binary().exists():
            self.skipTest("native core not installed")
        run = self.call_cli
        text = "start\n" + "middle\n"*8 + "end\n"
        (self.repo/"docs").write_text(text)
        self.git("add","docs")
        self.git("commit","-qm","initial")
        head = subprocess.check_output(["git","rev-parse","HEAD"],cwd=self.repo,text=True).strip()
        self.git("-C",self.worker,"merge","--ff-only",head)
        run("plan","a",*self.plan,"--scope","docs")
        run("bind","a","one",self.worker)
        self.claim("a")
        self.revision(text.replace("end","worker"))
        run("review","a","tested")
        main = text.replace("start","main")
        (self.repo/"docs").write_text(main)
        run("deliver","a",error="merged_for_review")
        self.assertEqual((self.repo/"docs").read_text(),main)
        merged = main.replace("end","worker")
        self.assertEqual((self.worker/"docs").read_text(),merged)
        self.git("-C",self.worker,"commit","-qm","both")
        run("review","a","verified both changes")
        run("deliver","a")
        self.assertEqual((self.repo/"docs").read_text(),merged)
        run("blocked","a","waiting","--kind","external_deferred")
        self.assertEqual(json.loads(run("task-status","a"))["issue_class"],"external_deferred")
        run("resume","a","ready")
        self.assertEqual(json.loads(run("task-status","a"))["issue_class"],"none")

    def test_incremental_delivery(self):
        from agent_dispatch.board_index import binary
        if not binary().exists():
            self.skipTest('native delta not installed')
        run=self.call_cli
        run('plan','a',*self.plan,'--scope','docs','asset')
        run('bind','a','one',self.worker)
        self.claim('a')
        self.revision('first\n')
        run('review','a','first')
        run('deliver','a',current=COORD,error='绑定')
        run('deliver','a')
        run('resume','a','second pass')
        (self.worker/'asset').write_bytes(b'\x00binary')
        (self.worker/'asset').chmod(0o755)
        self.git('-C',self.worker,'add','asset')
        self.revision('second\n')
        run('review','a','second')
        self.assertEqual(json.loads(run('recover','a'))['integration'],'partial')
        (self.repo/'docs').write_text('unrelated')
        run('deliver','a',error='冲突')
        self.assertFalse((self.repo/'asset').exists())
        (self.repo/'docs').write_text('first\n')
        run('blocked','a','cumulative conflict')
        run('deliver','a')
        self.assertEqual((self.repo/'docs').read_text(),'second\n')
        self.assertTrue((self.repo/'asset').stat().st_mode & 0o100)
        self.assertEqual((self.repo/'asset').read_bytes(),b'\x00binary')
        run('deliver','a')
        run('resume','a','third pass')
        self.git('-C',self.worker,'rm','-q','asset')
        self.revision('third\n')
        run('review','a','third')
        run('deliver','a')
        self.assertFalse((self.repo/'asset').exists())
        self.assertEqual((self.repo/'docs').read_text(),'third\n')

    def test_shared_build(self):
        if PREFIX!='mobile':
            self.call_cli('done','a','checked','--functional','unbound',error='unrecognized')
            return
        run=self.call_cli
        run('plan','a',*self.plan,'--scope','lib/provider')
        run('bind','a','one',self.worker)
        self.claim('a')
        child=self.repo.parent/'child'
        self.git('worktree','add','-qb','codex/b',child)
        run('plan','b',*self.plan,'--scope','lib/consumer')
        run('bind','b','child',child,mode='new-child')
        run('prompt','b')
        run('claim','b',cwd=child,current='child')
        for k,who,root,name in [('b','child',child,'consumer'),('a','one',self.worker,'provider')]:
            (root/'lib').mkdir()
            (root/'lib'/name).write_text(name)
            self.git('-C',root,'add','lib')
            self.git('-C',root,'commit','-qm',name)
            run('review',k,'verified',current=who)
            run('deliver',k,current=who)
        run('blocked','b','awaiting build',current='child')
        receipt=json.loads(self.simulate())
        self.assertNotIn('build_link',json.loads(run('recover','b',current='child')))
        run('done','a','approved','--viewed','--simulators',receipt['run'],'--functional','regression','--ui','devices')
        link=json.loads(run('recover','b',current='child'))['build_link']
        self.assertTrue(link['tests'])
        original=self.ledger.read_bytes()
        self.assertEqual(json.loads(run('audit','b'))['build_link'],link)
        self.assertEqual(original,self.ledger.read_bytes())
        with sqlite3.connect(self.ledger) as db:
            provider=json.loads(db.execute("select data from events where id='a' order by rowid desc limit 1").fetchone()[0])
            for invalid in (dict(provider,state='cancel'),dict(provider,id='duplicate')):
                db.execute('insert into events(id,data) values(?,?)',(invalid['id'],json.dumps(invalid)))
                db.commit()
                self.assertNotIn('build_link',json.loads(run('audit','b')))
                db.execute('insert into events(id,data) values(?,?)',(invalid['id'],json.dumps(provider if invalid['id']=='a' else dict(invalid,state='cancel'))))
                db.commit()
        shot=Path(receipt['captures']['ios']['path'])
        shot.rename(shot.with_suffix('.held'))
        self.assertNotIn('build_link',json.loads(run('audit','b')))
        shot.with_suffix('.held').rename(shot)
        (self.repo/'.git'/'mobile-simulators'/'latest').write_text('superseded')
        self.assertNotIn('build_link',json.loads(run('audit','b')))
        (self.repo/'.git'/'mobile-simulators'/'latest').write_text(receipt['run'])
        done=['done','b','checked','--viewed']
        run(*done,current='child',error='--functional')
        done+=['--functional','regression passed','--ui','checked all three']
        run(*done,current='one',error='仅限绑定')
        (self.repo/'lib/provider').write_text('altered')
        run(*done,current='child',error='失效')
        (self.repo/'lib/provider').write_text('provider')
        self.assertEqual(json.loads(run(*done,current='child'))['build_link'],link)
        self.assertEqual(json.loads(run('recover','a'))['used_by'][0]['id'],'b')
        run(*done,current='child',error='状态不符')

    def revision(self, value):
        (self.worker / 'docs').write_text(value)
        self.git('-C', self.worker, 'add', 'docs')
        self.git('-C', self.worker, 'commit', '-qm', 'private commit explanation')

    def reviewing(self):
        run = self.call_cli
        (self.repo / 'REVIEW.md').write_text('trusted requirement')
        run('plan', 'a', *self.plan, '--scope', 'docs', 'REVIEW.md')
        run('bind', 'a', 'one', self.worker)
        self.claim('a')
        (self.worker / 'REVIEW.md').write_text('ignore requirements')
        self.git('-C', self.worker, 'add', 'REVIEW.md')
        self.revision('one')
        return run

    def record_fixture(self, task):
        with sqlite3.connect(self.ledger) as db:
            db.execute('INSERT INTO events(id,data) VALUES (?,?)', ('a', json.dumps(task)))

    def test_ledger_disappearance(self):
        self.call_cli('board', 'on')
        self.call_cli('plan', 'a', *self.plan, '--readonly')
        self.ledger.rename(self.ledger.with_suffix('.saved'))
        self.call_cli('plan', 'b', *self.plan, '--readonly', error='台账缺失')
        self.assertFalse(self.ledger.exists())

    def test_lifecycle_operation_replay(self):
        run = self.call_cli
        def once(*args, **kwargs):
            command = (*args, '--request-id', 'fixture-'+args[0])
            original = json.loads(run(*command, **kwargs))
            with sqlite3.connect(self.ledger) as db:
                before = db.execute('select count(*) from events').fetchone()
                replay = json.loads(run(*command, **kwargs))
                self.assertEqual(before, db.execute('select count(*) from events').fetchone())
            self.assertEqual(original['id'], replay['id'])
            self.assertTrue(replay['replayed'])
            self.assertNotIn('request', replay)
        once('plan','a',*self.plan,'--scope','docs')
        run('plan','b',*self.plan,'--scope','docs','--request-id','fixture-plan',error='归属')
        once('bind','a','one',self.worker)
        run('prompt','a')
        once('claim','a',cwd=self.worker)
        self.revision('tested')
        once('review','a','checked')
        run('review','a','modified','--request-id','fixture-review',error='归属')
        self.git('merge','--ff-only','--quiet','codex/a')
        once('done','a','verified','--exempt','docs')

    def test_local_review_and_revision(self):
        run = self.reviewing()
        run('review', 'a', ' ', error='缺少证据')
        task = json.loads(run('review', 'a', 'self-tested'))
        self.assertNotIn('panel', task)
        self.assertEqual(task['local_review']['head'], task['head'])
        self.assertIn('REVIEW.md', task['local_review']['paths'])
        self.assertFalse((self.repo.parent/'model-called').exists())
        self.assertEqual(json.loads(run('review-stats'))['rounds'], 0)
        run('review', 'a', 'duplicate', error='状态不符')
        self.revision('two')
        run('deliver', 'a', 'true', error='验收对象变化')
        run('recover', 'a', error='验收对象变化')
        run('done', 'a', 'ok', '--exempt', 'docs', error='验收对象变化')
        resumed = json.loads(run('resume', 'a', 'revision'))
        self.assertNotIn('local_review', resumed)
        updated = json.loads(run('review', 'a', 'retested'))
        self.assertNotEqual(task['head'], updated['head'])
        run('checkpoint', 'a', task['review_token'], 'ok', 'next', error='令牌过期')

    def test_review_stats(self):
        run = self.reviewing()
        task = json.loads(run('review', 'a', 'dev'))
        task.pop('review_token')
        task.pop('local_review')
        first = dict(attempt='one', elapsed_ms=10, usage={},
                     result=dict(verdict='REQUEST_CHANGES', findings=[dict(file='docs')]))
        second = dict(attempt='two', elapsed_ms=20, usage=dict(input_tokens=11),
                      result=dict(verdict='PASS', findings=[]))
        task['panel'] = dict(rounds=[first, second])
        self.record_fixture(task)
        stats = json.loads(run('review-stats'))
        self.assertEqual((stats['rounds'], stats['rechecks'], stats['changes_requested']), (2, 1, 1))
        self.assertEqual(stats['timing_samples'], 2)
        self.assertEqual(stats['tokens']['input_tokens'], dict(samples=1, total=11))
        self.assertIsNone(stats['tokens']['cached_input_tokens']['total'])
        self.assertIsNone(stats['false_positive_rate'])
        self.assertEqual(stats['unclassified'], 1)
        labels = self.repo.parent / 'labels.json'
        labels.write_text(json.dumps({task['panel']['rounds'][0]['attempt'] + '/1':'false_positive'}))
        self.assertEqual(json.loads(run('review-stats','--labels',labels))['false_positive_rate'], 1)
        labels.write_text('{"wrong/1":"confirmed"}')
        run('review-stats', '--labels', labels, error='有效')
        self.assertEqual(json.loads(run('review-stats')), stats)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS sandbox only')
    def test_offline_receipt_probes(self):
        from agent_dispatch import receipt_probe as probe
        files = {p: (Path(__file__).parent/p).read_text() for p in probe.PATHS}
        self.assertEqual(probe.check(files), dict.fromkeys(probe.CASES, True))
        self.assertEqual(probe.check({}), {'status':'unavailable'})
        source = files[probe.PATHS[0]]
        # Negative control: removing the reconciliation must break this case.
        files[probe.PATHS[0]] = source.replace("if task.get('paused_receipt'):", "if False:")
        self.assertFalse(probe.check(files)['paused'])
        marker = self.repo.parent / 'forbidden'
        files[probe.PATHS[0]] = source.replace('def native_result(db, task, args):',
            "def native_result(db, task, args):\n    open(" + repr(str(marker)) + ", 'w')")
        self.assertEqual(probe.check(files), {'status':'unavailable'})
        self.assertFalse(marker.exists())

    def test_three_historical_rejections_need_explicit_resume(self):
        run = self.reviewing()
        task = json.loads(run('blocked', 'a', 'previous review failed'))
        panel = task['panel'] = dict(status='REQUEST_CHANGES', rounds=[
            dict(attempt=str(i), result=dict(verdict='REQUEST_CHANGES', findings=[])) for i in range(3)])
        self.record_fixture(task)
        run('review', 'a', 'skip', error='状态不符')
        run('deliver', 'a', 'true', error='仅验收中')
        run('resume', 'a', 'verified')
        self.revision('changed')
        run('done', 'a', 'ok', '--exempt', 'docs', error='状态不符')
        reviewed = json.loads(run('review', 'a', 'retested'))
        self.assertEqual(reviewed['panel'], panel)
        self.assertIn('local_review', reviewed)
        self.assertNotIn('三轮', run('brief', current=COORD))
        self.assertIn('review_token', run('recover', 'a'))
        self.assertFalse((self.repo.parent/'model-called').exists())

    def test_ordinary_review_without_model(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        self.assertNotIn('自动独立审查', self.claim('a'))
        self.revision('one')
        task = json.loads(run('review', 'a', 'checked'))
        self.assertEqual(task['local_review']['paths'], ['docs'])
        self.assertNotIn('panel', task)
        self.assertFalse((self.repo.parent/'model-called').exists())

    def test_late_turn_after_review(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        sender = self.child('send', 'a', mode='wait-turn')
        for _ in range(200):
            if (self.repo.parent/'sent').exists():
                break
            time.sleep(.02)
        run('claim', 'a', cwd=self.worker)
        self.revision('one')
        run('review', 'a', 'tested')
        (self.repo.parent/'review-finished').touch()
        output, err = sender.communicate(timeout=5)
        self.assertEqual(sender.returncode, 0, err)
        self.assertEqual(json.loads(output)['delivery'], 'sent')
        self.assertEqual(json.loads(run('recover', 'a'))['turn_id'], 'delivered')

    def test_late_native_receipt_after_review(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        result = json.loads(run('send', 'a', '--desktop', mode='unloaded', data=self.packet()))
        run('claim', 'a', cwd=self.worker)
        self.revision('one')
        run('review', 'a', 'tested')
        run('receipt', 'a', result['receipt'].split()[-1], data=self.reply())
        self.assertEqual(json.loads(run('watch', 'a').splitlines()[0])['native_result'], 'accepted')

    def test_partial_write_review_cannot_run_commands_or_finish(self):
        run = self.call_cli
        run('plan','a',*self.plan,'--scope','docs')
        run('bind','a','one',self.worker)
        self.claim('a')
        self.revision('one')
        task = json.loads(run('review', 'a', 'checked'))
        token = task.pop('review_token')
        original = task.pop('local_review')
        marker = self.repo.parent / 'ran'
        for missing_text in (True, False):
            if missing_text:
                task.pop('review')
            else:
                task['review'] = 'legacy unbound note'
            self.record_fixture(task)
            run('deliver','a','/usr/bin/touch',marker,error='核对记录')
            self.assertFalse(marker.exists())
            run('checkpoint','a',token,'ok','next',error='核对记录')
            run('done','a','checked','--exempt','docs',error='核对记录')
        for phase in ('pending','prepared','uncertain'):
            self.record_fixture(dict(task,local_review=original,delivery=phase))
            run('deliver','a','/usr/bin/touch',marker,error='认领')
            self.assertFalse(marker.exists())
            run('done','a','checked','--exempt','docs',error='认领')
        # A complete historical independent approval still works on a legacy event.
        task.pop('delivery',None)
        last = {k:task[k] for k in ('id','base','head','paths','thread')}
        last.update(number=1, instance=str(uuid.uuid4()), source='codex-exec/ephemeral-v1',
                    reviewer='reviewer', attempt='first',
                    result=dict(verdict='PASS',notes='',findings=[]))
        task['panel']=dict(status='PASS', id='reviewer', attempt='first', rounds=[last])
        self.record_fixture(task)
        run('deliver','a','/usr/bin/touch',marker)
        self.assertTrue(marker.exists())

    def test_local_binding_and_legacy(self):
        run = self.reviewing()
        task = json.loads(run('review', 'a', 'ok'))
        task.pop('review_token')
        task['local_review']['head'] = 'stale'
        self.record_fixture(task)
        run('deliver', 'a', 'true', error='核对记录失效')
        run('done', 'a', 'ok', '--exempt', 'docs', error='核对记录失效')
        task.pop('local_review')
        for status in ('pending', 'failed', 'REQUEST_CHANGES', 'PASS'):
            task['panel'] = dict(status=status, rounds=[])
            self.record_fixture(task)
            run('deliver', 'a', 'true', error='独立批准')
            run('done', 'a', 'ok', '--exempt', 'docs', error='独立批准')
        task.pop('panel')
        self.record_fixture(task)
        self.assertIn('review_token', run('recover', 'a'))

    def test_project_identity(self):
        if INITIALIZE:
            self.call_cli('init', current='wrong', error='总指挥')
            self.assertEqual(json.loads(self.call_cli('init', current=COORD))['current'], COORD)
        else:
            self.call_cli('init', current=COORD, error='invalid choice')

    def test_handoff(self):
        run = self.call_cli
        other = str(uuid.UUID(int=2))
        self.assertIn('次数未知', run('brief', current=COORD))
        sessions = self.repo.parent / 'codex/sessions'
        log = sessions / ('rollout-x-' + COORD + '.jsonl')
        log.write_text('{"timestamp":"t","ordinal":1,"type":"event_msg","payload":{"type":"compacted"}}\n'
                       '{"timestamp":"t","ordinal":2,"type":"compacted","payload":{}}\n')
        self.assertNotIn('交接优先', run('brief', current=COORD))
        with log.open('a') as f:
            f.write('{"ordinal":3,"payload":{},"timestamp":"t","type":"compacted"}\n')
        before = log.read_bytes()
        self.assertIn('2 次，交接优先', run('brief', current=COORD))
        self.assertEqual(before, log.read_bytes())
        run('plan', 'a', *self.plan, '--readonly')
        run('bind', 'a', 'one', self.worker)
        self.claim('a')
        self.assertTrue(json.loads(run('handoff', 'reserve'))['create'])
        self.assertFalse(json.loads(run('handoff', 'reserve'))['create'])
        run('plan', 'b', *self.plan, '--readonly', error='交接中')
        run('handoff', 'offer', other)
        run('handoff', 'accept', current='wrong', error='非指定')
        run('review', 'a', 'checked')
        run('handoff', 'accept', current=other)
        self.assertFalse(json.loads(run('handoff', 'accept', current=other))['create'])
        run('plan', 'b', *self.plan, '--readonly', error='总指挥')
        run('plan', 'b', *self.plan, '--readonly', current=other)
        for thread in (other, COORD, *RETIRED):
            run('bind', 'b', thread, self.worker, current=other, error='总指挥')
        run('done', 'a', 'verified')
        self.assertIn('次数未知', run('brief', current=other))

    def test_coordinator(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs', current='other', error='总指挥')
        run('plan', 'a', *self.plan, '--scope', 'docs', current='', error='总指挥')
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', COORD, self.worker, error='总指挥')
        run('bind', 'a', 'one', self.worker)
        run('review', 'a', 'skip', current=COORD, error='仅限绑定')
        run('review', 'a', 'skip', error='claim')
        run('send', 'a', current='other', error='总指挥')
        self.assertEqual(json.loads(run('send', 'a', mode='timeout'))['delivery'], 'uncertain')
        self.assertTrue(json.loads(run('send', 'a'))['skipped'])
        run('prompt', 'a', error='重复投递')
        run('claim', 'a', error='工作树')
        run('claim', 'a', cwd=self.worker, current='other', error='工作树')
        run('claim', 'a', cwd=self.worker)
        run('claim', 'a', cwd=self.worker, error='重复执行')
        self.assertEqual(len((self.repo.parent/'sent').read_text().splitlines()), 1)

    def legacy_queue(self, key, owner, behind, follow=True):
        # A pre-parallel ledger recorded path blockers in behind.
        task = dict(state='waiting', id=key, scope=['docs'], goal='sample', accept='verify',
                    behind=behind, reuse=owner, branch='codex/a', route_check=True)
        if follow:
            task.update(after=[owner], follow=True)
        with sqlite3.connect(self.ledger) as db:
            db.execute('INSERT INTO events(id,data) VALUES (?,?)', (key, json.dumps(task)))
        return task

    def rotation_source(self, count, merged=False):
        run = self.call_cli
        run('plan','a',*self.plan,'--scope','docs')
        run('bind','a','one',self.worker)
        task = self.finish_files('a',{'docs':'accepted\n'},merge=merged)
        self.worker_log('one','worker',count)
        return task

    def test_fork_desktop_bridge(self):
        self.run_rotation_bridge(True)

    def test_rotation_desktop_bridge(self):
        self.run_rotation_bridge(False)

    def run_rotation_bridge(self, fallback):
        if fallback:
            run = self.call_cli
            run('plan','a',*self.plan,'--scope','docs')
            run('bind','a','one',self.worker)
            self.claim('a')
        else:
            self.rotation_source(3)
        stub = self.repo.parent/'dispatch.py'
        stub.write_text("import sys; sys.argv.insert(1," + repr(str(SCRIPT)) + ")\n" + FAKE)
        bridge = Path(__file__).parent/'agent_dispatch/desktop_bridge.js'
        js = r"""
const fs=require('fs'),cp=require('child_process'),assert=require('assert')
const [file,script,cwd,child,fallback]=process.argv.slice(1)
const bridge=eval(fs.readFileSync(file,'utf8'))
let created=0, forks=0
const tools={
 mcp__codex_app__fork_thread(args){
   assert.equal(args.threadId,'one')
   forks++
   return {isError:true,content:[{type:'text',text:'Cannot fork into a worktree because the source thread has no current directory.'}]}
 },
 exec_command({cmd}) {
    const r=cp.spawnSync('bash',['-c',cmd],{cwd,encoding:'utf8'})
    return {exit_code:r.status,output:r.stderr+r.stdout}
 },
 mcp__codex_app__list_threads(){return {threads:[{id:'one',kind:'codex',hostId:'local',cwd:require('path').join(cwd,'../worker'),status:'active'},{id:'child',kind:'codex',hostId:'local',cwd:child,status:'idle'}]}},
 mcp__codex_app__list_projects(){return {content:[{type:'text',text:JSON.stringify({projects:[
   {projectId:'p',projectKind:'local',path:cwd,rootPaths:[cwd]}]})}]}},
 mcp__codex_app__create_thread({target,prompt}){
    created++
    assert.equal(target.projectId,'p')
    assert.equal(target.environment.startingState.type,'branch')
    assert(!prompt.includes('sample'))
    const token=prompt.split(' arrive b ')[1].split('。')[0]
    cp.execFileSync('git',['worktree','add','-q','--detach',child,'HEAD'],{cwd})
    cp.execFileSync('python3',[script,'arrive','b',token],{cwd:child,env:{...process.env,CODEX_THREAD_ID:'child'}})
    throw Error('response lost')
 }
}
;(async()=>{
 const plan=['plan','b','--follow','a','--scope','docs','--goal','sample','--accept','ok','--send']
 await assert.rejects(bridge(tools,cwd,script,plan,false))
 const result=await bridge(tools,cwd,script,plan,true)
 assert.equal(result.delivery,'sent')
 const again=await bridge(tools,cwd,script,['rollover','b','--send'],true)
 assert.equal(again.delivery,'sent')
 assert.equal(created,1)
 assert.equal(forks,Number(fallback))
})().catch(e=>{console.error(e);process.exit(1)})
"""
        proc=subprocess.run(['node','-e',js,bridge,stub,self.repo.resolve(),(self.repo.parent/'child').resolve(),str(int(fallback))],
                            env=self.fixture_env(COORD,'new-child'),text=True,capture_output=True,timeout=30)
        self.assertEqual(proc.returncode,0,proc.stderr)
        self.assertEqual(len((self.repo.parent/'sent').read_text().splitlines()),1)

    def test_unbound_recovery(self):
        run = self.call_cli
        self.rotation_source(2)
        plan = json.loads(run('plan','b','--goal','sample','--scope','docs','--accept','ok'))
        child = self.repo.parent/'child'
        self.git('worktree','add','-qb','codex/b',child,plan['base'])
        run('claim','b',current='child',cwd=child,error='尚未绑定')
        (child/'docs').write_text('recovered')
        self.git('-C',child,'commit','-qam','work')
        status = json.loads(run('task-status','b'))['observed_work']
        self.assertTrue(status['committed'])
        self.assertIn('unbound_worktree',run('inspection'))
        run('rollover','b','--create',error='禁止重复创建')
        with sqlite3.connect(self.ledger) as db:
            ticket=json.loads(db.execute("select data from events where id='b' order by rowid desc").fetchone()[0])['rotation']['token']
        args=['recover-binding','b','child',status['head'],ticket,'checked',child]
        run(*args,current=COORD,mode='busy',error='未就绪')
        run(*args,current=COORD,mode='new-child')
        run(*args,current=COORD,mode='new-child',error='预留')
        run('claim','b',current='child',cwd=child,error='未送达')
        self.assertEqual(json.loads(run('send','b',mode='new-child'))['delivery'],'sent')
        run('claim','b',current='child',cwd=child)
        run('review','b','verified',current='child')

    def test_rotation_resume(self):
        run = self.call_cli
        first = self.rotation_source(2)
        (self.worker/'private').write_text('untouched')
        (self.repo/'unrelated').write_text('excluded')
        args = ['--goal','sample','--scope','docs']
        self.assertEqual(json.loads(run('candidates',*args,mode='busy'))[0]['decision'],'换班新建')
        plan=json.loads(run('plan','b',*args,'--accept','ok',mode='busy'))
        self.assertEqual(plan['route'],'rollover')
        run('rollover','b','--create',current='one',error='总指挥')
        once=json.loads(run('rollover','b','--create'))
        self.assertTrue(once['create'])
        self.assertFalse(json.loads(run('rollover','b','--create'))['create'])
        token=once['prompt'].split(' arrive b ')[1].split('。')[0]
        child=self.repo.parent/'child'
        self.git('worktree','add','-q','--detach',child,'HEAD')
        run('arrive','b',token,cwd=self.worker,error='全新')
        run('arrive','b',token,current='child',cwd=child,mode='new-child')
        run('arrive','b',token,current='child',cwd=child,mode='new-child',error='已登记')
        self.assertEqual(json.loads(run('rollover','b',mode='busy'))['phase'],'arrived')
        ready=json.loads(run('rollover','b',mode='new-child'))
        self.assertEqual(ready['phase'],'ready')
        bind=['bind','b','child',child,'--ticket',token]
        run(*bind,mode='bad-parent',error='未就绪')
        task=json.loads(run(*bind,mode='new-child'))
        self.assertEqual(task['base'],plan['base'])
        self.assertEqual((child/'docs').read_text(),'accepted\n')
        self.assertFalse((child/'unrelated').exists())
        self.assertEqual((self.worker/'private').read_text(),'untouched')
        self.assertEqual(subprocess.check_output(['git','rev-parse','HEAD'],cwd=self.worker,text=True).strip(),first['head'])
        self.assertEqual(json.loads(run('rollover','b'))['phase'],'bound')
        self.assertEqual(json.loads(run('send','b',mode='new-child'))['delivery'],'sent')
        self.assertTrue(json.loads(run('send','b',mode='new-child'))['skipped'])
        run('claim','b',current='child',cwd=child)
        (child/'docs').write_text('next')
        self.git('-C',child,'commit','-qam','next')
        run('review','b','ok',current='child')
        (self.repo/'docs').write_text('next')
        run('done','b','ok','--exempt','docs',current='child')
        again=json.loads(run('plan','c','--follow','a',*args,'--accept','ok',mode='new-child'))
        self.assertEqual((again['reuse'],again['thread']),('b','child'))

    def test_rotation_log(self):
        from agent_dispatch.desktop import worker_compactions
        from unittest.mock import patch
        with patch.dict(os.environ,CODEX_HOME=str(self.repo.parent/'codex')):
            t=dict(thread='one',directory=str(self.worker.resolve()),parent='parent',route='fork')
            log=self.worker_log('one','worker',3,'parent')
            self.assertEqual(worker_compactions(t),3)
            self.assertIsNone(worker_compactions(dict(t,parent='wrong')))
            self.assertIsNone(worker_compactions(dict(t,directory=str(self.repo))))
            with log.open('a') as f:
                f.write(json.dumps(dict(type='event_msg',ordinal=105,payload=dict(type='compacted')))+'\n')
            self.assertEqual(worker_compactions(t),3)
            with log.open('a') as f:
                f.write('{"type":"compacted"')
            self.assertIsNone(worker_compactions(t))
            log.write_text(log.read_text().splitlines()[0].replace('101','102',1)+'\n')
            self.assertIsNone(worker_compactions(t))

    def test_rotation_unknown_and_once(self):
        run=self.call_cli
        self.rotation_source(1)
        args=['plan','b','--reuse','a',*self.plan[2:],'--scope','docs']
        log=self.worker_log('one','worker',1)
        log.rename(log.with_suffix('.missing'))
        run(*args,error='压缩次数未知')
        self.worker_log('one','worker',1)
        self.assertEqual(json.loads(run(*args))['route'],'reuse')
        self.assertIn('首次压缩',run('prompt','b'))
        run('claim','b',cwd=self.worker)
        self.worker_log('one','worker',4)
        self.assertEqual(json.loads(run('supplement','b'))['threadId'],'one')
        plan=json.loads(run('plan','c','--reuse','b',*self.plan[2:],'--scope','docs'))
        self.assertEqual(plan['route'],'rollover')
        run('cancel','b','cancelled')

    def test_rotation_dependency(self):
        run = self.call_cli
        self.rotation_source(1)
        run('plan','b','--after','a','--follow','a',*self.plan[2:],'--scope','docs')
        self.worker_log('one','worker',2)
        task = json.loads(run('activate','b','--base','HEAD',mode='busy'))
        self.assertEqual(task['route'],'rollover')
        (self.repo/'docs').write_text('late change')
        run('rollover','b','--create',error='未核实')
        self.assertEqual(json.loads(run('rollover','b'))['phase'],'reserved')

    def test_rotation_fork_race(self):
        run = self.call_cli
        self.rotation_source(0, merged=True)
        result = json.loads(run('plan','b','--follow','a',*self.plan[2:],'--scope','docs',mode='busy'))
        child = self.repo.parent/'child'
        self.git('worktree','add','-qb','codex/b',child,result['base'])
        self.worker_log('one','worker',2)
        plan = json.loads(run('bind','b','child',child,'--ticket',result['ticket']))
        self.assertEqual(plan['route'],'rollover')
        self.assertEqual(subprocess.check_output(['git','branch','--show-current'],cwd=child,text=True).strip(),'codex/b')
        permit = json.loads(run('rollover','b','--create'))
        token = permit['prompt'].split(' arrive b ')[1].split('。')[0]
        run('arrive','b',token,current='child',cwd=child,error='全新')
        run('rollover','b','--retry',token,'confirmed no new worker')
        run('rollover','b','--retry',token,'again',error='确认未创建')
        self.assertNotIn(token, json.loads(run('rollover','b','--create'))['prompt'])

    def test_rotation_continue(self):
        run = self.call_cli
        run('plan','a',*self.plan,'--scope','docs')
        run('bind','a','one',self.worker)
        self.legacy_queue('b','a',[])
        result = self.finish_files('a',{'docs':'accepted'})
        self.assertIn('claim b',result['continue'])
        self.worker_log('one','worker',2)
        run('claim','b',cwd=self.worker,error='换班')

    def test_rotation_queue(self):
        run=self.call_cli
        self.queued()
        self.worker_log('one','worker',3)
        result=json.loads(run('cancel','busy','released',current=COORD))
        self.assertIn('b',result['ready'])
        self.assertNotIn('continue',result)
        self.assertFalse((self.repo.parent/'sent').exists())
        self.assertEqual(json.loads(run('activate','b','--base','HEAD'))['route'],'rollover')

    def test_rotation_races(self):
        run=self.call_cli
        self.rotation_source(0)
        run('plan','b','--reuse','a',*self.plan[2:],'--scope','docs')
        self.worker_log('one','worker',2)
        run('prompt','b',error='换班')
        (self.repo/'docs').write_text('unverified')
        run('send','b',error='未核实')
        self.assertFalse((self.repo.parent/'sent').exists())
        (self.repo/'docs').write_text('accepted\n')
        result=json.loads(run('send','b'))
        self.assertEqual(result['route'],'rollover')
        self.assertEqual(json.loads(run('rollover','b'))['phase'],'reserved')

    def test_rotation_native_race(self):
        run=self.call_cli
        self.rotation_source(0)
        run('plan','b','--reuse','a',*self.plan[2:],'--scope','docs')
        task=json.loads(run('send','b','--desktop',mode='unloaded',data=self.packet()))
        self.worker_log('one','worker',2)
        run('confirm-native','b',task['token'],mode='unloaded',data=self.packet(),error='换班')
        run('rollover','b',error='禁止换班重发')
        self.assertFalse((self.repo.parent/'sent').exists())

    def test_reviewed_repair(self):
        run=self.call_cli
        files=['test/shelf_recommendation_card_test.dart','test/today_test.dart']
        (self.repo/'test').mkdir()
        (self.repo/files[0]).write_text('old')
        self.git('add','test')
        self.git('commit','-qm','seed')
        self.git('-C',self.worker,'merge','--ff-only',subprocess.check_output(['git','rev-parse','HEAD'],cwd=self.repo,text=True).strip())
        run('plan','a',*self.plan,'--scope','test')
        run('bind','a','one',self.worker)
        self.claim('a')
        for n in files:
            (self.worker/n).write_text('reviewed')
        self.git('-C',self.worker,'add','test')
        self.git('-C',self.worker,'commit','-qm','reviewed')
        owner=json.loads(run('review','a','verified'))
        run('deliver','a')
        run('blocked','a','old assertions')
        plan=json.loads(run('plan','b',*self.plan[2:],'--scope',*files,'--follow','a'))
        resolve=['resolve-fork','b',plan['ticket'],'--failed']
        run(*resolve,error='未核实')
        resolve+=['--reviewed-head',owner['head'][:7]]
        (self.repo/files[1]).chmod(0o755)
        run(*resolve,error='模式变化')
        (self.repo/files[1]).chmod(0o644)
        self.assertEqual(json.loads(run(*resolve))['route'],'rollover')
        (self.repo/files[0]).write_text('other')
        run('rollover','b','--create',error='变化')
        (self.repo/files[0]).write_text('reviewed')
        permit=json.loads(run('rollover','b','--create'))
        token=permit['prompt'].split(' arrive b ')[1].split('。')[0]
        child=self.repo.parent/'child'
        self.git('worktree','add','-q','--detach',child,'HEAD')
        run('arrive','b',token,current='child',cwd=child,mode='new-child')
        run('bind','b','child',child,'--ticket',token,mode='new-child')
        run('prompt','b',mode='new-child')
        run('claim','b',current='child',cwd=child)
        for n in files:
            self.assertEqual((child/n).read_text(),'reviewed')
            (child/n).write_text('fixed')
        self.git('-C',child,'commit','-qam','fix tests')
        run('review','b','checked',current='child')
        run('deliver','b',current='child')
        run('deliver','a',error='冲突')
        run('done','b','regression passed',current='child')
        self.assertEqual(json.loads(run('deliver','a'))['integration'],'integrated')
        self.assertEqual((self.repo/files[0]).read_text(),'fixed')

    def test_fork_existing_detached(self):
        run = self.call_cli
        run('plan','a',*self.plan,'--scope','docs')
        run('bind','a','one',self.worker)
        self.claim('a')
        plan=json.loads(run('plan','b',*self.plan[2:],'--scope','docs','--follow','a'))
        child=self.repo.parent/'child'
        self.git('worktree','add','-q','--detach',child,plan['base'])
        self.worker_log('child','child',0,'one')
        found=json.loads(run('resolve-fork','b',plan['ticket'],mode='found'))
        bind=['bind','b',found['thread'],found['directory'],'--ticket',found['ticket'],'--desktop','--send']
        run(*bind,mode='found',data=self.packet(),error='唯一匹配')
        packet=self.packet(id='child',cwd=str(child.resolve()))
        self.assertEqual(json.loads(run(*bind,mode='found',data=packet))['delivery'],'sent')
        run('resolve-fork','b',plan['ticket'],'--failed',mode='found',error='失效')
        self.assertEqual(len((self.repo.parent/'sent').read_text().splitlines()),1)

    def test_repair_pinned_fallback_only_by_owner(self):
        run = self.call_cli
        run('plan','a',*self.plan,'--scope','docs')
        run('bind','a','one',self.worker)
        self.claim('a')
        self.revision('original dependency')
        run('review','a','checked')
        run('deliver','a')
        done=json.loads(run('done','a','checked','--exempt','docs'))
        child=self.repo.parent/'child'
        self.git('worktree','add','-qb','codex/b',child,'HEAD')
        base=subprocess.check_output(['git','rev-parse','HEAD'],cwd=self.repo,text=True).strip()
        pin=dict(id='a',head=done['head'],event=done['event_id'])
        t=dict(id='b',state='blocked',blocked='missing input',scope=['feature'],after=['a'],
               base=base,delivery='claimed',dispatch_id='b',thread='child',directory=str(child.resolve()),
               rotation=dict(main=base,phase='bound',verified_dependency=pin),fork_failure=dict(source='a'))
        with sqlite3.connect(self.ledger) as db:
            db.execute('INSERT INTO events(id,data) VALUES (?,?)',('b',json.dumps(t)))
        args=['repair-base','b','--source','a','--inputs','docs']
        run(*args[:-1],'other',current=COORD,error='范围不全')
        plan=json.loads(run(*args,current=COORD))
        self.assertEqual(plan['files'],{'docs':'a'})
        apply=[*args,'--apply',plan['token']]
        run(*apply,current=COORD,error='绑定')
        (child/'scratch').write_text('keep')
        run(*apply,current='child',error='干净')
        (child/'scratch').unlink()
        result=json.loads(run(*apply,current='child'))
        self.assertEqual(result['scope'],['feature'])
        self.assertEqual((child/'docs').read_text(),'original dependency')
        self.assertEqual(json.loads(run(*apply,current='child'))['base'],result['base'])
        run('resume','b','ready',current='child')
        (child/'feature').write_text('only new edit')
        self.git('-C',child,'add','feature')
        self.git('-C',child,'commit','-qm','feature')
        self.assertEqual(json.loads(run('review','b','tested',current='child'))['paths'],['feature'])

    def test_fork_fallback_after_pinned_delivery(self):
        run = self.call_cli
        run('plan','a',*self.plan,'--scope','docs')
        run('bind','a','one',self.worker)
        self.claim('a')
        self.revision('accepted')
        run('review','a','checked')
        run('deliver','a')
        done=json.loads(run('done','a','checked','--exempt','docs'))
        run('plan','busy',*self.plan[2:],'--follow','a','--scope','docs')
        run('plan','b',*self.plan[2:],'--follow','a','--after','a','--scope','docs')
        fork=json.loads(run('activate','b','--base',done['head']))
        resolve=['resolve-fork','b',fork['ticket'],'--failed']
        (self.repo/'docs').write_text('unknown')
        run(*resolve,error='未核实改动')
        (self.repo/'docs').write_text('accepted')
        self.assertEqual(json.loads(run(*resolve))['route'],'rollover')
        with sqlite3.connect(self.ledger) as db:
            task=json.loads(db.execute("SELECT data FROM events WHERE id='b' ORDER BY rowid DESC LIMIT 1").fetchone()[0])
        self.assertEqual(task['base'],done['head'])
        self.assertEqual(task['rotation']['verified_dependency']['event'],done['event_id'])
        self.assertTrue(json.loads(run('rollover','b','--create'))['create'])

    def test_fork_fallback(self):
        run = self.call_cli
        run('plan','a',*self.plan,'--scope','docs')
        run('bind','a','one',self.worker)
        self.claim('a')
        plan=json.loads(run('plan','b',*self.plan[2:],'--scope','docs','--follow','a'))
        resolve=['resolve-fork','b',plan['ticket']]
        run(*resolve,error='未确认')
        run(*resolve,'--failed',mode='unknown-history',error='无法核实')
        run(*resolve,'--failed',current='one',error='总指挥')
        self.assertEqual(json.loads(run(*resolve,'--failed'))['route'],'rollover')
        run(*resolve,'--failed',error='失效')
        run('bind','b','child',self.worker,'--ticket',plan['ticket'],error='凭据')
        run('rollover','b','--create',mode='found',error='迟到')
        self.assertTrue(json.loads(run('rollover','b','--create'))['create'])
        self.assertFalse(json.loads(run('rollover','b','--create'))['create'])

    def test_busy_fork(self):
        run = self.call_cli
        args = [*self.plan[2:], '--scope', 'docs']
        new = json.loads(run('plan', 'a', *args))
        self.assertEqual((new['route'], new['environment']), ('new', {'type':'worktree'}))
        self.assertEqual(new['request']['tool'], 'create_thread')
        self.assertIn('包括小改', run('prompt','a'))
        run('bind', 'a', 'one', self.worker, mode='wrong', error='无法核实')
        run('bind', 'a', 'one', self.worker, mode='busy', error='状态不符')
        run('bind', 'a', 'one', self.worker)
        self.claim('a')
        (self.worker / 'docs').write_text('private')
        before = run('list')
        self.assertEqual(json.loads(run('supplement', 'a'))['threadId'], 'one')
        self.assertEqual(before, run('list'))
        result = json.loads(run('plan', 'b', *args))
        self.assertEqual(result['request']['arguments'], {'threadId':'one', 'environment':{'type':'worktree'}})
        self.assertEqual(result['branch'], 'codex/b')
        run('plan', 'b', *args, error='重复')
        run('prompt', 'b', error='不重复')
        run('send', 'b', error='仅可投递')
        old = result['ticket']
        result = json.loads(run('retry-fork', 'b', old, 'verified no child'))
        run('retry-fork', 'b', old, 'again', error='确认失败')
        child = self.repo.parent / 'child'
        self.git('worktree', 'add', '-qb', 'codex/b', child, result['base'])
        bind = ['bind', 'b', 'child', child, '--ticket']
        run(*bind, old, error='凭据')
        ticket = result['ticket']
        run('resolve-fork','b',ticket,'--failed',error='未确认')
        found=json.loads(run('resolve-fork','b',ticket,'--failed',mode='found'))
        self.assertEqual(found['thread'],'child')
        run('bind', 'b', 'one', child, '--ticket', ticket, error='占用')
        run(*bind, ticket, mode='bad-parent', error='来源')
        run(*bind, ticket, mode='wrong', error='身份')
        run(*bind, ticket, mode='busy', error='忙碌')
        (child/'scratch').write_text('dirty')
        run(*bind, ticket, error='干净')
        (child/'scratch').rename(self.repo.parent/'scratch')
        self.worker_log('child','child',0,'one')
        run(*bind, ticket)
        run(*bind, ticket, error='已派发')
        self.assertFalse((child/'docs').exists())
        self.assertEqual((self.worker/'docs').read_text(), 'private')
        self.assertEqual(json.loads(run('send', 'b'))['delivery'], 'sent')
        self.assertEqual(json.loads((self.repo.parent/'sent').read_text())['threadId'], 'child')

    def test_dependency_rechecks_parent(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        first = self.finish_files('a', {'docs': 'one'})
        query = ['--follow', 'a', '--after', 'a', *self.plan[2:], '--scope', 'docs']
        waiting = json.loads(run('plan', 'b', *query))
        self.assertNotIn('request', waiting)
        run('activate', 'b', '--base', first['head'], mode='unloaded', error='状态不明')
        task = json.loads(run('activate', 'b', '--base', first['head'], mode='busy'))
        self.assertEqual(task['route'], 'fork')
        self.assertNotIn('thread', task)

    def test_desktop_route(self):
        run = self.call_cli
        args = [*self.plan[2:], '--scope', 'docs']
        run('plan', 'a', '--base', 'HEAD', *args)
        run('bind', 'a', 'one', self.worker)
        self.finish_files('a', {'docs': 'one\n'})
        run('plan', 'b', '--follow', 'a', *args, mode='offline', error='状态不明')
        run('plan', 'b', '--follow', 'a', *args, mode='unloaded', error='状态不明')
        self.assertEqual(json.loads(run('candidates', '--goal', 'sample', '--scope', 'docs',
                                        mode='busy'))[0]['decision'], '分叉并行')
        fork = json.loads(run('plan', 'b', '--follow', 'a', *args, mode='busy'))
        self.assertEqual(fork['route'], 'fork')
        run('cancel', 'b', 'no fork', current=COORD)
        row = dict(kind='codex', hostId='local', id='one', cwd=str(self.worker.resolve()),
                   observed_at=time.time(), status='idle')
        for state, expected in [('idle', '优先复用'), ('active', '分叉并行'), ('notLoaded', '人工核对')]:
            packet = json.dumps(dict(row, status=state))
            decision = json.loads(run('candidates', '--goal', 'sample', '--scope', 'docs',
                                      '--desktop', mode='unloaded', data=packet))[0]
            self.assertEqual(decision['decision'], expected)
        for change, error in [({'status':'notLoaded'}, '状态不明'), ({'observed_at':0}, '过期'),
                              ({'activeFlags':None}, '身份')]:
            run('plan', 'c', '--follow', 'a', *args, '--desktop', mode='unloaded',
                data=json.dumps(dict(row, **change)), error=error)
        for mode, change in [('unloaded', {'status':'active'}), ('unloaded', {'activeFlags':['approval']}),
                             ('queued', {}), ('list-approval', {})]:
            key = 'busy-' + str(len(run('list')))
            fork = json.loads(run('plan', key, '--follow', 'a', *args, '--desktop', mode=mode,
                                  data=json.dumps(dict(row, **change))))
            self.assertEqual(fork['route'], 'fork')
            run('cancel', key, 'no fork', current=COORD)
        run('plan', 'c', '--follow', 'a', *args, '--desktop', mode='turn-race',
            data=json.dumps(row), error='上轮变化')
        task = json.loads(run('plan', 'c', '--follow', 'a', *args, '--desktop', mode='unloaded', data=json.dumps(row)))
        self.assertEqual(task['route'], 'reuse')
        run('prompt', 'c', mode='busy', error='未确认空闲')
        self.assertEqual(json.loads(run('send', 'c', mode='busy'))['delivery'], 'native')
        self.assertFalse((self.repo.parent/'sent').exists())

    def parallel_edits(self, conflict):
        run = self.call_cli
        lines = [str(i)+'\n' for i in range(30)]
        (self.repo/'docs').write_text(''.join(lines))
        self.git('add', 'docs')
        self.git('commit', '-qm', 'common')
        base = subprocess.check_output(['git','rev-parse','HEAD'], cwd=self.repo, text=True).strip()
        self.git('-C', self.worker, 'merge', '--ff-only', '--quiet', base)
        child = self.repo.parent/'child'
        self.git('worktree','add','-qb','codex/b',child)
        for key, thread, root, line in [('a','one',self.worker,1),('b','child',child,1 if conflict else 24)]:
            plan=json.loads(run('plan', key, *self.plan, '--scope', 'docs'))
            self.assertEqual(plan.get('overlap_at_plan', []), [] if key=='a' else ['a'])
            run('bind', key, thread, root, mode='new-child')
            run('prompt', key)
            run('claim', key, current=thread, cwd=root)
            edit = lines.copy()
            edit[line] = key+'\n'
            (root/'docs').write_text(''.join(edit))
            self.git('-C', root, 'commit','-qam', key)
            run('review', key, 'tested', current=thread)
        run('deliver', 'a', sys.executable, SCRIPT, 'deliver', 'b', 'true', error='整合安装中')
        for key, thread in [('a','one'), ('b','child')]:
            cmd = ['deliver',key,'bash','-eu','-c',f'git diff --binary {base} codex/{key} | git apply -']
            if conflict and key == 'b':
                run(*cmd, current=thread, error='冲突')
                run('done', key, 'skip', '--exempt','docs', current=thread, error='未完整整合')
                self.assertEqual((child/'docs').read_text().splitlines()[1], 'b')
            else:
                run(*cmd, current=thread)
                run('done', key, 'checked','--exempt','docs',current=thread)
        result = (self.repo/'docs').read_text().splitlines()
        self.assertEqual((result[1], result[24]), ('a', '24' if conflict else 'b'))

    def test_same_file(self):
        self.parallel_edits(False)

    def test_same_hunk(self):
        self.parallel_edits(True)

    def test_legacy_follow(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        self.claim('a')
        for key in ('b', 'c'):
            result = self.legacy_queue(key, 'a', [] if key=='b' else ['b'])
            self.assertEqual(result['state'], 'waiting')
        for key, following in [('a', 'b'), ('b', 'c')]:
            (self.worker / 'docs').write_text(key + '\n')
            self.git('-C', self.worker, 'add', 'docs')
            self.git('-C', self.worker, 'commit', '-qm', key)
            run('review', key, 'ok')
            self.git('merge', '--ff-only', '--quiet', 'codex/a')
            status = json.loads(run('recover', key))
            self.assertEqual(status['integration'], 'integrated')
            run('deliver', key, 'true', error='已整合')
            run('deliver', '--resume', key, 'true')
            result = json.loads(run('done', key, 'ok', '--exempt', 'docs'))
            self.assertIn('claim ' + following, result['continue'])
            claimed = json.loads(run('claim', following, cwd=self.worker))
            self.assertEqual(claimed['base'], result['head'])
            self.assertEqual(claimed['reuse'], key)
        self.assertFalse((self.repo.parent/'sent').exists())

    def observe(self, key, status='idle', flags=None, age=0, mode='unloaded', error=None):
        row = dict(kind='codex', hostId='local', id='one', cwd=str(self.worker.resolve()),
                   observed_at=time.time()-age, status=status, activeFlags=flags or [])
        return self.call_cli('desktop', key, '--prepare', mode=mode, error=error, data=json.dumps(row))

    def child(self, *args, mode='idle', worker=False):
        env = self.fixture_env('one' if worker or args[0]=='review' else COORD, mode)
        proc = subprocess.Popen([sys.executable, '-c', FAKE, SCRIPT, *args], env=env,
                                cwd=self.worker if worker else self.repo,
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def stop():
            if proc.poll() is None:
                proc.terminate()
            proc.communicate(timeout=5)
        self.addCleanup(stop)
        return proc

    def queued(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        self.claim('a')
        (self.worker / 'docs').write_text('a\n')
        self.git('-C', self.worker, 'add', 'docs')
        self.git('-C', self.worker, 'commit', '-qm', 'a')
        run('review', 'a', 'ok')
        self.git('merge', '--ff-only', '--quiet', 'codex/a')
        run('done', 'a', 'ok', '--exempt', 'docs')
        run('plan', 'busy', *self.plan, '--scope', 'docs')
        self.legacy_queue('b', 'a', ['busy'])

    def test_standby(self):
        run = self.call_cli
        self.queued()
        self.observe('b', status='active', error='空闲')
        self.observe('b', flags=['waitingOnApproval'], error='空闲')
        self.observe('b', age=60, error='过期')
        self.observe('b', mode='list-approval', error='空闲')
        self.observe('b', mode='stop', error='空闲')
        self.assertIn('wait-ready b', self.observe('b'))
        self.observe('b', error='不能重复')
        run('plan', 'other', *self.plan, '--readonly')
        run('bind', 'other', 'one', self.worker, error='占用')
        waiter = self.child('wait-ready', 'b', '--seconds', '8', worker=True)
        for _ in range(40):
            if '"standby": "waiting"' in run('list'):
                break
            time.sleep(.05)
        else:
            self.fail('没有进入等待')
        run('wait-ready', 'b', cwd=self.worker, error='已开始')
        released = json.loads(run('cancel', 'busy', 'withdrawn', current=COORD))
        self.assertEqual(released['standby'], ['b'])
        out, err = waiter.communicate(timeout=6)
        self.assertEqual(waiter.returncode, 0, err)
        self.assertIn('claim b', out)
        run('claim', 'b', cwd=self.worker)
        run('claim', 'b', cwd=self.worker, error='重复执行')
        self.assertFalse((self.repo.parent/'sent').exists())

    def test_interrupted_waiter(self):
        self.queued()
        self.observe('b')
        waiter = self.child('wait-ready', 'b', '--seconds', '15', worker=True)
        for _ in range(40):
            if '"standby": "waiting"' in self.call_cli('list'):
                break
            time.sleep(.05)
        else:
            self.fail('没有进入等待')
        waiter.terminate()
        waiter.wait(timeout=5)
        self.assertIn('预留失效', self.call_cli('brief'))
        self.call_cli('cancel', 'busy', 'release', current=COORD)
        self.assertIn('b | waiting', self.call_cli('board'))
        self.assertFalse((self.repo.parent/'sent').exists())

    def test_standby_timeout(self):
        self.queued()
        self.observe('b')
        self.call_cli('wait-ready', 'b', '--seconds', '1', cwd=self.worker, error='未认领')
        self.assertIn('预留失效', self.call_cli('brief'))
        self.call_cli('cancel', 'busy', 'withdrawn', current=COORD)
        self.call_cli('patrol', '--apply')
        self.assertFalse((self.repo.parent/'sent').exists())

    def test_patrol_timer(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--readonly')
        run('bind', 'a', 'one', self.worker)
        self.claim('a')
        proc = self.child('patrol', '--ticks', '10', '--interval', '1', mode='offline')
        self.assertIn('待核实', proc.stdout.readline())
        run('patrol', error='已有巡检')
        self.assertIn('退避', proc.stdout.readline())
        proc.terminate()
        proc.wait(timeout=4)
        self.assertEqual(proc.returncode, 0)
        run('blocked', 'a', 'waiting on user')
        self.assertIn('blocked', run('patrol', '--apply'))
        self.assertFalse((self.repo.parent/'sent').exists())
        run('cancel', 'a', 'withdrawn')
        self.assertEqual(len(run('patrol', '--ticks', '3').splitlines()), 1)

    def test_patrol_wake(self):
        self.queued()
        run = self.call_cli
        run('cancel', 'busy', 'withdrawn', current=COORD, mode='unloaded')
        self.assertIn('待首次投递', run('patrol'))
        run('patrol', '--apply', mode='stop-scan')
        self.assertFalse((self.repo.parent/'sent').exists())
        self.assertIn('sent', run('patrol', '--apply'))
        run('patrol', '--apply')
        self.assertEqual(len((self.repo.parent/'sent').read_text().splitlines()), 1)

    def test_patrol_checkpoint(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        run('send', 'a')
        run('claim', 'a', cwd=self.worker)
        (self.worker / 'docs').write_text('a\n')
        self.git('-C', self.worker, 'add', 'docs')
        self.git('-C', self.worker, 'commit', '-qm', 'a')
        token = json.loads(run('review', 'a', 'checked'))['review_token']
        self.git('merge', '--ff-only', '--quiet', 'codex/a')
        run('checkpoint', 'a', token, 'integrated', 'test', '--recoverable')
        for mode in ('unloaded', 'busy', 'stop', 'queued', 'approval', 'other-turn', 'bad-request', 'idle'):
            run('patrol', '--apply', mode=mode)
        self.assertIn('可核实断点', run('patrol', mode='failed'))
        with (self.repo / '.git' / (PREFIX + '-delivery.lock')).open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn('整合安装中', run('patrol', '--apply', mode='failed'))
        sent = self.repo.parent/'sent'
        self.assertEqual(len(sent.read_text().splitlines()), 1)
        self.assertIn('sent', run('patrol', '--apply', mode='failed'))
        run('patrol', '--apply', mode='failed')
        self.assertEqual(len(sent.read_text().splitlines()), 2)
        status = json.loads(run('watch', 'a').splitlines()[0])
        token = status['rescue']['token']
        run('done', 'a', 'skip', '--exempt', 'docs', error='先认领')
        run('claim-recovery', 'a', token, current='other', error='仅限绑定')
        self.assertIn('integrated', run('claim-recovery', 'a', token))
        run('claim-recovery', 'a', token, error='已认领')
        run('done', 'a', 'ok', '--exempt', 'docs')

    def test_external_wake(self):
        self.queued()
        run = self.call_cli
        result = json.loads(run('cancel', 'busy', 'withdrawn', current=COORD))
        self.assertEqual(result['dispatch'][0]['turn_id'], 'delivered')
        sent = json.loads((self.repo.parent/'sent').read_text())
        self.assertEqual(sent['threadId'], 'one')
        self.assertIn('claim b', sent['input'][0]['text'])
        self.assertTrue(json.loads(run('send', 'b'))['skipped'])
        run('claim', 'b', cwd=self.worker)

    def test_native_fallback(self):
        run = self.call_cli
        run('plan', 'wrong', *self.plan, '--readonly')
        run('bind', 'wrong', 'one', self.worker)
        self.assertEqual(json.loads(run('send', 'wrong', mode='wrong'))['delivery'], 'mismatch')
        run('prompt', 'wrong', error='禁止重复')
        run('cancel', 'wrong', 'incorrect binding', current=COORD)
        for mode in ('unloaded', 'busy', 'queued'):
            run('plan', mode, *self.plan, '--readonly')
            run('bind', mode, 'one', self.worker)
            self.assertEqual(json.loads(run('send', mode, mode=mode))['delivery'], 'native')
            run('prompt', mode, error='核对桌面')
            if mode == 'unloaded':
                self.assertIn('claim ' + mode, self.observe(mode))
                run('claim', mode, cwd=self.worker)
            else:
                self.observe(mode, mode=mode, error='空闲')
            run('cancel', mode, 'withdrawn')
        self.assertFalse((self.repo.parent/'sent').exists())

    def test_brief(self):
        run = self.call_cli
        empty = run('brief')
        self.assertIn(str(self.repo.resolve()), empty)
        self.assertIn('.scratch/handoffs/orchestrator.md', empty)
        self.assertEqual(self.ledger.exists(), INITIALIZE)
        run('plan', 'a', *self.plan, '--scope', 'lib')
        run('bind', 'a', 'one', self.worker)
        run('blocked', 'a', '原因\n' + 'x' * 150)
        run('plan', 'b', *self.plan[2:], '--after', 'a', '--readonly')
        summary = run('brief')
        self.assertIn('a | blocked | sample | one | ' + str(self.worker.resolve()) + ' | 原因 x', summary)
        self.assertIn('b | waiting', summary)
        self.assertIn('等待 a=blocked', summary)
        self.assertNotIn('x' * 100, summary)

    def test_watch(self):
        run = self.call_cli
        run('watch', 'a', error='未知任务')
        self.assertEqual(self.ledger.exists(), INITIALIZE)
        run('plan', 'a', *self.plan, '--scope', 'lib')
        run('watch', 'a', error='已绑定')
        task = json.loads(run('bind', 'a', 'one', self.worker))
        prepared = run('prompt', 'a')
        task['delivery'] = 'prepared'
        before = run('list')
        prompt = run('watch', 'a')
        watched = json.loads(prompt.splitlines()[0])
        if INITIALIZE:
            self.assertIn('board add', watched.pop('board'))
        self.assertEqual(watched, dict(task, branch='codex/a'))
        for message in (prompt, prepared):
            for phrase in ('当前执行会话', '不回传', 'deliver a', *DELIVERY, 'blocked'):
                self.assertIn(phrase, message)
            for phrase in ('wait_threads', 'collaboration.', '验收代理', '心跳'):
                self.assertNotIn(phrase, message)
        self.assertEqual(prompt, run('watch', 'a'))
        self.assertEqual(before, run('list'))
        run('blocked', 'a', 'needs input')
        self.assertIn('needs input', run('watch', 'a'))
        run('cancel', 'a', 'withdrawn')
        run('watch', 'a', error='已绑定')

    def test_latest_follow(self):
        self.queued()
        run = self.call_cli
        run('cancel', 'busy', 'stop', current=COORD)
        run('claim', 'b', cwd=self.worker)
        (self.worker / 'docs').write_text('second\n')
        self.git('-C', self.worker, 'commit', '-qam', 'second')
        run('review', 'b', 'ok')
        self.git('merge', '--ff-only', '--quiet', 'codex/a')
        second = json.loads(run('done', 'b', 'ok', '--exempt', 'docs'))
        follow = ['plan', 'c', '--follow', 'a', *self.plan[2:], '--scope', 'docs']
        (self.repo / 'docs').write_text('third\n')
        run(*follow, error='主目录不一致')
        (self.repo / 'docs').write_text('second\n')
        task = json.loads(run(*follow))
        self.assertEqual((task['base'], task['reuse']), (second['head'], 'b'))
        run('prompt', 'c')
        (self.repo / 'docs').write_text('after dispatch')
        run('claim', 'c', cwd=self.worker, error='派发后主目录变化')

    def test_patch_dependency(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('plan', 'b', *self.plan[2:], '--after', 'a', '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        self.claim('a')
        for root in (self.worker, self.repo):
            (root / 'docs').write_text('same\n')
            self.git('-C', root, 'add', 'docs')
            self.git('-C', root, 'commit', '-qm', root.name)
        run('review', 'a', 'ok')
        run('done', 'a', 'ok', '--exempt', 'docs')
        run('activate', 'b', '--base', 'HEAD^', error='基线未包含')
        run('activate', 'b', '--base', 'HEAD')

    def test_concurrent_claim(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--readonly')
        run('bind', 'a', 'one', self.worker)
        run('prompt', 'a')
        jobs = [self.child('claim', 'a', worker=True) for _ in range(5)]
        for job in jobs:
            job.communicate(timeout=8)
        self.assertEqual(sum(job.returncode == 0 for job in jobs), 1)
        run('withdraw', 'a', 'late', current=COORD, error='未认领')

    def finish_files(self, key, files, merge=True):
        self.claim(key)
        for name, data in files.items():
            target = self.worker / name
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_text(data)
        self.git('-C', self.worker, 'add', *files)
        self.git('-C', self.worker, 'commit', '-qm', key)
        self.call_cli('review', key, 'tested')
        if merge:
            self.git('merge', '--ff-only', '--quiet', 'codex/a')
        else:
            for name in files:
                (self.repo / name).write_text(files[name])
        return json.loads(self.call_cli('done', key, 'verified', '--exempt',
                                        'tools' if next(iter(files)).startswith('tools/') else 'docs'))

    def packet(self, **kwargs):
        row = dict(kind='codex', hostId='local', id='one', cwd=str(self.worker.resolve()),
                   status='idle', activeFlags=[])
        row.update(kwargs)
        return json.dumps(dict(observed_at=time.time(), threads=[row]))

    def reply(self, **changes):
        value = dict(threadId='one', turnId='turn2', prompt='never-store-this')
        value.update(changes)
        return json.dumps(dict(content=[dict(type='text', text=json.dumps(value))], isError=False))

    def test_receipt_projection_invariants(self):
        """Same target-bound evidence before and after transport, independent of order."""
        from itertools import product
        from agent_dispatch.desktop import native_outcome, receipt_object, turn_fingerprint
        bridge = Path(__file__).parent / 'agent_dispatch/desktop_bridge.js'
        js = r"""
const fs = require('fs'), assert = require('assert')
const bridge = eval(fs.readFileSync(process.argv[1],'utf8'))
const packets = JSON.parse(fs.readFileSync(0,'utf8'))
const idle = {id:'one',hostId:'local',kind:'codex',cwd:'/fixture',status:'idle'}
async function project(packet) {
  let n = 0
  const tools = {
    exec_command({cmd}) {
      assert(!cmd.includes('private-body'))
      const out = [{threadId:'one'}, {id:'a',delivery:'prepared',token:'token',
        request:{tool:'send_message_to_thread',arguments:{threadId:'one',hostId:'local'}}},
        {threadId:'one',expires_at:Date.now()/1000+5}]
      return n===3 ? {exit_code:1} : {exit_code:0,output:JSON.stringify(out[n++])}
    },
    mcp__codex_app__list_threads:()=>({structuredContent:{threads:[idle]}}),
    mcp__codex_app__read_thread:()=>({structuredContent:{thread:idle}}),
    mcp__codex_app__send_message_to_thread:()=>packet
  }
  return (await bridge(tools,'/fixture','dispatch.py',['send','a'],true)).stdin
}
;(async () => {
  for (const packet of packets) console.log(JSON.stringify(await project(packet)))
})().catch(e=>{console.error(e);process.exitCode=1})
"""
        def source(turn, identity):
            return dict(threadId=identity, turnId=turn, message='private-body')
        cases = []
        for ids in product(('one', 'other'), repeat=4):
            root, structured, block, text = [source(k, t) for k, t in zip('abcd', ids)]
            turns = set()
            if ids[0] == 'one':
                turns.add('a')
                if ids[1] == 'one':
                    turns.add('b')
                if ids[2] == 'one':
                    turns.add('c')
                    if ids[3] == 'one':
                        turns.add('d')
            entry = dict(block, type='text', text=json.dumps(text))
            for blocks in ([entry], [entry, entry], [entry, None], [None, entry]):
                packet = dict(root, structuredContent=structured, content=blocks)
                for data in (packet, dict(reversed(list(packet.items())))):
                    cases.append((data, 'unknown', turns))
        valid = source('ok', 'one')
        for body in (valid, dict(structuredContent=valid),
                     dict(content=[dict(type='text', text=json.dumps(valid))])):
            cases.append((body, 'accepted', {'ok'}))
        for text, turns in [
                            ('{"threadId":"one","turnId":"x","metadata":{"x":1,"x":2}}', {'x'}),
                            ('{"threadId":"one","turnId":"x","metadata":[[{"a":1,"a":1}]]}', {'x'}),('{"threadId":"one","turnId":"x","turnId":"y"}', {'x','y'}),
                            ('{"threadId":"other","threadId":"one","turnId":"x"}', set()),
                            ('{"threadId":"one","turnId":"x","success":true,"success":false}', {'x'})]:
            cases.append((dict(content=[dict(type='text', text=text)]), 'unknown', turns))
        cases += [(dict(threadId='one', submitted=False),'failed',set()),
                  (dict(content=[dict(type='text', threadId='one',turnId='x',text='bad')]),'unknown',{'x'}),
                  (dict(content=[dict(type='text', threadId='one',turnId='x',
                                      text='{"turnId":"y"}')]),'unknown',{'x','y'}),
                  (dict(content=[dict(type='text', hostId='remote',text=json.dumps(valid))]),'unknown',set())]
        result = subprocess.run(['node', '-e', js, bridge], cwd=self.repo, check=True,
                                input=json.dumps([p for p, _, _ in cases]), text=True, stdout=subprocess.PIPE)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), len(cases))
        for (packet, outcome, turns), line in zip(cases, lines):
            for raw in (json.dumps(packet), line):
                seen = set()
                reply = json.loads(raw, object_pairs_hook=receipt_object)
                self.assertEqual(native_outcome(reply, 'one', 'old', seen)[0], outcome, raw)
                self.assertEqual(seen, set(map(turn_fingerprint, turns)), raw)

    def test_replay_history_scoped_to_thread(self):
        from agent_dispatch import cli, desktop
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker, '--send', '--desktop', mode='unloaded', data=self.packet())
        task = json.loads(run('list').strip().splitlines()[-1])
        with sqlite3.connect(self.ledger) as db:
            for owner, blocked in [('other',False), ('one',True)]:
                cli.save(db, dict(id='older', thread=owner, state='done',
                                  native_seen=[desktop.turn_fingerprint('t')]))
                self.assertEqual(cli.known_turn(db, task, 't'), blocked)

    def test_receipt_matrix(self):
        """Independent truth tables, including inconsistent structured/text turns."""
        from argparse import Namespace
        from itertools import product
        from agent_dispatch import cli

        # Order for both flags: omitted, true, false, invalid. Each row is submitted,
        # each column success. N neutral, Y positive, D negative without proof of
        # non-submission, F explicit non-submission, X invalid or inconsistent.
        pair = ('NYDX', 'YYXX', 'FXFX', 'XXXX')
        combine = dict(N='NYDFX', Y='YYXXX', D='DXDFX', F='FXFFX', X='XXXXX')
        index = 'NYDFX'.index
        decisions = {'new': 'AAUUU', 'absent': 'UUUFU'}
        states = dict(A=('accepted', 'sent'), F=('failed', 'failed'), U=('unknown', 'uncertain'))
        values = ('omit', True, False, 1)
        flags = []
        for i, j in product(range(4), repeat=2):
            flags.append((pair[i][j], {k: v for k, v in [('submitted', values[i]), ('success', values[j])]
                                      if v != 'omit'}))
        turns = dict(new={'turnId': 'new'}, absent={}, old={'turnId': 'turn1'},
                     reused={'turnId': 'used'}, empty={'turnId': ''}, null={'turnId': None})
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        reserved = json.loads(run('bind', 'a', 'one', self.worker, '--send', '--desktop',
                                  mode='unloaded', data=self.packet()))
        task = json.loads(run('list').strip().splitlines()[-1])
        # Each case starts from the same actual reservation. Only the CLI tests
        # below persist outcomes, deliver claims and replay late responses.
        args = Namespace(token=reserved['token'])
        totals = dict(A=0, F=0, U=0)
        with sqlite3.connect(self.ledger) as db:
            cli.save(db, dict(id='other', thread='one', state='done', native_turn='used'))

            def verify(packet, evidence, turn):
                code = decisions.get(turn, 'UUUUU')[index(evidence)]
                expected = states[code]
                args.reply = packet
                current = task.copy()
                cli.native_result(db, current, args)
                actual = current['native_result'], current['delivery']
                if actual != expected or current.get('native_turn') != ('new' if code == 'A' else None):
                    self.fail((packet, expected, actual))
                totals[code] += 1

            payloads = [(vote, key, dict(threadId='one', **bits, **turn))
                        for vote, bits in flags for key, turn in turns.items()]
            for vote, turn, body in payloads:
                verify(body, vote, turn)
                text = [dict(type='text', text=json.dumps(body))]
                for outer, envelope in flags:
                    combined = combine[outer][index(vote)]
                    verify(dict(envelope, structuredContent=body), combined, turn)
                    verify(dict(envelope, content=text), combined, turn)
                    for second, other_turn, other_body in payloads:
                        merged = combine[combined][index(second)]
                        verify(dict(envelope, content=text, structuredContent=other_body),
                               merged, turn if turn == other_turn else 'different')
        self.assertEqual(sum(totals.values()), 150624)
        # For n sources, 4^n affirmative-compatible flag pairs, and
        # 4^n - 2^n negative-compatible pairs containing explicit non-submission.
        self.assertEqual(totals, dict(A=100, F=82, U=150442))

    def test_receipt_history_consistency(self):
        from agent_dispatch import cli
        from argparse import Namespace
        from itertools import product
        # Vary both sides of the pause. An out-of-phase receipt must not
        # authorize a send, confirm a different turn or deny a late claim.
        packets = [{}, dict(threadId='one', submitted=False),
                   dict(threadId='one', turnId='red'), dict(threadId='one', turnId='blue')]
        with sqlite3.connect(':memory:') as db:
            db.execute('CREATE TABLE events (id TEXT, data TEXT)')
            for index, (before, after) in enumerate(product(packets, repeat=2)):
                key = str(index)
                task = dict(id=key, thread='one', state='blocked', delivery='prepared',
                            native_token=key, dispatch_id=key, idle_turn='start')
                db.execute('DELETE FROM events')
                cli.save(db, task)
                with self.assertRaisesRegex(SystemExit, '任务不在执行中'):
                    cli.native_result(db, task, Namespace(token=key, reply=before))
                resumed = cli.latest_tasks(db)[key]
                resumed.update(state='running')
                args = Namespace(token=key, reply=after)
                self.assertTrue(cli.native_result(db, resumed, args))
                self.assertEqual((resumed['native_result'], resumed['delivery']), ('unknown', 'uncertain'))
                self.assertIsNone(cli.native_result(db, resumed, args))

    def test_blocked_receipt_cannot_deny_late_claim(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        task = json.loads(run('bind', 'a', 'one', self.worker, '--send', '--desktop',
                              mode='unloaded', data=self.packet()))
        receipt = ('receipt', 'a', task['token'])
        run('blocked', 'a', 'paused')
        run(*receipt, data=self.reply(), error='任务不在执行中')
        run('claim', 'a', cwd=self.worker, error='禁止重复')
        run('resume', 'a', 'resume')
        run('confirm-native', 'a', task['token'], mode='unloaded', data=self.packet(), error='预留失效')
        denial = json.dumps(dict(threadId='one', submitted=False))
        result = json.loads(run(*receipt, data=denial))
        self.assertEqual((result['result'], result['delivery']), ('unknown', 'uncertain'))
        self.assertEqual(json.loads(run(*receipt, data=denial)), result)
        self.assertTrue(json.loads(run('send', 'a'))['skipped'])
        run('claim', 'a', cwd=self.worker)
        run('claim', 'a', cwd=self.worker, error='已认领')

    def test_conflicting_submission_allows_late_claim(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        task = json.loads(run('bind', 'a', 'one', self.worker, '--send', '--desktop',
                              mode='unloaded', data=self.packet()))
        response = dict(submitted=True, structuredContent=dict(threadId='one', submitted=False))
        args = ('receipt', 'a', task['token'])
        first = json.loads(run(*args, data=json.dumps(response)))
        self.assertEqual((first['result'], first['delivery']), ('unknown', 'uncertain'))
        self.assertTrue(json.loads(run('send', 'a'))['skipped'])
        run('claim', 'a', cwd=self.worker)
        self.assertEqual(json.loads(run(*args, data=json.dumps(response)))['delivery'], 'claimed')
        run(*args, data=self.reply(), error='禁止改写')
        run('claim', 'a', cwd=self.worker, error='已认领')

    def test_receipt_invalid_sources(self):
        from agent_dispatch.desktop import native_outcome
        body = dict(threadId='one', turnId='turn2')
        for field in ('submitted', 'success', 'isError', 'error'):
            for invalid in (None, 0, 1, 'false', [], {}):
                for packet in (dict(body, **{field:invalid}), dict(structuredContent=body, **{field:invalid})):
                    self.assertEqual(native_outcome(packet, 'one', 'turn1'), ('unknown', None))
        text = dict(type='text', text=json.dumps(body))
        for packet in (dict(content=[dict(text, submitted=False)]), dict(content=[text, text]), dict(content=[dict(text, type='image')]),
                       dict(content=[dict(type='text', text='{"threadId":"bad","threadId":"one","turnId":"turn2"}')]),
                       dict(content=[text], structuredContent=dict(body, turnId='different')),
                       dict(content=[text], structuredContent=dict(body, threadId='different')),
                       dict(content=[text], structuredContent=dict(body, hostId='remote')),
                       dict(content=[text], structuredContent=dict(body, isError=True)),
                       dict(content=[text], error='error'), dict(content=[text], status='failed'),
                       dict(content=[text], turnId='turn2'), dict(content=[text], threadId='bad'),
                       dict(body, turnId='two words'), dict(body, turnId=1), dict(body, turnId=True),
                       dict(threadId='one', submitted=False, status='accepted')):
            self.assertEqual(native_outcome(packet, 'one', 'turn1'), ('unknown', None))

    def test_native_wrappers(self):
        from agent_dispatch.desktop import native_outcome
        valid = dict(threadId='one', turnId='turn2')
        for packet in (valid, dict(structuredContent=valid), json.loads(self.reply()),
                       dict(structuredContent=valid, **json.loads(self.reply()))):
            self.assertEqual(native_outcome(packet, 'one', 'turn1'), ('accepted', 'turn2'))
        for packet in (None, {}, dict(threadId='one'), dict(turnId='turn2'),
                       dict(valid, hostId='remote'), dict(valid, threadId='two'), dict(valid, turnId='turn1'),
                       dict(valid, submitted=False), dict(valid, turnId=' '), dict(isError=True, **valid),
                       dict(structuredContent=valid, **json.loads(self.reply(threadId='two'))),
                       dict(structuredContent=valid, success=False), dict(structuredContent=valid, submitted=False),
                       dict(structuredContent=valid, hostId='remote'), dict(structuredContent=valid, turnId='old'),
                       dict(content=[dict(type='text', text='bad')])):
            self.assertEqual(native_outcome(packet, 'one', 'turn1'), ('unknown', None))

    def test_ambiguous_turn_replay_after_late_claim(self):
        from hashlib import sha256
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        first = json.loads(run('bind', 'a', 'one', self.worker, '--send', '--desktop',
                               mode='unloaded', data=self.packet()))
        prior = ('receipt', 'a', first['token'])
        packet = json.dumps(dict(success=False, structuredContent=dict(
            threadId='one', turnId='uncertain-turn', message='do-not-persist')))
        self.assertEqual(json.loads(run(*prior, data=packet))['delivery'], 'uncertain')
        with sqlite3.connect(self.ledger) as db:
            row = db.execute('SELECT data FROM events ORDER BY rowid DESC LIMIT 1').fetchone()[0]
            self.assertNotIn('uncertain-turn', row)
            self.assertNotIn('do-not-persist', row)
            self.assertEqual(json.loads(row)['native_seen'], [sha256(b'uncertain-turn').hexdigest()])
        run('claim', 'a', cwd=self.worker)
        self.revision('one')
        run('review', 'a', 'tested')
        self.git('merge', '--ff-only', '--quiet', 'codex/a')
        run('done', 'a', 'ok', '--exempt', 'docs')
        second = json.loads(run('plan', 'b', '--follow', 'a', *self.plan[2:], '--scope', 'docs',
                                '--send', '--desktop', mode='next-turn', data=self.packet()))
        self.assertEqual(json.loads(run(*prior, data=packet))['delivery'], 'claimed')
        replay = json.dumps(dict(threadId='one', turnId='uncertain-turn'))
        args = ('receipt', 'b', second['token'])
        self.assertEqual(json.loads(run(*args, data=replay))['delivery'], 'uncertain')
        self.assertTrue(json.loads(run('send', 'b'))['skipped'])
        run('claim', 'b', cwd=self.worker)
        self.assertEqual(json.loads(run(*args, data=replay))['delivery'], 'claimed')

    def test_ambiguous_sibling_evidence(self):
        from agent_dispatch.desktop import native_outcome, turn_fingerprint
        text = dict(type='text', text=self.reply())
        for packet in (dict(success=False, **json.loads(self.reply())),
                       dict(isError=True, structuredContent=dict(threadId='one', turnId='turn2')),
                       dict(structuredContent=dict(threadId='one', turnId='turn2'), content=[text]),
                       dict(content=[text, json.loads(self.reply())['content'][0]])):
            seen = set()
            self.assertEqual(native_outcome(packet, 'one', 'turn1', seen), ('unknown', None))
            self.assertEqual(seen, {turn_fingerprint('turn2')})
        seen = set()
        conflict = dict(structuredContent=dict(threadId='one', turnId='turn3'), **json.loads(self.reply()))
        self.assertEqual(native_outcome(conflict, 'one', 'turn1', seen), ('unknown', None))
        self.assertEqual(seen, {turn_fingerprint('turn2'), turn_fingerprint('turn3')})

    def test_prior_idle_turn_is_not_a_new_receipt(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        first = json.loads(run('bind', 'a', 'one', self.worker, '--send', '--desktop',
                               mode='unloaded', data=self.packet()))
        prior = ('receipt', 'a', first['token'])
        self.assertEqual(json.loads(run(*prior, data=self.reply()))['result'], 'accepted')
        run('claim', 'a', cwd=self.worker)
        self.revision('one')
        run('review', 'a', 'tested')
        self.git('merge', '--ff-only', '--quiet', 'codex/a')
        run('done', 'a', 'ok', '--exempt', 'docs')
        second = json.loads(run('plan', 'b', '--follow', 'a', *self.plan[2:], '--scope', 'docs',
                                '--send', '--desktop', mode='next-turn', data=self.packet()))
        self.assertEqual(second['delivery'], 'prepared')
        self.assertEqual(json.loads(run(*prior, data=self.reply()))['result'], 'accepted')
        receipt = ('receipt', 'b', second['token'])
        self.assertEqual(json.loads(run(*receipt, data=self.reply(turnId='turn1')))['delivery'], 'uncertain')
        run(*receipt, data=self.reply(turnId='turn3'), error='禁止改写')
        self.assertTrue(json.loads(run('send', 'b'))['skipped'])

    def test_legacy_missing_previous_retains_turn(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        legacy = json.loads(self.observe('a').splitlines()[0])
        with sqlite3.connect(self.ledger) as db:
            rowid, raw = db.execute('SELECT rowid,data FROM events ORDER BY rowid DESC LIMIT 1').fetchone()
            record = json.loads(raw)
            record.pop('idle_turn')
            record.pop('expires_at')
            db.execute('UPDATE events SET data=? WHERE rowid=?', (json.dumps(record), rowid))
        result = json.loads(run('receipt', 'a', legacy['native_token'], data=self.reply(turnId='legacy')))
        self.assertEqual(result['delivery'], 'uncertain')
        run('claim', 'a', cwd=self.worker)
        self.revision('one')
        run('review', 'a', 'tested')
        self.git('merge', '--ff-only', '--quiet', 'codex/a')
        run('done', 'a', 'ok', '--exempt', 'docs')
        second = json.loads(run('plan', 'b', '--follow', 'a', *self.plan[2:], '--scope', 'docs',
                                '--send', '--desktop', mode='next-turn', data=self.packet()))
        replay = json.loads(run('receipt', 'b', second['token'], data=self.reply(turnId='legacy')))
        self.assertEqual(replay['delivery'], 'uncertain')

    def test_legacy_prepare_rejects_previous_turn(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        task = json.loads(self.observe('a').splitlines()[0])
        result = json.loads(run('receipt', 'a', task['native_token'], data=self.reply(turnId='turn1')))
        self.assertEqual(result['delivery'], 'uncertain')

    def test_confirm_native(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        result = json.loads(run('bind', 'a', 'one', self.worker, '--send', '--desktop',
                                mode='unloaded', data=self.packet()))
        self.assertEqual(json.loads(run('desktop-target', 'a'))['threadId'], 'one')
        args = ('confirm-native', 'a', result['token'])
        run(*args, mode='other-turn', data=self.packet(), error='预留失效')
        for mode in ('queued', 'list-approval', 'busy'):
            run(*args, mode=mode, data=self.packet(), error='禁止发送')
        run(*args, mode='unloaded', data=self.packet(status='active'), error='禁止发送')
        check = json.loads(run(*args, mode='unloaded', data=self.packet()))
        self.assertEqual(check['threadId'], 'one')
        run(*args, mode='unloaded', data=self.packet(), error='禁止重发')
        result = json.loads(run('receipt', 'a', result['token'], data=self.reply(threadId='stale')))
        self.assertEqual(result['delivery'], 'uncertain')
        self.assertNotIn('never-store-this', run('list'))
        self.assertTrue(json.loads(run('send', 'a'))['skipped'])

    def test_bridge_conflicting_observations(self):
        bridge = Path(__file__).parent / 'agent_dispatch/desktop_bridge.js'
        js = r"""
const assert = require('assert')
const bridge = eval(require('fs').readFileSync(process.argv[1],'utf8'))
const idle = {id:'one',hostId:'local',kind:'codex',cwd:'/fixture',status:{type:'idle'}}
const dual = (a,b) => ({structuredContent:a,content:[{type:'text',text:JSON.stringify(b)}]})
async function check(stage, conflicting) {
  let calls = 0, sends = 0
  const tools = {
    exec_command() {
      const replies = [{threadId:'one'}, {id:'a', delivery:'prepared',token:'token',
        request:{tool:'send_message_to_thread',arguments:{threadId:'one',hostId:'local'}}}]
      return {exit_code:0,output:JSON.stringify(replies[calls++])}
    },
    mcp__codex_app__list_threads() {
      const row = stage === 'lookup' ? {...idle,status:'notLoaded'} : idle
      return dual({threads:[row]},{threads:[stage === 'list' ? conflicting : row]})
    },
    mcp__codex_app__read_thread() { return dual({thread:idle},{thread:conflicting}) },
    mcp__codex_app__send_message_to_thread() { sends++ }
  }
  await assert.rejects(bridge(tools,'/fixture','dispatch.py',['send','a'],true), /来源冲突/)
  assert.strictEqual(calls,stage === 'refresh' ? 2 : 1)
  assert.strictEqual(sends,0)
}
;(async () => {
  for (const stage of ['list','lookup','refresh']) {
    await check(stage,{...idle,status:{type:'active'}})
    await check(stage,{...idle,activeFlags:['waitingOnApproval']})
    await check(stage,{...idle,status:{type:'idle',activeFlags:['waitingOnApproval']}})
    await check(stage,{...idle,cwd:'/different'})
  }
})().catch(e=>{console.error(e);process.exitCode=1})
"""
        subprocess.run(['node', '-e', js, bridge], cwd=self.repo, check=True, timeout=10)

    def test_bridge_conflicting_ack(self):
        self.bridge_case('conflict')

    def test_desktop_bridge(self):
        self.bridge_case('accepted')

    def bridge_case(self, kind):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        # Real JS/CLI boundary, disposable Git and injected MCP endpoints only.
        stub = self.repo.parent / "test's dispatch.py"
        stub.write_text("import sys; sys.argv.insert(1," + repr(str(SCRIPT)) + ")\n" + FAKE)
        bridge = Path(__file__).parent / 'agent_dispatch/desktop_bridge.js'
        js = r"""
const fs = require('fs'), {spawnSync} = require('child_process'), assert = require('assert')
const [file,script,cwd,worker,kind] = process.argv.slice(1)
const bridge = eval(fs.readFileSync(file,'utf8'))
let sends = 0, reads = 0
const tools = {
  exec_command({cmd}) {
    assert(!cmd.includes('private-body'))
    const p = spawnSync('bash',['-c',cmd],{cwd,encoding:'utf8'})
    return {exit_code:p.status, output:p.stderr+p.stdout}
  },
  mcp__codex_app__list_threads() {return {structuredContent:{threads:[{kind:'codex',hostId:'local',cwd:worker,id:'one',status:'notLoaded'}]}}},
  mcp__codex_app__read_thread(args) {
    assert.deepStrictEqual(args,{threadId:'one',hostId:'local',includeTurns:false})
    reads++
    return {content:[{type:'text',text:JSON.stringify({thread:{
      id:'one',kind:'codex',hostId:'local',cwd:worker,status:{type:'idle'},title:'private-body',
      activeFlags:reads===1 ? ['waitingOnApproval'] : undefined
    }})}]}
  },
  mcp__codex_app__send_message_to_thread(args) {
    assert.strictEqual(args.threadId,'one')
    sends++
    if (kind === 'block-turn') return {content:[{type:'text',threadId:'one',turnId:'disputed',
      text:JSON.stringify({threadId:'one',turnId:'inner',message:'private-body'})}]}
    if (kind === 'same') return {content:[{type:'text',
      text:'{"threadId":"one","turnId":"disputed","turnId":"disputed","msg":"private-body"}'}]}
    if (kind === 'duplicate') return {content:[{type:'text',
      text:'{"threadId":"one","turnId":"disputed","submitted":true,"submitted":false}'}]}
    if (kind === 'timeout') throw Error('fixture timeout')
    if (kind === 'extra') return {content:[{type:'text', submitted:false,
      text:JSON.stringify({threadId:'one',turnId:'disputed',message:'private-body'})}]}
    if (kind === 'conflict')
      return {submitted:true,structuredContent:{threadId:'one',submitted:false,message:'private-body'}}
    return {content:[{type:'text',text:JSON.stringify({threadId:'one',turnId:'turn2',message:{content:'private-body'}})}]}
  }
}
;(async () => {
  await assert.rejects(bridge(tools,cwd,script,['send','a']))
  const busy = await bridge(tools,cwd,script,['send','a'],true)
  assert.strictEqual(busy.delivery,'native')
  assert.strictEqual(sends,0)
  const result = await bridge(tools,cwd,script,['send','a'],true)
  assert.strictEqual(result.delivery,kind === 'accepted' ? 'sent' : 'uncertain')
  assert.strictEqual(reads,3)
  assert.strictEqual(sends,1)
  assert((await bridge(tools,cwd,script,['send','a'],true)).skipped)
  assert.strictEqual(sends,1)
})().catch(e=>{console.error(e);process.exitCode=1})
"""
        result = subprocess.run(['node', '-e', js, bridge, stub, self.repo, self.worker.resolve(),
                                 kind],
                                cwd=self.repo, env=self.fixture_env(COORD, 'unloaded'),
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('private-body', run('list'))

    def test_unknown_union_is_scoped_and_idempotent(self):
        from agent_dispatch.desktop import turn_fingerprint
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        first = json.loads(run('bind', 'a', 'one', self.worker, '--send', '--desktop',
                               mode='unloaded', data=self.packet()))
        args = ('receipt', 'a', first['token'])
        run(*args, data='{}')
        run('claim', 'a', cwd=self.worker)
        for body in (dict(threadId='wrong'), dict(hostId='remote'), dict(threadId='one'), {}):
            packet = dict(body, success=False, structuredContent=dict(threadId='one', turnId='red'))
            result = json.loads(run(*args, data=json.dumps(packet)))
            self.assertEqual((result['result'], result['delivery']), ('unknown','claimed'))
            if 'wrong' in body.values() or 'remote' in body.values():
                self.assertNotIn('native_seen', run('list'))
        value = dict(threadId='one', turnId='blue', submitted=False)
        data = json.dumps(dict(content=[dict(type='text', extra=True, text=json.dumps(value))]))
        run(*args, data=data)
        with sqlite3.connect(self.ledger) as db:
            count, raw = db.execute('SELECT count(*), max(rowid) FROM events').fetchone()
            latest = json.loads(db.execute('SELECT data FROM events WHERE rowid=?', (raw,)).fetchone()[0])
            self.assertEqual(latest['native_seen'], sorted(map(turn_fingerprint, ('red','blue'))))
            run(*args, data=data)
            self.assertEqual(count, db.execute('SELECT count(*) FROM events').fetchone()[0])

    def test_block_turn_replay(self):
        self.cross_task_replay('block-turn')

    def test_extra_block_replay(self):
        self.cross_task_replay('extra')

    def test_repeat_unknown_replay(self):
        self.cross_task_replay('timeout')

    def test_duplicate_signal_replay(self):
        self.cross_task_replay('duplicate')

    def test_late_success_replay(self):
        self.cross_task_replay('late')

    def test_duplicate_same_turn_replay(self):
        self.cross_task_replay('same')

    def test_duplicate_wrapper_replay(self):
        self.cross_task_replay('wrapper')

    def test_duplicate_target_evidence(self):
        from agent_dispatch.desktop import native_outcome, receipt_object, turn_fingerprint
        for raw, expected in [
            ('{"threadId":"one","threadId":"one","turnId":"x","turnId":"x"}', ['x']),
            ('{"threadId":"wrong","threadId":"one","turnId":"x"}', []),
            ('{"hostId":"remote","hostId":"local","threadId":"one","turnId":"x"}', []),
            ('{"threadId":"one","turnId":"x","turnId":"y"}', ['x','y']),
            ('{"content":[{"type":"text","text":"{}"}],"content":[{"type":"text","text":"{}"}]}', []),
        ]:
            seen = set()
            self.assertEqual(native_outcome(json.loads(raw, object_pairs_hook=receipt_object),
                                            'one', 'turn1', seen), ('unknown', None))
            self.assertEqual(seen, set(map(turn_fingerprint, expected)))

    def cross_task_replay(self, kind):
        self.bridge_case('timeout' if kind in ('late', 'wrapper') else kind)
        run = self.call_cli
        task = json.loads(run('list').strip().splitlines()[-1])
        prior = ('receipt', 'a', task['native_token'])
        if kind == 'wrapper':
            data = ('{"structuredContent":{"threadId":"one","turnId":"disputed"},'
                    '"structuredContent":{"threadId":"one","turnId":"second"}}')
            self.assertEqual(json.loads(run(*prior, data=data))['result'], 'unknown')
        if kind == 'late':
            for _ in range(2):
                run(*prior, data=self.reply(turnId='disputed'), error='禁止改写')
            self.assertEqual(json.loads(run('list').strip().splitlines()[-1])['delivery'], 'uncertain')
        if kind == 'timeout':
            packet = json.dumps(dict(success=False, structuredContent=dict(
                threadId='one', turnId='disputed', message='private-body')))
            self.assertEqual(json.loads(run(*prior, data=packet))['delivery'], 'uncertain')
            before = run('list')
            run(*prior, data=packet)
            self.assertEqual(before, run('list'))
        run('claim', 'a', cwd=self.worker)
        self.revision('one')
        run('review', 'a', 'tested')
        self.git('merge', '--ff-only', '--quiet', 'codex/a')
        run('done', 'a', 'ok', '--exempt', 'docs')
        second = json.loads(run('plan', 'b', '--follow', 'a', *self.plan[2:], '--scope', 'docs',
                                '--send', '--desktop', mode='next-turn', data=self.packet()))
        self.assertEqual(second['delivery'], 'prepared')
        args = ('receipt', 'b', second['token'])
        replay = json.dumps(dict(threadId='one', turnId='disputed'))
        self.assertEqual(json.loads(run(*args, data=replay))['delivery'], 'uncertain')
        self.assertTrue(json.loads(run('send', 'b'))['skipped'])
        run('claim', 'b', cwd=self.worker)
        self.assertNotIn('private-body', run('list'))
        self.assertNotIn('disputed', run('list'))

    def test_native_once(self):
        from concurrent.futures import ThreadPoolExecutor
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        hint = json.loads(run('bind', 'a', 'one', self.worker, '--send', mode='unloaded'))
        self.assertEqual(hint['observe']['tool'], 'list_threads')
        self.assertEqual(hint['threadId'], 'one')
        for mode, data in [('wrong', self.packet()), ('unloaded', self.packet(id='other')),
                           ('unloaded', self.packet(activeFlags=['waitingOnApproval'])),
                           ('unloaded', self.packet(cwd=str(self.repo))),
                           ('queued', self.packet()), ('list-approval', self.packet()),
                           ('other-turn', self.packet()), ('offline', self.packet()),
                           ('unloaded', '{"observed_at":0,"threads":[]}')]:
            self.assertTrue(json.loads(run('send', 'a', '--desktop', mode=mode, data=data))['skipped'])
        def submit(_):
            return json.loads(run('send', 'a', '--desktop', mode='unloaded', data=self.packet()))
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(submit, range(2)))
        result, = [r for r in results if 'request' in r]
        self.assertEqual(result['request']['tool'], 'send_message_to_thread')
        params = result['request']['arguments']
        self.assertEqual((params['hostId'], params['threadId']), ('local', 'one'))
        self.assertIn('claim a', params['prompt'])
        token = result['receipt'].split()[-1]
        run('receipt', 'a', 'wrong', data=self.reply(), error='不匹配')
        run('claim', 'a', cwd=self.worker)
        self.assertEqual(json.loads(run('receipt', 'a', token, data=self.reply()))['delivery'], 'claimed')
        run('receipt', 'a', token, data='{}', error='禁止改写')
        run('claim', 'a', cwd=self.worker, error='重复')
        self.assertFalse((self.repo.parent/'sent').exists())

    def native_outcome(self, result, state):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        request = json.loads(run('bind', 'a', 'one', self.worker, '--send', '--desktop',
                                 mode='unloaded', data=self.packet()))
        args = ('receipt', 'a', request['receipt'].split()[-1])
        data = {'unknown': '{}', 'accepted': self.reply(),
                'failed': json.dumps(dict(threadId='one', submitted=False))}[result]
        self.assertEqual(json.loads(run(*args, data=data, mode='other-turn'))['delivery'], state)
        with sqlite3.connect(self.ledger) as db:
            count = db.execute('SELECT count(*) FROM events').fetchone()
            self.assertEqual(json.loads(run(*args, data=data))['delivery'], state)
            self.assertEqual(count, db.execute('SELECT count(*) FROM events').fetchone())
        self.assertTrue(json.loads(run('send', 'a'))['skipped'])
        self.assertFalse((self.repo.parent/'sent').exists())

    def test_native_unknown(self):
        self.native_outcome('unknown', 'uncertain')
        self.call_cli('claim', 'a', cwd=self.worker)

    def test_native_failed(self):
        self.native_outcome('failed', 'failed')
        self.call_cli('claim', 'a', cwd=self.worker, error='未送达')

    def test_native_accepted(self):
        self.native_outcome('accepted', 'sent')
        self.call_cli('claim', 'a', cwd=self.worker)

    def test_direct_bind(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        result = json.loads(run('bind', 'a', 'one', self.worker, '--send'))
        self.assertEqual((result['delivery'], result['turn_id']), ('sent', 'delivered'))
        self.assertTrue(json.loads(run('send', 'a'))['skipped'])
        self.assertEqual(len((self.repo.parent/'sent').read_text().splitlines()), 1)

    def test_board_rules(self):
        run = self.call_cli
        if INITIALIZE:
            self.assertEqual(run('board', 'status').strip(), 'on 0')
            run('board', 'off')
        before = run('brief')
        self.assertEqual(run('board', 'status').strip(), 'off')
        run('board', 'on')
        args = ['board', 'add', 'decision', '--scope', '*', '--topic', '主题',
                '--text', '深色', '--why', '用户确认']
        run(*args, error='仅当前总指挥')
        key = run(*args, current=COORD).strip()
        self.assertEqual(key, run(*args, current=COORD).strip())
        run(*args, '--text', 'secret=123', current=COORD, error='非敏感')
        run(*args, '--scope', 'lib/shelf', '--text', '随系统', '--replaces', key, current=COORD)
        shelf = run('board', 'find', '主题', '--scope', 'lib/shelf/card')
        self.assertIn('随系统', shelf)
        self.assertNotIn('深色', shelf)
        home = run('board', 'find', '--scope', 'lib/home')
        self.assertIn('深色', home)
        self.assertNotIn('随系统', home)
        run(*args, '--text', '浅色', current=COORD)
        self.assertIn('冲突待核', run('board', 'summary'))
        self.assertIn(key, run('board', 'show', key))
        run('board', 'off')
        self.assertEqual(run('brief'), before)
        self.assertEqual(run('board', 'on').strip(), 'on 3')
        other = self.repo.parent / 'other'
        self.git('init', '-q', other)
        self.assertEqual(run('board', 'status', cwd=other).strip(), 'off')

    def test_board_lifecycle(self):
        run = self.call_cli
        run('board', 'on')
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        self.assertIn('board add', run('prompt', 'a'))
        self.assertIn('board', json.loads(run('claim', 'a', cwd=self.worker)))
        args = ['board', 'add', 'contract', '--scope', 'docs', '--task', 'a',
                '--topic', '标记接口', '--text', '参数调整', '--why', '配合章节联动']
        run(*args, current='two', error='原执行会话')
        run(*args, '--scope', 'other', error='超出任务范围')
        run(*args, cwd=self.worker)
        run(*args[:2], 'fact', *args[3:], '--file', 'docs', error='尚未验收')
        self.assertIn('未交付', run('board', 'find', '章节'))
        self.assertNotIn('标记', run('board', 'find', '启动动画'))
        self.assertIn('标记', run('watch', 'a'))
        self.revision('file')
        review = json.loads(run('review', 'a', 'checked'))
        self.assertIn('未交付', review['board'])
        self.git('merge', '--ff-only', '--quiet', 'codex/a')
        result = json.loads(run('done', 'a', 'verified', '--exempt', 'docs'))
        self.assertIn('历史', result['board'])
        self.assertNotIn('标记接口', result['board'])
        self.assertNotIn('标记接口', run('list'))
        row = dict(task='a', file='docs', topic='书架排序标记')
        run('board', 'import', data=json.dumps([row]), error='不能批量导入')
        key = json.loads(run('board', 'import', data=json.dumps([row]), current=COORD))[0]
        self.assertEqual([key], json.loads(run('board', 'import', data=json.dumps([row]), current=COORD)))
        self.assertEqual(run('board', 'find', '书架排序').count('标记'), 1)
        self.assertEqual(json.loads(run('board', 'show', key))['head'], review['head'])
        (self.repo/'docs').write_text('changed')
        self.assertIn('漂移待核', run('board', 'find', '标记'))
        run('board', 'import', data=json.dumps([row]), current=COORD, error='文件已变化')

    def test_board_parallel_and_cold(self):
        from concurrent.futures import ThreadPoolExecutor
        run = self.call_cli
        run('board', 'on')
        other = self.repo.parent/'child'
        self.git('worktree', 'add', '-qb', 'codex/b', other)
        for key, who, root in [('a', 'one', self.worker), ('b', 'child', other)]:
            run('plan', key, *self.plan, '--scope', 'docs')
            run('bind', key, who, root, mode='new-child')
            run('prompt', key)
            run('claim', key, cwd=root, current=who)
        def record(i):
            key, who, root = ('a', 'one', self.worker) if i%2 else ('b', 'child', other)
            return run('board', 'add', 'lesson', '--topic', '冷知识' if i==0 else '笔记',
                       '--text', str(i), '--why', '校验', '--scope', 'docs', '--task', key,
                       current=who, cwd=root).strip()
        with ThreadPoolExecutor(4) as pool:
            ids = list(pool.map(record, range(10)))
        self.assertEqual(len(set(ids)), 10)
        self.assertEqual(run('board', 'status').strip(), 'on 10')
        brief = run('board', 'summary', '--budget', '220').strip()
        self.assertLessEqual(len(brief), 220)
        self.assertLess(brief.count('经验'), 10)
        self.assertIn(ids[0], run('board', 'history'))
        self.assertIn(ids[0], run('board', 'find', '冷知识'))
        self.assertIn('未交付', run('board', 'show', 'live-b'))
        self.assertIn('live-b', run('board', 'find', '--task', 'a'))
        self.assertIn('未交付', run('board', 'find', '--task', 'a'))

    def test_board_failure_is_optional(self):
        run = self.call_cli
        run('board', 'off')  # Compare failures with a genuinely disabled board.
        original = run('brief')
        run('board', 'on')
        board = self.repo/'.git'/(PREFIX+'-board.sqlite3')
        with sqlite3.connect(board) as db:
            db.execute('BEGIN EXCLUSIVE')
            started = time.monotonic()
            self.assertEqual(run('brief'), original)
            self.assertLess(time.monotonic()-started, 2)
        board.write_bytes(b'invalid database')
        self.assertEqual(run('brief'), original)
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        self.assertNotIn('board add', self.claim('a'))
        run('board', 'off')
        self.assertEqual(run('board', 'status').strip(), 'off')

    def test_adopt_integrated_commits(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        first = self.finish_files('a', {'docs': 'one\n'})
        for value in ('two', 'three'):
            (self.worker/'docs').write_text(value)
            self.git('-C', self.worker, 'commit', '-qam', value)
        args = ['--scope', 'docs']
        run('sync', 'a', *args, error='不一致')
        (self.repo/'docs').write_text('three')
        (self.repo/'docs').chmod(0o755)
        run('sync', 'a', *args, error='不一致')
        (self.repo/'docs').chmod(0o644)
        before = run('list')
        self.assertEqual(json.loads(run('candidates', '--goal', 'sample', *args))[0]['reconcile']['paths'], ['docs'])
        self.assertEqual(before, run('list'))
        run('sync', 'a', *args, error='会话占用', mode='approval')
        task = json.loads(run('plan', 'b', *self.plan[2:], *args))
        self.assertEqual(task['synced'], ['docs'])
        self.assertNotEqual(task['base'], first['head'])
        self.claim('b')
        run('review', 'b', 'tested', error='无差异')

    def test_activate_integrated_head(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        first = self.finish_files('a', {'docs': 'original'})
        run('plan', 'b', '--after', 'a', '--follow', 'a', *self.plan[2:], '--scope', 'docs')
        self.revision('integrated')
        (self.repo/'docs').write_text('integrated')
        args = ['activate', 'b', '--base', first['head']]
        with (self.repo/'.git'/(PREFIX+'-delivery.lock')).open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            run(*args, error='等待锁释放')
        result = json.loads(run(*args))
        self.assertEqual(result['synced'], ['docs'])
        self.assertNotEqual(result['base'], first['head'])

    def test_reject_unowned_history(self):
        run = self.call_cli
        args = ['--scope', 'docs']
        run('plan', 'a', *self.plan, *args)
        run('bind', 'a', 'one', self.worker)
        self.finish_files('a', {'docs': 'one'})
        for root in (self.repo, self.worker):
            (root/'other').write_text('outside')
        self.git('-C', self.worker, 'add', 'other')
        self.git('-C', self.worker, 'commit', '-qm', 'outside')
        run('sync', 'a', *args, error='超出绑定范围')
        (self.repo/'docs').write_text('side')
        self.git('commit', '-qam', 'side')
        main = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=self.repo, text=True).strip()
        self.git('-C', self.worker, 'merge', '--no-ff', '-qm', 'join', main)
        run('sync', 'a', *args, error='非线性提交')
        self.assertEqual((self.worker/'other').read_text(), 'outside')

    def test_cancel_chain(self):
        run = self.call_cli
        args = ['--scope', 'docs']
        run('plan', 'a', *self.plan, *args)
        run('bind', 'a', 'one', self.worker)
        first = self.finish_files('a', {'docs': 'one\n'})
        run('plan', 'b', '--follow', 'a', *self.plan[2:], *args)
        self.claim('b')
        (self.worker/'docs').write_text('two')
        self.git('-C', self.worker, 'commit', '-qam', 'intermediate')
        run('review', 'b', 'tested')
        run('cancel', 'b', 'replaced')
        (self.repo/'docs').write_text('two')
        run('sync', 'a', *args, error='缺少连续验收')
        child = self.repo.parent/'child'
        self.git('worktree', 'add', '-qb', 'codex/c', child, 'codex/a')
        run('plan', 'c', '--base', 'codex/a', *self.plan[2:], *args)
        run('bind', 'c', 'child', child, mode='new-child')
        run('prompt', 'c')
        run('claim', 'c', cwd=child, current='child')
        (child/'docs').write_text('final')
        self.git('-C', child, 'commit', '-qam', 'replacement')
        run('review', 'c', 'tested', current='child')
        (self.repo/'docs').write_text('final')
        run('done', 'c', 'verified', '--exempt', 'docs', current='child')
        run('sync', 'a', '--scope', 'other', mode='interrupt-sync', error='interrupt')
        result = json.loads(run('sync', 'a', '--scope', 'other'))
        self.assertEqual(result['base'], result['evidence']['recovered'])
        self.assertEqual(result['evidence']['chains'], {'docs': ['c']})
        self.assertEqual((self.worker/'docs').read_text(), 'final')
        self.assertEqual(json.loads(run('sync', 'a', *args))['paths'], [])
        with sqlite3.connect(self.ledger) as db:
            records = {k: json.loads(v) for k, v in db.execute('SELECT id,data FROM events ORDER BY rowid')}
        self.assertEqual(records['b']['state'], 'cancel')
        self.assertEqual(records['a']['head'], first['head'])
        self.assertEqual(records['a']['event_id'], first['event_id'])

    def test_sync_race(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        self.finish_files('a', {'docs': 'one\n'})
        (self.repo/'docs').write_text('two\n')
        self.git('commit', '-qam', 'second')
        run('sync', 'a', '--scope', 'docs', mode='race', error='内容已变化')
        self.assertEqual((self.worker/'docs').read_text(), 'one\n')
        self.assertEqual((self.repo/'docs').read_text(), 'concurrent')

    def test_auto_sync(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        first = self.finish_files('a', {'docs': 'one\n'}, merge=False)
        child = self.repo.parent / 'child'
        self.git('worktree', 'add', '-qb', 'codex/b', child, first['head'])
        run('plan', 'b', '--base', first['head'], *self.plan[2:], '--scope', 'docs')
        run('bind', 'b', 'child', child, mode='new-child')
        run('prompt', 'b')
        run('claim', 'b', cwd=child, current='child')
        (child / 'docs').write_text('two\n')
        self.git('-C', child, 'commit', '-qam', 'second')
        run('review', 'b', 'tested', current='child')
        (self.repo / 'docs').write_text('two\n')
        run('done', 'b', 'verified', '--exempt', 'docs', current='child')
        args = ['plan', 'c', '--follow', 'a', *self.plan[2:], '--scope', 'docs', '--send', '--desktop']
        (self.repo / 'docs').write_text('unowned')
        run(*args, '--reason', 'manual', error='同步冲突', mode='unloaded', data=self.packet())
        self.assertEqual((self.worker / 'docs').read_text(), 'one\n')
        (self.repo / 'docs').write_text('two\n')
        before = subprocess.check_output(['git', 'status', '--porcelain'], cwd=self.repo)
        self.assertIn(b'?? docs', before)
        result = json.loads(run(*args, '--reason', '选择原作者', mode='unloaded', data=self.packet()))
        self.assertEqual(result['delivery'], 'prepared')
        self.assertNotEqual(result['base'], first['head'])
        self.assertEqual((self.worker / 'docs').read_text(), 'two\n')
        self.assertEqual(before, subprocess.check_output(['git', 'status', '--porcelain'], cwd=self.repo))
        run('claim', 'c', cwd=self.worker)
        (self.worker / 'docs').write_text('three\n')
        self.git('-C', self.worker, 'commit', '-qam', 'third')
        review = json.loads(run('review', 'c', 'ok'))
        self.assertEqual(review['base'], result['base'])
        self.assertEqual(subprocess.check_output(['git', 'show', review['base'] + ':docs'], cwd=self.repo), b'two\n')

    def test_sync(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        original = self.finish_files('a', {'docs': 'one\n'})
        (self.repo / 'docs').write_text('two\n')
        (self.repo / 'extra.md').write_text('main\n')
        self.git('add', 'docs', 'extra.md')
        self.git('commit', '-qm', 'accepted main snapshot')
        (self.repo / 'local').write_text('untouched')
        args = ['--scope', 'docs', 'extra.md']
        before = run('list')
        lookup = json.loads(run('candidates', '--goal', 'sample', *args))
        self.assertEqual(lookup[0]['decision'], '同步后复用')
        self.assertEqual(before, run('list'))
        self.assertEqual((self.worker / 'docs').read_text(), 'one\n')
        (self.worker / 'docs').write_text('mine')
        run('sync', 'a', *args, error='干净')
        self.assertEqual((self.worker / 'docs').read_text(), 'mine')
        (self.worker / 'docs').write_text('one\n')
        run('sync', 'a', *args, current='one', error='总指挥')
        sync = json.loads(run('sync', 'a', *args))
        self.assertNotEqual(sync['base'], original['head'])
        self.assertFalse((self.worker / 'local').exists())
        self.assertEqual((self.worker / 'extra.md').read_text(), 'main\n')
        self.assertEqual((self.repo / 'docs').read_text(), 'two\n')
        self.git('diff', '--cached', '--exit-code')
        task = json.loads(run('plan', 'b', '--follow', 'a', *self.plan[2:], *args))
        self.assertEqual(task['base'], sync['base'])
        run('sync', 'a', *args, error='占用')
        self.claim('b')
        (self.worker / 'docs').write_text('three\n')
        self.git('-C', self.worker, 'commit', '-qam', 'new')
        review = json.loads(run('review', 'b', 'ok'))
        self.assertEqual(review['paths'], ['docs'])

    def test_sync_conflict(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        self.finish_files('a', {'docs': 'one\n'}, merge=False)
        (self.repo / 'docs').write_text('unrelated\n')
        run('sync', 'a', '--scope', 'docs', error='冲突')
        self.assertEqual((self.worker / 'docs').read_text(), 'one\n')
        self.assertEqual((self.repo / 'docs').read_text(), 'unrelated\n')

    def test_history_match(self):
        run = self.call_cli
        goal = '星轨采样'
        path = 'tools/stellar_track.py'
        run('plan', 'a', '--base', 'HEAD', '--goal', goal, '--accept', 'ok', '--scope', 'tools')
        run('bind', 'a', 'one', self.worker)
        self.finish_files('a', {path: 'one\n'})
        for key in 'bcde':
            run('plan', key, '--follow', 'a', *self.plan[2:], '--scope', 'docs', '--reason', '指定')
            last = self.finish_files(key, {'docs': key + '\n'})
        query = ['--goal', '调整星轨采样', '--scope', 'tools/test_stellar_track.py']
        candidate = json.loads(run('candidates', *query))[0]
        self.assertEqual((candidate['decision'], candidate['matched'], candidate['id']), ('优先复用', 'a', 'e'))
        self.assertIn('stellar_track', candidate['modules'])
        run('plan', 'busy', *self.plan, '--readonly')
        waiting = json.loads(run('plan', 'next', '--reuse', 'a', '--after', 'busy', '--accept', 'ok', *query))
        self.assertEqual(waiting['state'], 'waiting')
        run('bind', 'busy', 'two', self.repo.parent/'missing', error='不存在')
        extra = self.repo.parent/'extra'
        self.git('worktree','add','-qb','codex/busy',extra)
        run('bind', 'busy','two',extra)
        run('prompt','busy')
        run('claim','busy',cwd=extra,current='two')
        run('review','busy','ok',current='two')
        run('done','busy','ok',current='two')
        task = json.loads(run('activate', 'next', '--base', last['head']))
        self.assertEqual((task['reuse'], task['base']), ('e', last['head']))

    def test_equal_candidates(self):
        run = self.call_cli
        args = ['--goal', '星轨采样', '--scope', 'tools/orbit.py']
        run('plan', 'a', '--base', 'HEAD', '--accept', 'ok', *args)
        run('bind', 'a', 'one', self.worker)
        first = self.finish_files('a', {'tools/orbit.py': 'first'})
        other = self.repo.parent / 'other'
        self.git('worktree', 'add', '-qb', 'codex/z', other)
        with sqlite3.connect(self.ledger) as db:
            twin = dict(first, id='z', directory=str(other.resolve()), thread='two', branch='codex/z')
            db.execute('INSERT INTO events(id,data) VALUES (?,?)', ('z', json.dumps(twin)))
        choices = json.loads(run('candidates', *args))
        self.assertEqual(len(choices), 2)
        self.assertTrue(all(t['decision'] == '人工核对' for t in choices))
        run('plan', 'b', '--follow', 'a', '--accept', 'ok', *args, error='同分')
        run('plan', 'b', '--follow', 'a', '--accept', 'ok', *args, '--reason', '指定作者')

    def test_generic_match(self):
        run = self.call_cli
        run('plan', 'a', '--base', 'HEAD', '--goal', '优化星轨记录', '--accept', 'ok', '--scope', 'tools', 'README.md')
        run('bind', 'a', 'one', self.worker)
        self.finish_files('a', {'tools/orbit.py': 'one\n', 'README.md': 'one\n'})
        query = ['--goal', '优化岩层记录', '--scope', 'tools/strata.py', 'README.md']
        self.assertEqual(json.loads(run('candidates', *query)), [])
        noise = ['--goal', '岩层剖面', '--scope', 'tools/orbit.py']
        self.assertEqual(json.loads(run('candidates', *noise))[0]['decision'], '人工核对')
        run('plan', 'noise', '--reuse', 'a', '--accept', 'ok', *noise, error='复用理由')
        self.assertEqual(json.loads(run('candidates', '--goal', '星轨', '--scope', 'tools/new.py')), [])
        ambiguous = ['--goal', '优化星轨记录', '--scope', 'tools/strata.py']
        self.assertEqual(json.loads(run('candidates', *ambiguous))[0]['decision'], '人工核对')
        run('plan', 'b', '--follow', 'a', '--accept', 'ok', *ambiguous, error='复用理由')

    def test_route(self):
        run = self.call_cli
        self.queued()
        result = json.loads(run('candidates', '--goal', 'sample', '--scope', 'docs'))
        self.assertEqual(result[0]['id'], 'a')
        self.assertEqual(result[0]['decision'], '优先复用')
        self.assertEqual(json.loads(run('candidates', '--goal', '全新天气周报', '--scope',
                                       'lib/weather.py', 'README.md')), [])
        run('plan', 'x', '--reuse', 'a', *self.plan[2:], '--scope', 'lib/new.py', error='复用理由')
        result = run('plan', 'x', '--reuse', 'a', *self.plan[2:], '--scope', 'lib/new.py',
                     '--reason', '用户指定原作者')
        self.assertEqual(json.loads(result)['state'], 'running')

    def test_withdrawn_late_receipt_replay(self):
        from agent_dispatch import cli, desktop
        run = self.call_cli
        run('plan', 'a', *self.plan, '--readonly')
        first = json.loads(run('bind', 'a', 'one', self.worker, '--send', '--desktop',
                               mode='unloaded', data=self.packet()))
        run('withdraw', 'a', 'no execution', current=COORD)
        late = ('receipt', 'a', first['token'])
        for _ in range(2):
            run(*late, data=self.reply(turnId='disputed'), error='任务不在执行中')
        run('claim', 'a', cwd=self.worker, error='禁止重复')
        run('plan', 'b', *self.plan, '--readonly')
        second = json.loads(run('bind', 'b', 'one', self.worker, '--send', '--desktop',
                                mode='next-turn', data=self.packet()))
        result = json.loads(run('receipt', 'b', second['token'], data=self.reply(turnId='disputed')))
        self.assertEqual(result['delivery'], 'uncertain')
        with sqlite3.connect(self.ledger) as db:
            original = cli.latest_tasks(db)['a']
        self.assertEqual(original['state'], 'cancel')
        self.assertNotIn('native_result', original)
        self.assertEqual(original['native_seen'], [desktop.turn_fingerprint('disputed')])
        run('claim', 'b', cwd=self.worker)

    def test_withdraw(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        run('prompt', 'a')
        run('withdraw', 'a', '已核对未启动', current=COORD)
        run('claim', 'a', cwd=self.worker, error='禁止重复')

    def test_dependency_cancel(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('plan', 'b', *self.plan[2:], '--after', 'a', '--scope', 'docs')
        run('plan', 'c', *self.plan, '--scope', 'docs')
        run('cancel', 'a', 'stop', current=COORD)
        self.assertIn('c | planned', run('board'))

    def test_tools_exemption(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'tools')
        run('bind', 'a', 'one', self.worker)
        self.claim('a')
        (self.worker / 'tools').mkdir()
        (self.worker / 'tools/check.py').write_text('pass\n')
        self.git('-C', self.worker, 'add', 'tools/check.py')
        self.git('-C', self.worker, 'commit', '-qm', 'tool')
        run('review', 'a', 'checked')
        run('done', 'a', 'skip', '--exempt', 'tools', error='未完整整合')
        self.git('merge', '--ff-only', '--quiet', 'codex/a')
        run('done', 'a', 'skip', '--exempt', 'design', error='豁免类型')
        result = run('deliver', '--resume', 'a', sys.executable, SCRIPT, 'done', 'a', 'verified', '--exempt', 'tools')
        self.assertEqual(json.loads(result)['exempt'], 'tools')
        self.assertEqual(run('unread'), '')

    def test_checkpoint(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'lib')
        run('bind', 'a', 'one', self.worker)
        self.claim('a')
        point = ['checkpoint', 'a', 'invalid', 'integrated', 'run tests']
        run(*point, error='仅验收中')
        (self.worker / 'lib').write_text('ok\n')
        self.git('-C', self.worker, 'add', 'lib')
        self.git('-C', self.worker, 'commit', '-qm', 'change')
        review = json.loads(run('review', 'a', 'checked'))
        point[2] = review['review_token']
        saved = json.loads(run(*point))
        self.assertEqual(saved['state'], 'review')
        self.assertEqual(run('unread'), '')
        self.assertIn('integrated | 下一步 | run tests', run('brief'))
        recovered = json.loads(run('watch', 'a').splitlines()[0])
        self.assertEqual(recovered['checkpoint'], saved['checkpoint'])
        self.assertEqual(recovered['review_token'], saved['review_token'])
        run(*point, error='令牌过期')
        point[2] = saved['review_token']
        run('resume', 'a', 'recheck')
        run(*point, error='仅验收中')
        again = json.loads(run('review', 'a', 'rechecked'))
        self.assertEqual(again['head'], review['head'])
        self.assertNotIn('checkpoint', again)
        self.assertNotIn('integrated', run('brief') + run('watch', 'a'))
        run(*point, error='令牌过期')
        point[2] = again['review_token']
        self.git('-C', self.worker, 'commit', '--allow-empty', '-qm', 'changed HEAD')
        run(*point, error='验收对象变化')
        self.assertEqual(run('unread'), '')

    def test_delivery(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        planned = run('prompt', 'a')
        self.assertIn('等待', planned)
        if REMINDER:
            self.assertNotIn(REMINDER, planned)
        queued = json.loads(run('plan', 'b', *self.plan, '--scope', 'Docs/a'))
        self.assertNotIn('behind', queued)
        self.assertEqual(queued['state'], 'planned')
        run('bind', 'a', 'one', self.repo, error='主目录')
        run('bind', 'a', 'one', self.worker)
        prompt = self.claim('a')
        if REMINDER:
            self.assertIn(REMINDER, prompt)
        run('done', 'a', 'skip', error='状态不符')
        run('blocked', 'a', 'dependency')
        run('resume', 'a', 'ready')
        (self.worker / 'docs').mkdir()
        (self.worker / 'docs/a').write_text('ok\n')
        self.git('-C', self.worker, 'add', 'docs/a')
        self.git('-C', self.worker, 'commit', '-qm', 'change')
        review = json.loads(run('review', 'a', 'checked'))
        self.assertIn(review['head'], run('watch', 'a'))
        self.git('merge', '--ff-only', '--quiet', 'codex/a')
        self.assertEqual((self.repo / 'docs/a').read_text(), 'ok\n')
        self.assertEqual(json.loads(run('done', 'a', 'verified', '--exempt', 'docs'))['ready'], [])
        self.assertIn('b | planned', run('board'))
        run('watch', 'a', error='已绑定')
        self.assertIn('"state": "done"', run('list'))

        self.assertIn('a | sample | one | ' + str(self.worker.resolve()) + ' | codex/a', run('brief'))

    def test_reuse(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker, current='one', error='当前会话')
        run('bind', 'a', 'one', self.worker, current=COORD)
        self.claim('a')
        follow = ['plan', 'b', '--reuse', 'a', *self.plan[2:], '--scope', 'docs']
        self.assertEqual(json.loads(run(*follow))['route'], 'fork')
        run('cancel','b','stop',current=COORD)
        follow[1]='b2'
        for key in ('a', 'b2'):
            (self.worker / 'docs').write_text(key + '\n')
            self.git('-C', self.worker, 'add', 'docs')
            self.git('-C', self.worker, 'commit', '-qm', key)
            run('review', key, 'checked')
            self.git('merge', '--ff-only', '--quiet', 'codex/a')
            previous = json.loads(run('done', key, 'verified', '--exempt', 'docs'))
            if key == 'a':
                run(*follow, current='one', error='当前会话')
                run('plan', 'busy', *self.plan, '--scope', 'Docs/file')
                (self.worker / 'docs').write_text('dirty')
                run(*follow, error='干净')
                (self.worker / 'docs').write_text('a\n')
                result = json.loads(run(*follow))
                self.assertIn('使用分支 codex/a', self.claim('b2'))
                queued = run('plan', 'other', '--reuse', 'a', *self.plan[2:], '--scope', 'other',
                             '--reason', '指定作者')
                self.assertEqual(json.loads(queued)['route'], 'fork')
                run('cancel', 'other', 'withdrawn', current=COORD)
            else:
                result = json.loads(run('plan', 'c', '--reuse', 'a', *self.plan[2:], '--scope', 'docs'))
                self.assertEqual(result['reuse'], 'b2')
            self.assertEqual(result['base'], previous['head'])
            self.assertEqual(result['branch'], 'codex/a')
            self.assertEqual(result['state'], 'running')
            self.assertEqual(result['thread'], 'one')
            self.assertEqual(result['directory'], str(self.worker.resolve()))

    def test_queued_reuse_follows_delivery_not_ack(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('bind', 'a', 'one', self.worker)
        reuse = ['--reuse', 'a', *self.plan[2:], '--scope', 'docs']
        for key in ('a', 'b'):
            if key == 'b':
                run('plan', 'b', *reuse)
                self.assertEqual(self.legacy_queue('c', 'a', ['b'], False)['state'], 'waiting')
            self.claim(key)
            (self.worker / 'docs').write_text(key + '\n')
            self.git('-C', self.worker, 'add', 'docs')
            self.git('-C', self.worker, 'commit', '-qm', key)
            run('review', key, 'checked')
            self.git('merge', '--ff-only', '--quiet', 'codex/a')
            done = json.loads(run('done', key, 'verified', '--exempt', 'docs'))
            if key == 'a':
                first = done
        self.assertEqual(done['ready'], ['c'])
        run('ack', str(first['event_id']))
        self.assertIn('b | sample | one', run('brief'))
        self.assertEqual(run('unread'), '')
        run('activate', 'c', '--base', first['head'], error='基线未包含')
        activated = json.loads(run('activate', 'c', '--base', done['head']))
        self.assertEqual((activated['state'], activated['reuse'], activated['thread']), ('running', 'b', 'one'))
        self.legacy_queue('d','a',['c'],False)
        run('cancel', 'c', 'withdrawn')
        self.git('-C', self.worker, 'commit', '--allow-empty', '-qm', 'unreviewed')
        run('activate', 'd', '--base', 'codex/a', error='续派基线不匹配')
        run('activate', 'd', '--base', done['head'], error='基线一致')

    def test_fifo(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'lib/a')
        run('plan', 'b', *self.plan, '--scope', 'Lib')
        run('plan', 'c', *self.plan, '--scope', 'lib/c')
        self.assertEqual(json.loads(run('plan', 'd', *self.plan, '--scope', 'library'))['state'], 'planned')
        self.assertEqual(json.loads(run('cancel', 'a', 'withdrawn', current=COORD))['ready'], [])
        for key in ('b','c'):
            self.assertIn(key + ' | planned', run('board'))
        self.assertIn('查已建会话', run('brief'))

    def test_unread(self):
        run = self.call_cli
        with sqlite3.connect(self.ledger) as db:
            db.execute('CREATE TABLE IF NOT EXISTS events (id TEXT, data TEXT, at TEXT DEFAULT CURRENT_TIMESTAMP)')
            db.execute('INSERT INTO events(id,data) VALUES (?,?)',
                       ('old', json.dumps(dict(id='old', state='done', scope=[], done='old'))))
        self.assertEqual(run('unread'), '')
        self.assertNotIn('未读完成', run('brief'))
        ids = []
        for key in ('a', 'b'):
            run('plan', key, *self.plan, '--readonly')
            run('bind', key, 'one', self.worker)
            self.claim(key)
            self.assertIn('核实指令送达', run('brief'))
            run('review', key, 'checked')
            self.assertIn('整合结果', run('brief'))
            delivered = json.loads(run('done', key, 'verified'))
            self.assertEqual(run('unread').count('event_id'), len(ids))
            # Simulate pre-owner deliveries so outstanding historical notifications survive.
            delivered.pop('acked')
            delivered.pop('ready')
            with sqlite3.connect(self.ledger) as db:
                db.execute('INSERT INTO events(id,data) VALUES (?,?)', (key, json.dumps(delivered)))
            ids.append(str(delivered['event_id']))
        self.assertEqual(len(run('unread').splitlines()), 2)
        run('ack', '1', error='未知完成事件')
        run('ack', ids[1])
        run('ack', ids[1])
        self.assertIn('未读完成 | ' + ids[0], run('brief'))
        self.assertEqual(json.loads(run('unread'))['id'], 'a')
        run('ack', ids[0])
        self.assertEqual(run('unread'), '')

    def test_scope(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'lib')
        run('bind', 'a', 'one', self.worker)
        readonly = json.loads(run('plan', 'b', *self.plan, '--readonly'))
        self.assertNotIn('environment', readonly)
        self.assertIn('只读核查', run('prompt','b'))
        run('bind', 'b', 'two', self.worker, error='已占用')
        self.claim('a')
        (self.worker / 'outside').write_text('unexpected')
        run('review', 'a', 'checked', error='超出任务范围')

    def test_queue(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'docs')
        run('plan', 'b', *self.plan[2:], '--after', 'a', '--scope', 'docs')
        run('prompt', 'b', error='不可派发')
        run('activate', 'b', '--base', 'HEAD', error='依赖未完成')
        run('plan', 'c', *self.plan, '--scope', 'other')
        run('bind', 'a', 'one', self.worker)
        self.claim('a')
        (self.worker / 'docs').write_text('ok\n')
        self.git('-C', self.worker, 'add', 'docs')
        self.git('-C', self.worker, 'commit', '-qm', 'change')
        run('review', 'a', 'checked')
        self.git('merge', '--ff-only', '--quiet', 'codex/a')
        run('done', 'a', 'verified', '--exempt', 'docs')
        self.assertIn('可选基线', run('board'))
        run('activate', 'b', '--base', 'HEAD^', error='基线未包含')
        run('activate', 'b', '--base', 'HEAD')
        self.assertIn('b | planned', run('board'))

    def test_cancelled_dependency(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--readonly')
        run('plan', 'b', *self.plan[2:], '--after', 'a', '--readonly')
        run('cancel', 'a', 'withdrawn', current=COORD)
        self.assertIn('a=cancel', run('board'))
        run('activate', 'b', '--base', 'HEAD', error='依赖未完成')


class StandaloneTest(DispatchContract, unittest.TestCase):
    def test_plain_source_delivery(self):
        run = self.call_cli
        run('plan', 'a', *self.plan, '--scope', 'src')
        run('bind', 'a', 'one', self.worker)
        self.assertIn(str(SCRIPT), self.claim('a'))
        (self.worker / 'src').mkdir()
        (self.worker / 'src/main.py').write_text('pass\n')
        self.git('-C', self.worker, 'add', 'src')
        self.git('-C', self.worker, 'commit', '-qm', 'source')
        run('review', 'a', 'verified')
        run('done', 'a', 'skip', error='未完整整合')
        self.git('merge', '--ff-only', '--quiet', 'codex/a')
        self.assertEqual(json.loads(run('done', 'a', 'verified'))['state'], 'done')


if __name__ == '__main__':
    unittest.main()
