"""SQLite writer isolation while waiting for a synthetic desktop."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from agent_dispatch import cli
from agent_dispatch.policy import Policy


class CheckPreflight(unittest.TestCase):
    def test_binding_race(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(cli, 'common', Path(temp), create=True), \
                patch.object(cli, 'policy', Policy, create=True):
            path = Path(temp)/'agent-dispatch.sqlite3'
            with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(path, timeout=0)) as concurrent:
                db.execute('create table coordinator(id integer primary key, data text)')
                db.execute('create table events(id text)')
                db.execute('begin immediate')
                with cli.preflight_read(db):
                    concurrent.execute('begin immediate')
                    concurrent.rollback()
                self.assertTrue(db.in_transaction)
                with self.assertRaisesRegex(SystemExit, '等待期间'):
                    with cli.preflight_read(db):
                        concurrent.execute("insert into events values('other')")
                        concurrent.commit()
                db.rollback()
                self.assertEqual(db.execute('select id from events').fetchall(), [('other',)])
                db.execute("insert into events values('not-committed')")
                with self.assertRaisesRegex(SystemExit, '未提交'):
                    with cli.preflight_read(db):
                        self.fail('released partial work')
                db.rollback()
                self.assertEqual(db.execute('select count(*) from events').fetchone()[0], 1)


class DirectDelivery(unittest.TestCase):
    def test_rejected_and_previous_turn_are_never_retried(self):
        import json
        import test_dispatch as contract
        for mode in ('rejected','stale-reply'):
            with self.subTest(mode=mode):
                case=contract.StandaloneTest('test_direct_bind')
                self.addCleanup(case.doCleanups)
                case.setUp()
                run=case.call_cli
                run('plan','a',*case.plan,'--scope','docs')
                run('bind','a','one',case.worker)
                self.assertEqual(json.loads(run('send','a',mode=mode))['delivery'], 'uncertain')
                self.assertTrue(json.loads(run('send','a'))['skipped'])
                self.assertEqual(len((case.repo.parent/'sent').read_text().splitlines()),1)

    def test_contradictory_envelope(self):
        from agent_dispatch.desktop import submitted_turn
        turn=dict(id='next',status='completed')
        self.assertEqual(submitted_turn(dict(turn=turn),'one','request','last'),'next')
        for fields in (dict(accepted=False),dict(ok=1),dict(hostId='other'),dict(threadId='two'),
                       dict(turnId='wrong'),dict(clientUserMessageId='stale'),dict(error='error'),
                       dict(isError=True),dict(success=False),dict(submitted=False),dict(status='failed')):
            for packet in (dict(turn=turn,**fields),dict(turn=dict(turn,**fields))):
                with self.assertRaises(RuntimeError):
                    submitted_turn(packet,'one','request','last')

    def test_withdrawn_during_desktop_check(self):
        import json
        import test_dispatch as contract
        from agent_dispatch import runtime
        case=contract.StandaloneTest('test_direct_bind')
        self.addCleanup(case.doCleanups)
        case.setUp()
        run=case.call_cli
        run('plan','a',*case.plan,'--scope','docs')
        run('bind','a','one',case.worker)
        pilot=case.ledger.parent/'agent-pilot.json'
        pin=dict(release=runtime.manifest(case.ledger.parent,'agent'),readonly=False,
                 routing='off',review='off',learning='off',resources='off')
        pilot.write_text(json.dumps(pin))
        fake=contract.FAKE.replace("        if method == 'thread/queue/list':", """
        if method == 'thread/queue/list':
            path=root/'.git/agent-pilot.json'
            path.write_text(json.dumps(dict(json.loads(path.read_text()),readonly=True)))""")
        with patch.object(contract,'FAKE',fake):
            run('send','a',error='只读')
        self.assertFalse((case.repo.parent/'sent').exists())
        with closing(sqlite3.connect(case.ledger)) as db:
            self.assertEqual(cli.latest_tasks(db)['a']['delivery'],'pending')
