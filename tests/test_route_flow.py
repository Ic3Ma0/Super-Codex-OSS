"""Exercise the real route ledger, locks, worktrees and diffs with no desktop."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

from agent_dispatch import route_flow as flow, route_store as ledger, route_tree as tree


WORK = dict(status='ready', evidence='worker observation', checks='local assertion passed',
            scenarios='reopened page checked')
LOCK = dict(trigger='reopen', expected='same title', consequence='wrong title')


class RouteFlow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / 'project'
        self.root.mkdir()
        env = dict(PATH=os.environ['PATH'], HOME=str(self.home), TMPDIR=str(self.home),
                   CODEX_THREAD_ID=str(uuid.uuid4()))
        self.install(patch.dict(os.environ, env, clear=True))
        self.sent, self.created, self.reads = [], [], []
        self.reply, self.before_send, self.lose_start = None, None, False
        self.install(patch.object(flow.channel.desktop, 'connect', side_effect=AssertionError('real desktop')))
        for name in ('create', 'submit', 'read'):
            self.install(patch.object(flow.channel, name, getattr(self, name)))
        tree.git(self.root, 'init', '-q')
        self.commit('Welcome')
        self.task = dict(id='sample', goal='将欢迎标题改为松果手记', accept='标题正确\n其他内容不变',
                         base=tree.git(self.root, 'rev-parse', 'HEAD').strip(), scope=['title.txt'])
        common = self.root / '.git'
        with closing(sqlite3.connect(common / 'agent-dispatch.sqlite3')) as db, db:
            db.executescript('''
                CREATE TABLE events(id TEXT NOT NULL, data TEXT NOT NULL);
                CREATE TABLE coordinator(id INTEGER PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE request_receipts(request_id TEXT PRIMARY KEY, result TEXT NOT NULL);
            ''')
            db.execute('INSERT INTO coordinator VALUES(1,?)', (ledger.dump(dict(current=ledger.actor())),))
        self.store = ledger.Store(common, 'agent', lambda: 'fixture')

    def test_pin_change_before_commit_rolls_back_smart_write(self):
        revision = ['initial']
        def verify():
            ledger.check(revision == ['initial'], 'policy changed')
        self.store.write_guard = verify
        with self.assertRaisesRegex(ValueError, 'policy changed'):
            with self.store.connect(True) as db:
                db.execute("insert into events values('pending', '{}')")
                revision.append('frozen')
        with self.store.connect() as db:
            self.assertEqual(db.execute('select count(*) from events').fetchone(), (0,))

    def install(self, mock):
        mock.start()
        self.addCleanup(mock.stop)

    def commit(self, text):
        (self.root / 'title.txt').write_text(text + '\n')
        tree.git(self.root, 'add', 'title.txt')
        tree.git(self.root, '-c', 'user.name=Fixture', '-c', 'user.email=test@invalid',
                 'commit', '-q', '-m', 'fixture')

    def create(self, cwd, readonly):
        self.assertTrue(Path(cwd).resolve().is_relative_to(self.home / '.codex' / 'worktrees'))
        key = str(uuid.uuid4())
        self.created.append((key, readonly))
        return key

    def submit(self, thread, cwd, readonly, previous, nonce, prompt, schema, authorize):
        if self.before_send:
            self.before_send()
        authorize()
        turn = str(uuid.uuid4())
        self.sent.append(dict(thread=thread, cwd=cwd, readonly=readonly, previous=previous,
                              nonce=nonce, prompt=prompt, schema=schema, turn=turn))
        if self.lose_start:
            raise TimeoutError('reply lost after submission')
        return turn

    def read(self, thread, cwd, turn, nonce, readonly, **kwargs):
        msg = self.sent[-1]
        self.assertEqual((thread, cwd, nonce, readonly), (msg['thread'], msg['cwd'], msg['nonce'], msg['readonly']))
        self.assertIn(turn, (None, msg['turn']))
        self.reads.append(kwargs)
        if self.reply is not None:
            result, self.reply = self.reply, None
            return dict(turn=msg['turn'], result=result)

    def stored(self):
        with self.store.connect() as db:
            return ledger.record(db, self.task['id'])

    def event(self):
        with self.store.connect() as db:
            return ledger.latest(db, self.task['id'])

    def drive(self, r):
        return flow.drive(self.store, r, 0)

    def start(self, **fields):
        r, fresh = self.store.reserve(dict(self.task, **fields), 'request')
        self.assertTrue(fresh)
        return self.drive(r)

    def answer(self, r, step, result):
        self.assertEqual((r['phase'], r['step']), ('waiting', step))
        self.reply = result
        return self.drive(r)

    def change(self, r, text='松果手记', **fields):
        self.assertEqual(r['worker'], self.sent[-1]['thread'])
        root = Path(r['directory']).resolve()
        self.assertTrue(root.is_relative_to(self.home / '.codex' / 'worktrees'))
        data = (text + '\n').encode()
        (root / 'title.txt').write_bytes(data)
        receipt = dict(WORK, files=[dict(path='title.txt', sha256=hashlib.sha256(data).hexdigest(), mode='100644')])
        return self.answer(r, 'worker', dict(receipt, **fields))

    def review(self, r, status):
        first = self.sent[-1]
        self.assertTrue(first['readonly'])
        self.assertIsNone(first['previous'])
        self.assertNotIn(WORK['evidence'], first['prompt'])
        self.assertNotIn('diff --git', first['prompt'])
        original = json.loads(first['prompt'].rsplit('\n', 1)[1])
        self.assertEqual(original['baseline'], {'title.txt': 'Welcome\n'})
        r = self.answer(r, 'lock', LOCK)
        second = self.sent[-1]
        self.assertTrue(second['readonly'])
        self.assertEqual((second['thread'], second['previous']), (first['thread'], first['turn']))
        packet = json.loads(second['prompt'].rsplit('\n', 1)[1])
        self.assertEqual((packet['binding'], packet['counterexample']), (r['binding'], LOCK))
        self.assertIn('-Welcome', packet['diff'])
        checks = [dict(index=i, status=status, evidence='title at line 1') for i in ('1', '2')]
        verdict = dict(binding=r['binding'], checks=checks, quality='verified', experience='verified',
                       location='title.txt:1', steps='open page', severity='major',
                       retest='reopen', reason='title check')
        return self.answer(r, 'verdict', verdict)

    def test_refusal_twice_stops_and_keeps_original_worker(self):
        r = self.start(risk='high')
        for n in (1, 2):
            self.assertEqual(r['round'], n)
            r = self.review(self.change(r, 'attempt ' + str(n)), 'violation')
        self.assertEqual((r['phase'], r['round']), ('hold', 2))
        self.assertEqual(self.drive(r), r)
        self.assertEqual([m['readonly'] for m in self.sent], [False, True, True] * 2)
        self.assertEqual(self.sent[3]['previous'], self.sent[0]['turn'])
        self.assertEqual(len(set([r['worker'], *r['reviewers']])), 3)
        self.assertEqual(len(self.created), 3)
        self.assertNotIn('smart_proof', self.event())

    def test_diff_escalates_and_corrected_version_still_needs_review(self):
        r = self.change(self.start(), 'localStorage.clear()')
        first = r['binding']
        r = self.review(r, 'violation')
        r = self.change(r)
        self.assertNotEqual(r['binding'], first)
        self.assertTrue(r['decision']['requires_review'])
        r = self.review(r, 'verified')
        self.assertEqual(r['phase'], 'accepted')
        event = self.event()
        self.assertEqual((event['state'], event['head'], event['smart_proof']), ('review', r['head'], r['proof']))
        self.assertEqual(event['independent_review'], r['reviewers'][-1])
        self.assertEqual((self.root / 'title.txt').read_text(), 'Welcome\n')
        self.assertEqual(len(self.sent), len(self.reads))
        for msg, kwargs in zip(self.sent, self.reads):
            self.assertEqual(kwargs, dict(expected_prompt=ledger.digest(msg['prompt']),
                                          expected_previous=msg['previous'], expected_schema=msg['schema']))

    def test_lost_submit_reply_recovered_by_read_only(self):
        self.lose_start = True
        with self.assertRaises(TimeoutError):
            self.start()
        r = self.stored()
        self.assertEqual((r['phase'], r['turn']), ('waiting', None))
        self.assertEqual(self.drive(r), r)
        self.assertEqual(self.drive(r), r)
        result = self.change(r)
        self.assertEqual(result['phase'], 'accepted')
        self.assertEqual(result['worker_turn'], self.sent[0]['turn'])
        self.assertEqual((len(self.sent), len(self.created)), (1, 1))

    def test_revoke_before_channel_effect(self):
        self.before_send = lambda: self.store.revoke(self.task['id'])
        with self.assertRaises(ValueError):
            self.start()
        r = self.stored()
        self.assertEqual((r['phase'], self.event()['state']), ('revoked', 'blocked'))
        self.assertEqual(self.store.revoke(r['id']), r)
        self.assertEqual(self.drive(r), r)
        self.assertEqual(self.sent, [])

    def test_time_rollback_expiry_and_withdrawal(self):
        r, _ = self.store.reserve(self.task, 'clock')
        for stamp in (r['issued'] - 1, r['expires']):
            with patch.object(ledger, 'time', SimpleNamespace(time=lambda: stamp)), self.assertRaises(ValueError):
                self.drive(r)
        self.assertEqual(self.created, [])
        with patch.object(ledger, 'time', SimpleNamespace(time=lambda: r['expires'] + 1)):
            self.assertEqual(self.store.revoke(r['id'])['phase'], 'revoked')

    def test_repair_cannot_be_retrofitted_or_partially_approved(self):
        from agent_dispatch.smart import unchanged_contract
        for fields in (dict(needs_user='是否同意'), dict(risk='decision'),dict(risk='outside')):
            with self.assertRaises(ValueError):
                ledger.repair_allowed(dict(self.task,state='blocked',**fields))
        repair = dict(cases=['test/a.py::first','test/b.py::second'],targets={})
        task = dict(self.task, repair=repair, risk='high',scope=['test/a.py','test/b.py'])
        self.assertIn('test/b.py::second',str(flow.brief(dict(task=task))))
        flow.repair_scope(task,task['scope'])
        with self.assertRaises(ValueError):
            flow.repair_scope(task,['test/a.py'])
        with self.assertRaises(ValueError):
            unchanged_contract(self.task,dict(self.task,repair=repair))
        with self.assertRaises(ValueError):
            unchanged_contract(task,dict(task,risk='low'))

    def test_pending_user_choice_never_opens_a_thread(self):
        r = self.start(needs_user='请选择产品方向')
        self.assertEqual((r['phase'], self.created, self.sent), ('hold', [], []))

    def test_changed_bytes_cannot_use_an_old_worker_report(self):
        r = self.start()
        old = dict(path='title.txt', sha256=hashlib.sha256(b'Welcome\n').hexdigest(), mode='100644')
        with self.assertRaises(ValueError):
            self.change(r, files=[old])
        self.assertEqual(tree.git(r['directory'], 'rev-parse', 'HEAD').strip(), self.task['base'])
        self.assertNotIn('smart_proof', self.event())

    def test_read_only_work_has_no_modified_paths(self):
        r = self.start(scope=[])
        self.assertTrue(self.sent[-1]['readonly'])
        r = self.answer(r, 'worker', dict(WORK, files=[]))
        self.assertEqual((r['phase'], r['head'], r['paths']), ('accepted', self.task['base'], []))

    def test_scenario_mode_requires_distinct_scenarios(self):
        r = self.start(risk='scenario')
        for evidence in ('OK', WORK['scenarios'], '\n'.join([WORK['scenarios']] * 2)):
            with self.assertRaises(ValueError):
                self.change(r, scenarios=evidence)
            self.assertEqual(self.stored(), r)
        result = self.change(r, scenarios='open window and verify title\nreopen window and verify title')
        self.assertEqual((result['phase'], len(self.sent)), ('accepted', 1))

    def test_review_rejects_worker_as_reviewer_without_retry(self):
        r = self.start(risk='high')
        with patch.object(flow.channel, 'create', return_value=r['worker']), self.assertRaises(ValueError):
            self.change(r)
        with self.assertRaises(ValueError):
            self.drive(self.stored())
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn('smart_proof', self.event())

    def test_review_refuses_changed_worktree_after_request(self):
        r = self.change(self.start(risk='high'))
        path = Path(r['directory']) / 'title.txt'
        path.write_text('changed after request\n')
        with self.assertRaises(ValueError):
            self.answer(r, 'lock', LOCK)
        self.assertEqual(self.stored(), r)
        self.assertEqual(len(self.sent), 2)
        self.assertNotIn('smart_proof', self.event())

    def test_changed_coordinator_or_dependency_cannot_send(self):
        dep = dict(id='source', scope=[], state='done')
        with self.store.connect(True) as db:
            db.execute('INSERT INTO events VALUES(?,?)', ('source', ledger.dump(dep)))
        r, _ = self.store.reserve(dict(self.task, after=['source']), 'request')
        with patch.dict(os.environ, CODEX_THREAD_ID=str(uuid.uuid4())), self.assertRaises(ValueError):
            self.drive(r)
        with self.store.connect(True) as db:
            db.execute('INSERT INTO events VALUES(?,?)', ('source', ledger.dump(dict(dep, head='changed'))))
        with self.assertRaises(ValueError):
            self.drive(r)
        self.assertEqual(self.created, [])
        self.assertEqual(self.stored(), r)

    def test_base_and_uncommitted_drift_stop_before_read_or_send(self):
        r = self.start()
        (self.root / 'title.txt').write_text('local edits\n')
        with self.assertRaises(ValueError):
            self.drive(r)
        self.commit('new baseline')
        with self.assertRaises(ValueError):
            self.drive(r)
        self.assertEqual((len(self.sent), len(self.reads)), (1, 0))
        self.assertEqual(self.stored(), r)

    def test_concurrent_duplicate_reservations_have_one_history_entry(self):
        start = Barrier(2)
        def reserve():
            start.wait(timeout=5)
            return self.store.reserve(self.task, 'same')
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = [f.result() for f in (pool.submit(reserve), pool.submit(reserve))]
        self.assertEqual(a[0], b[0])
        self.assertNotEqual(a[1], b[1])
        with self.store.connect(True) as db:
            for name in ('smart_routes', 'smart_history', 'events'):
                self.assertEqual(db.execute('SELECT count(*) FROM ' + name).fetchone()[0], 1)
            db.execute("INSERT INTO request_receipts VALUES('old','{}')")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO request_receipts VALUES('same','{}')")
        for task, request in ((dict(self.task, goal='other'), 'same'), (self.task, 'changed'),
                              (dict(self.task, id='other'), 'same'), (dict(self.task, id='other'), 'old')):
            with self.assertRaises(ValueError):
                self.store.reserve(task, request)
        with flow.delivery(self.store), self.assertRaises(ValueError), flow.delivery(self.store):
            self.fail('delivery lock must be exclusive')
        with flow.delivery(self.store):
            self.assertEqual(self.stored(), a[0])

    def test_legacy_and_smart_writers_cannot_share_scope(self):
        busy = dict(id='busy', scope=['ui/title.txt'], state='running')
        with self.store.connect(True) as db:
            db.execute('INSERT INTO events VALUES(?,?)', ('busy', ledger.dump(busy)))
        with self.assertRaises(ValueError):
            self.store.reserve(dict(self.task, scope=['ui']), 'overlap-legacy')
        r, _ = self.store.reserve(dict(self.task, scope=['ui2']), 'available')
        with self.assertRaises(ValueError):
            self.store.reserve(dict(self.task, id='other', scope=['ui2/title.txt']), 'overlap-smart')
        self.assertEqual(self.stored(), r)
        self.assertEqual(self.created, [])

    def test_equivalent_names_cannot_bypass_an_active_writer(self):
        busy = dict(id='busy', scope=['Title.txt', 'Café/résumé.txt'], state='running')
        with self.store.connect(True) as db:
            db.execute('INSERT INTO events VALUES(?,?)', ('busy', ledger.dump(busy)))
        for name in ('title.txt', 'cafe\u0301', 'CAFÉ/RE\u0301SUME\u0301.TXT'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, '写入范围'):
                self.store.reserve(dict(self.task, scope=[name]), 'overlap')
        self.assertIsNone(self.stored())

    def test_writer_arriving_after_reservation_blocks_dispatch(self):
        r, _ = self.store.reserve(self.task, 'request')
        self.store.fence(r)
        busy = dict(id='late', scope=self.task['scope'], state='running')
        with self.store.connect(True) as db:
            db.execute('INSERT INTO events VALUES(?,?)', ('late', ledger.dump(busy)))
        with self.assertRaisesRegex(ValueError, '写入范围'):
            self.drive(r)
        self.assertEqual(self.created, [])
        self.assertEqual(self.stored(), r)
        with self.store.connect(True) as db:
            db.execute('INSERT INTO events VALUES(?,?)', ('late', ledger.dump(dict(busy, state='done'))))
        self.store.fence(r)

    def test_legacy_event_cannot_escape_reservation_or_replace_binding(self):
        r, _ = self.store.reserve(self.task, 'request')
        def refused(**changes):
            event = dict(self.event(), **changes)
            with self.store.connect(True) as db, self.assertRaises(sqlite3.IntegrityError):
                db.execute('INSERT INTO events VALUES(?,?)', (r['id'], ledger.dump(event)))
        refused(state='done')
        with self.store.connect(True) as db, self.assertRaises(sqlite3.IntegrityError):
            db.execute("INSERT INTO integration_plans VALUES(?, '{}')", (r['id'],))
        r = self.change(self.drive(r))
        self.assertEqual(r['phase'], 'accepted')
        refused(state='done')
        for key in ('head', 'base', 'thread', 'dispatch_id', 'smart_proof', 'turn_id',
                    'smart_id', 'independent_review', 'goal', 'accept'):
            with self.subTest(key=key):
                refused(state='done', **{key: 'unrelated'})
        self.assertEqual(self.event()['state'], 'review')
