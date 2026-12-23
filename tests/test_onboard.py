"""Project-specific opt-in without a live account or network."""
from pathlib import Path
from unittest.mock import patch
import json
import os
import sqlite3
import tempfile
import unittest

import onboard
from agent_dispatch import smart


class Enrollment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.common = root / 'project/.git'
        self.common.mkdir(parents=True)
        self.active = root / 'tool/.git/smart-routing/active.json'
        self.active.parent.parent.mkdir(parents=True)
        self.ledger = self.common / 'agent-dispatch.sqlite3'
        with sqlite3.connect(self.ledger) as db:
            db.executescript('CREATE TABLE coordinator(id INTEGER, data TEXT); CREATE TABLE events(id TEXT);')
            db.execute('INSERT INTO coordinator VALUES(1,?)', (json.dumps(dict(current='owner')),))
        for ctx in [patch.object(smart, 'ACTIVE', self.active),
                    patch.dict(os.environ, CODEX_THREAD_ID='owner'),
                    patch.object(smart.runtime.index, 'executable', return_value=Path('fixture'))]:
            ctx.start()
            self.addCleanup(ctx.stop)

    def test_local_and_repeatable(self):
        onboard.enable(self.common)
        before = self.active.read_bytes()
        onboard.enable(self.common)
        self.assertEqual(before, self.active.read_bytes())
        self.assertTrue(smart.enrolled(self.common, 'agent'))
        self.ledger.rename(self.common / 'old')
        self.ledger.touch()
        self.assertFalse(smart.enrolled(self.common, 'agent'))

    def test_no_switch_for_other_owner_or_existing_tasks(self):
        with patch.dict(os.environ, CODEX_THREAD_ID='other'), self.assertRaises(ValueError):
            onboard.enable(self.common)
        with sqlite3.connect(self.ledger) as db:
            db.execute("INSERT INTO events VALUES('prior')")
        with self.assertRaises(ValueError):
            onboard.enable(self.common)
        self.assertFalse(self.active.exists())

    def test_missing_cli(self):
        with patch.object(onboard.shutil, 'which', return_value=None), self.assertRaisesRegex(ValueError, 'PATH'):
            onboard.desktop_ready()
