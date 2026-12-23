"""Cross-entry regression suite, invoked with a read-only adapter source."""
import json, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from baseline import CORE, call, sandbox, seed

sys.path.insert(0,str(CORE))
from agent_dispatch import board_index, cli, notifications, state_model as sm


class Contracts(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.repo=sandbox(self.root,mobile)
        self.db=seed(self.repo)
        self.addCleanup(self.db.close)

    def op(self, route, task, q='', action='blocked', *extra, fail=False):
        args=['12'] if action=='ack' else [task,'test',*extra]
        r=call(self.repo,route,action,*args,request=q)
        self.assertEqual(r.returncode!=0,fail,(r.stdout,r.stderr))
        return r.stdout

    def rows(self,key):
        return [json.loads(r[0]) for r in self.db.execute('select data from events where id=? order by rowid',(key,))]

    def test_R1(self):
        for k,route in zip('ab',('go','project')):
            for act in ('blocked','resume','blocked'):
                self.op(route,k,'',act)
            self.assertEqual([t['state'] for t in self.rows(k)],['running','blocked','running','blocked'])

    def test_repeated_block_changes_inspection(self):
        self.op('go','a','first')
        cursor=call(self.repo,'go','inspection')
        saved=json.loads(cursor.stdout)
        self.op('project','a','again','resume')
        self.op('go','a','second')
        out=call(self.repo,'go','inspection','--since',str(saved['cursor']),'--marker',saved['marker'])
        self.assertEqual(next(t for t in json.loads(out.stdout)['tasks'] if t['id']=='a')['change'],'new')
        out=call(self.repo,'go','inspection','--since',str(saved['cursor']),'--marker','stale')
        self.assertTrue(json.loads(out.stdout)['full_review'])
        adapter = call(self.repo,'project','inspection','--since',str(saved['cursor']),'--marker',saved['marker'])
        self.assertEqual(adapter.returncode,0,adapter.stderr)
        self.assertEqual(json.loads(adapter.stdout)['marker'],json.loads(out.stdout)['marker'])
        self.assertFalse(json.loads(adapter.stdout)['full_review'])

    def test_resource_wait(self):
        self.db.execute('begin immediate')
        result=call(self.repo,'go','blocked','a','test')
        self.assertNotEqual(result.returncode,0)
        self.assertIn('资源等待',result.stderr)
        self.db.rollback()
        self.assertEqual(len(self.rows('a')),1)

    def test_legacy_receipt(self):
        self.db.executescript("""create table request_receipts(request_id text primary key,result text not null);
            insert into request_receipts values('old','{"id":"a"}');""")
        self.op('go','a','old',fail=True)
        self.assertEqual(len(self.rows('a')),1)

    def test_R2(self):
        for a,b,left,right in [('a','b','project','go'),('c','d','go','project')]:
            with self.subTest(a=a):
                self.op(left,a,a)
                self.op(right,b,a,fail=True)
                self.assertEqual(len(self.rows(b)),1)

    def test_R3(self):
        self.op('go','e','q')
        with self.subTest('retry'):
            self.op('project','e','q')
            self.assertEqual(len(self.rows('e')),2)
        self.op('project','f','q','ack',fail=True)
        self.assertFalse(self.rows('f')[-1]['acked'])

    def test_R4(self):
        self.op('go','g','q')
        self.op('go','g','q','resume',fail=True)
        self.op('project','g','fresh','resume')
        self.assertEqual(self.rows('g')[-1]['state'],'running')

    def test_R5(self):
        self.op('project','a','q','blocked','--needs-user','choose')
        self.assertEqual(self.rows('a')[-1].get('needs_user'),'choose')

    def test_R5_retry(self):
        (self.root/'agent-notifications.enabled').touch()
        with patch.object(notifications,'post') as post:
            for i in (1,1,2,2):
                notifications.committed(self.root,'agent',dict(id='a',state='blocked',event_id=i),question='same')
            self.assertEqual(post.call_count,2)

    def test_R6(self):
        fake=self.root/'fake'
        fake.touch()
        with patch.object(board_index,'binary',return_value=fake),self.assertRaises(OSError):
            board_index.executable()

    def test_R7(self):
        t=dict(id='w',state='waiting',scope=['demo'],parallel=True,dependencies=[dict(id='x',kind='external',satisfied=False)])
        self.assertIn('x',sm.dependency_report(t,{'x':{'state':'done'}})['blocked_by'])
        self.assertIn('x',cli.waiting_note(t,{}))

    def test_R8(self):
        fields=[dict(id='x'+str(i),kind=k) for i,k in enumerate(sm.DEPENDENCY_KINDS)]
        old=dict(id='w',state='planned',route='fork',related='src',dependencies=fields,after=['a'])
        with patch.object(cli,'reserve_rotation'),patch.object(cli,'worker_count',return_value=2),patch.object(cli,'save'):
            self.assertEqual(cli.convert_rotation(None,old,{'src':{}}).get('dependencies'),fields)


if __name__=='__main__':
    mobile=Path(sys.argv.pop(1)).resolve()
    unittest.main()
