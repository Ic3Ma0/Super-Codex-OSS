"""A desktop read may block. Neither an open writer nor a stale ticket may survive it."""
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from agent_dispatch import cli
from agent_dispatch.policy import Policy


class RotationRead(unittest.TestCase):
    def test_arrived(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(cli, 'common', Path(temp), create=True), \
                patch.object(cli, 'policy', Policy, create=True):
            path = Path(temp)/'agent-dispatch.sqlite3'
            with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(path, timeout=0)) as other:
                db.execute('create table events(id text)')
                for drift in (False, True):
                    @contextmanager
                    def observe(task):
                        other.execute('begin immediate')
                        if drift:
                            other.execute("insert into events values('other')")
                        other.commit()
                        yield None, dict(bindable=True, turn_id='old', last_turn='completed')

                    task = dict(id='n', state='planned', route='rollover',
                                rotation=dict(phase='arrived', thread='t', directory=temp, token='ticket'))
                    args = SimpleNamespace(action='rollover', retry=None)
                    db.execute('begin immediate')
                    with patch.object(cli.codex_desktop, 'checked', observe), patch('builtins.print') as output:
                        if drift:
                            with self.assertRaisesRegex(SystemExit, '等待期间'):
                                cli.rotation_step(db, task, {}, args)
                            output.assert_not_called()
                        else:
                            cli.rotation_step(db, task, {}, args)
                            self.assertIn('ticket', output.call_args.args[0])
                            self.assertTrue(db.in_transaction)
                    db.rollback()
                self.assertEqual(other.execute('select * from events').fetchall(), [('other',)])
