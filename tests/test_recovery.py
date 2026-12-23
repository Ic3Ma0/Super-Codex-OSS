"""Disposable project adapter. No device access, external model, or live ledger."""
import unittest
from unittest.mock import patch
import test_dispatch as contract

ADAPTER = """
from agent_dispatch.cli import main
from agent_dispatch.policy import Policy
from pathlib import Path
import sys, types, hashlib
def fingerprint(task):
    return hashlib.sha256(b''.join(p.read_bytes() for p in sorted(Path('lib').glob('*')))).hexdigest()
def verify(task, common, run):
    for shot in task['simulators']['captures'].values():
        if Path(shot['path']).read_bytes()!=b'fixture':
            raise ValueError('invalid capture')
sys.modules['simulator_delivery']=types.SimpleNamespace(INPUTS={'lib'},fingerprint=fingerprint,verify=verify)
class Adapter(Policy):
    prefix='mobile'
    env='MOBILE'
    receipt='simulators'
    command='simulate'
    @staticmethod
    def options(cmd):
        Policy.options(cmd)
        cmd.add_argument('--viewed',action='store_true')
        cmd.add_argument('--simulators')
    @staticmethod
    def collect(task, common):
        folder=common/'mobile-simulators'
        folder.mkdir()
        (folder/'latest').write_text('fixture')
        captures={}
        for device in ('ios','android','tablet'):
            shot=folder/device
            shot.write_bytes(b'fixture')
            captures[device]=dict(path=str(shot))
        return dict(run='fixture',source=fingerprint(task),captures=captures)
    @classmethod
    def verify(cls,t,a,common,integration,require):
        Policy.verify(t,a,common,integration,require)
        require(a.viewed and a.simulators==t['simulators']['run'],'missing')
        verify(t,common,a.simulators)
        t['viewed']=True
main(Adapter)
"""

class EvidenceReplay(unittest.TestCase):
    def test_shared_build(self):
        with patch.multiple(contract, PREFIX='mobile', FAKE=contract.FAKE.replace(
                'runpy.run_path(sys.argv[0],run_name=\'__main__\')', ADAPTER)):
            case=contract.StandaloneTest('test_shared_build')
            self.addCleanup(case.doCleanups)
            case.setUp()
            case.simulate=lambda:case.call_cli('simulate','a')
            case.test_shared_build()


class Coordination(unittest.TestCase):
    def test_two_assertions_three_tasks(self):
        self.coordinated_repair(False)

    def test_coordinator_preauthorized_rechecks(self):
        self.coordinated_repair(True)

    def test_recheck_skips_user_decisions_and_releases_writer(self):
        self.coordinated_repair(True, suspended=True)

    def coordinated_repair(self, automatic, suspended=False):
        import json
        fake = contract.FAKE.replace("if method == 'thread/read' and params", """
        if method == 'thread/read' and params['threadId'] in ('third','repair'):
            return dict(thread=dict(id=params['threadId'],cwd=str(root.parent/params['threadId']),
                originator='Codex Desktop',status=dict(type='idle'),createdAt=int(now),
                ephemeral=False,canAcceptDirectInput=True))
        if method == 'thread/read' and params""")
        if suspended:
            fake=fake.replace("        assert method == 'turn/start'", """
        if (root.parent/'check-lock').exists():
            import sqlite3
            with sqlite3.connect(root/'.git/agent-dispatch.sqlite3',timeout=0) as nested:
                nested.execute('begin immediate')
                nested.rollback()
            with (root.parent/'free').open('a') as f: print(params['threadId'],file=f)
        assert method == 'turn/start'""")
        with patch.object(contract,'FAKE',fake):
            case=contract.StandaloneTest('test_shared_build')
            self.addCleanup(case.doCleanups)
            case.setUp()
            run=case.call_cli
            def boss(*args,**kwargs):
                return run(*args,current=contract.COORD,**kwargs)
            def report(n=0):
                return json.loads(boss('inspection','--since',str(n)))
            files=['test/shelf_recommendation_card_test.dart','test/today_test.dart']
            failures='tests: '+' '.join(n+'::old_label' for n in files)
            (case.repo/'test').mkdir()
            for name in files:
                (case.repo/name).write_text("expect(find.text('old'), findsOneWidget);")
            case.git('add','test')
            case.git('commit','-qm','two old assertions')
            import subprocess
            head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=case.repo,text=True).strip()
            case.git('-C',case.worker,'merge','-q','--ff-only',head)
            threads=['one','child','third','repair']
            for i,(key,who) in enumerate(zip('abcf',threads)):
                root=case.worker if not i else case.repo.parent/who
                if i:
                    case.git('worktree','add','-qb','codex/'+key,root)
                    case.worker_log(who,who,0)
                scope=files if i==3 else ['lib/'+['shelf_recommendation_card','today','progress'][i]+'.dart']
                plan=run('plan',key,*case.plan,'--scope',*scope,*(['--repair-for','a','b','c'] if i==3 else []),
                         *(['--auto-recheck'] if i==3 and automatic else []))
                if i==0:
                    self.assertIn(files[0],json.loads(plan)['request']['prompt'])
                if i==3:
                    first=report()
                    self.assertEqual(sorted(first['failures'].values()),[['a','b','c']]*2)
                    initial=first['cursor']
                    self.assertEqual(report(initial)['tasks'][0]['change'],'known')
                    run('coordinate','f','a','b','c',error='总指挥')
                    boss('coordinate','f','a','b','c')
                    boss('coordinate','f','a','b','c')
                    run('plan','dupe',*case.plan,'--scope',*files,'--repair-for','a','b','c',error='已有公共修复')
                run('bind',key,who,root,mode='new-child')
                run('prompt',key,mode='new-child')
                run('claim',key,current=who,cwd=root)
                for path in scope:
                    (root/path).parent.mkdir(exist_ok=True)
                    (root/path).write_text("expect(find.text('new'), findsOneWidget);" if i==3 else "const label = 'new';")
                case.git('-C',root,'add','.')
                case.git('-C',root,'commit','-qm',key)
                run('review',key,'checked',current=who)
                run('deliver',key,current=who)
                if i!=3:
                    run('blocked',key,failures,*(['--needs-user','Choose?'] if suspended and key=='a' else []),current=who)
            run('done','f','checked',current='repair',error='regression')
            if suspended:
                (case.repo.parent/'check-lock').touch()
            done=json.loads(run('done','f','checked','--regression','all passed',current='repair',mode='new-child'))
            sent=case.repo.parent/'sent'
            if suspended:
                for outcome in (done['rechecks'], json.loads(boss('recheck','f','--send',mode='new-child'))):
                    self.assertNotEqual(outcome['a'],'sent')
                    self.assertEqual([outcome[k] for k in 'bc'],['sent','sent'])
                self.assertEqual(sorted(json.loads(x)['threadId'] for x in sent.read_text().splitlines()),threads[1:3])
                self.assertEqual(sorted((case.repo.parent/'free').read_text().splitlines()),threads[1:3])
                return
            parents = [row for row in report()['tasks'] if row['id'] in ('a','b','c')]
            self.assertEqual(len(parents), 3)
            for row in parents:
                self.assertEqual(row['repair_task'], 'f')
                self.assertEqual(row['stage'], 'rechecking' if automatic else 'awaiting_recheck')
            if automatic:
                self.assertEqual(done['rechecks'],dict.fromkeys('abc','sent'))
                self.assertTrue(sent.exists())
            else:
                self.assertEqual(json.loads(boss('recheck','f',mode='new-child')),dict.fromkeys('abc','ready'))
                self.assertFalse(sent.exists())
                boss('recheck','f','--send',mode='busy')
                self.assertFalse(sent.exists())
            self.assertEqual(json.loads(boss('recheck','f','--send',mode='new-child')),dict.fromkeys('abc','sent'))
            boss('recheck','f','--send',mode='new-child')
            self.assertEqual(sorted(json.loads(x)['threadId'] for x in sent.read_text().splitlines()),sorted(threads[:3]))
            self.assertEqual(sum(t['state']=='blocked' for t in report()['tasks']),3)
            run('deliver','a')
            run('done','a','checked',error='regression')
            run('done','a','checked','--regression','all passed')
            item=next(t for t in report(initial)['tasks'] if t['id']=='a')
            self.assertEqual(item['change'],'resolved')


class Upgrade(unittest.TestCase):
    def test_failure_keeps_previous(self):
        import tempfile
        from pathlib import Path
        from agent_dispatch import runtime
        with tempfile.TemporaryDirectory() as tmp:
            dest=Path(tmp)/'new'/'boardsearch'
            with patch.object(runtime.index,'binary',return_value=dest), patch.object(
                    runtime.subprocess,'check_output',side_effect=OSError('compiler unavailable')) as build:
                self.assertEqual(runtime.status()['state'],'missing')
                build.assert_not_called()
                dest.parent.mkdir()
                dest.write_bytes(b'old')
                dest.chmod(0o755)
                with self.assertRaises(SystemExit):
                    runtime.upgrade()
                self.assertEqual(dest.read_bytes(),b'old')
                self.assertIn('compiler unavailable',runtime.status()['last_upgrade_error'])
                dest.with_suffix('.sha256').write_text('wrong')
                self.assertEqual(runtime.status()['state'],'invalid')
                with self.assertRaises(OSError):
                    runtime.index.executable()


class LegacyRepair(unittest.TestCase):
    def test_claimed_repair(self):
        import json
        import sqlite3
        import subprocess
        fake = contract.FAKE.replace("if method == 'thread/read' and params", """
        if method == 'thread/read' and params['threadId'] in ('third','repair'):
            return dict(thread=dict(id=params['threadId'],cwd=str(root.parent/params['threadId']),
                originator='Codex Desktop',status=dict(type='idle'),createdAt=int(now),
                ephemeral=False,canAcceptDirectInput=True))
        if method == 'thread/read' and params""")
        with patch.object(contract,'FAKE',fake):
            case=contract.StandaloneTest('test_shared_build')
            self.addCleanup(case.doCleanups)
            case.setUp()
            run=case.call_cli
            def boss(*args,**kwargs):
                return run(*args,current=contract.COORD,**kwargs)
            def task(key):
                with sqlite3.connect(case.ledger) as db:
                    return json.loads(db.execute('select data from events where id=? order by rowid desc limit 1',(key,)).fetchone()[0])
            tests=['test/shelf_recommendation_card_test.dart','test/today_test.dart']
            names=[tests[0]+'::single_line',tests[1]+'::swipe']
            deps=['lib/reader_home.dart','lib/bookmark_panel.dart','lib/chapter_picker.dart','lib/reader_page.dart']
            (case.repo/'test').mkdir()
            (case.repo/tests[0]).write_text('before')
            case.git('add','test')
            case.git('commit','-qm','tracked assertion')
            head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=case.repo,text=True).strip()
            case.git('-C',case.worker,'merge','-q','--ff-only',head)
            for key,who,paths in [('a','one',tests+deps[:1]),('b','child',deps[1:3]),('c','third',deps[3:])]:
                root=case.worker if who=='one' else case.repo.parent/who
                if who!='one':
                    case.git('worktree','add','-qb','codex/'+key,root)
                    case.worker_log(who,who,0)
                run('plan',key,*case.plan,'--scope',*paths)
                run('bind',key,who,root,mode='new-child')
                run('prompt',key,mode='new-child')
                run('claim',key,current=who,cwd=root)
                for name in paths:
                    (root/name).parent.mkdir(exist_ok=True)
                    (root/name).write_text('old assertion' if name in tests else 'verified '+name)
                case.git('-C',root,'add','.')
                case.git('-C',root,'commit','-qm',key)
                run('review',key,'checked',current=who)
                run('deliver',key,current=who)
                run('blocked',key,'two outdated assertions '+key,current=who)
            plan=json.loads(run('plan','fix',*case.plan[2:],'--scope',*tests,'--follow','a'))
            boss('resolve-fork','fix',plan['ticket'],'--failed','--reviewed-head',task('a')['head'][:7])
            permit=json.loads(boss('rollover','fix','--create'))
            token=permit['prompt'].split(' arrive fix ')[1].split('。')[0]
            root=case.repo.parent/'repair'
            case.git('worktree','add','-q','--detach',root,'HEAD')
            case.worker_log('repair','repair',0)
            run('arrive','fix',token,current='repair',cwd=root)
            run('bind','fix','repair',root,'--ticket',token)
            run('prompt','fix')
            run('claim','fix',current='repair',cwd=root)
            run('blocked','fix','missing dependencies',current='repair')
            before=task('fix')
            def regression():
                for name in deps:
                    if (root/name).read_text()!='verified '+name:
                        raise AssertionError(name)
                return [name for name in tests if (root/name).read_text()!='corrected assertion']
            with self.assertRaises(FileNotFoundError):
                regression()
            first=json.loads(boss('inspection'))
            self.assertFalse(first['failures'])
            boss('coordinate','fix','a','b','c',error='修复范围')
            for row in first['tasks']:
                key=row['id']
                if key=='fix':
                    continue
                record=['record-failures',key,'--event',str(row['event']),'--cases',*names,'--evidence','fixture report '+key]
                boss(*record,error='人工确认')
                boss(*record,'--tests-only','--event','0',error='阻塞事件变化')
                run(*record,'--tests-only',error='总指挥')
                boss(*record,'--tests-only')
                boss(*record,'--tests-only')
                self.assertEqual(task(key)['blocked'],'two outdated assertions '+key)
            report=json.loads(boss('inspection','--since',str(first['cursor'])))
            self.assertEqual(sorted(report['failures']),sorted(names))
            boss('coordinate','fix','a','b','c')
            preview=['repair-base','fix','--inputs','lib','test','--source','a','b','c']
            boss(*preview[:-1],error='依赖来源')
            data=json.loads(boss(*preview))
            self.assertEqual(sorted(data['files']),sorted(deps))
            apply=[*preview,'--apply',data['token']]
            boss(*apply,error='仅限绑定')
            run(*preview,'--apply','obsolete',current='repair',error='重新核对')
            (case.repo/deps[1]).write_text('unknown')
            run(*apply,current='repair',error='依赖来源')
            (case.repo/deps[1]).write_text('verified '+deps[1])
            (root/'scratch').write_text('keep')
            run(*apply,current='repair',error='干净')
            (root/'scratch').rename(root.parent/'held')
            run(*apply,current='repair',mode='interrupt-sync',error='interrupt')
            self.assertEqual(task('fix')['base'],before['base'])
            applied=subprocess.check_output(['git','rev-parse','HEAD'],cwd=root,text=True).strip()
            self.assertNotEqual(applied,before['base'])
            run(*apply,current='repair')
            self.assertEqual(task('fix')['base'],applied)
            run(*apply,current='repair')
            after=task('fix')
            for field in ('id','branch','directory','thread','scope','dispatch_id','delivery','state'):
                self.assertEqual(after[field],before[field])
            self.assertNotEqual(after['base'],before['base'])
            self.assertEqual(regression(),tests)
            run('resume','fix','baseline verified',current='repair')
            for name in tests:
                (root/name).write_text('corrected assertion')
            self.assertEqual(regression(),[])
            case.git('-C',root,'commit','-qam','repair')
            (case.repo/deps[2]).write_text('different')
            run('review','fix','verified',current='repair',error='依赖变化')
            (case.repo/deps[2]).write_text('verified '+deps[2])
            for name in deps:
                self.assertEqual((root/name).read_text(),'verified '+name)
            run('review','fix','isolated regression',current='repair')
            self.assertEqual(task('fix')['paths'],sorted(tests))
            run('deliver','fix',current='repair')
            run('done','fix','verified','--regression','fixture all passed',current='repair')
            self.assertEqual(json.loads(boss('recheck','fix',mode='new-child')),dict.fromkeys('abc','ready'))
            (case.repo/deps[0]).write_text('stale dependency')
            boss('recheck','fix',mode='new-child',error='依赖变化')
            self.assertFalse((case.repo.parent/'sent').exists())
