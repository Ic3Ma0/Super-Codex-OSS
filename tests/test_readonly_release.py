"""All pins and executables are local non-running fixtures."""
import json
from pathlib import Path
import subprocess
import tempfile
from unittest import TestCase, mock

import readonly_release as rr


class ReadOnlyRelease(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        common = root / '.git'
        self.releases = common / 'readonly-releases'
        binary = self.releases / ('1'*20) / 'boardsearch'
        binary.parent.mkdir(parents=True)
        self.binary = binary
        binary.write_bytes(b'placeholder')
        binary.chmod(0o500)
        stamp = rr.fingerprint(binary)
        binary.with_suffix('.sha256').write_text(stamp)
        self.ledger = common / 'agent-dispatch.sqlite3'
        self.ledger.touch()
        self.project = dict(health=True,prefix='agent',generation=rr.identity(self.ledger))
        self.config = dict(version=binary.parent.name,sha256=stamp,commit='0'*40,
                           projects={rr.identity(common):self.project},
                           launcher=rr.fingerprint(Path(rr.__file__)),
                           entry=rr.fingerprint(rr.ROOT/'dispatch.py'))
        for patch in (mock.patch.object(rr,'RELEASES',self.releases),
                      mock.patch.object(subprocess,'check_output',return_value=str(common))):
            patch.start()
            self.addCleanup(patch.stop)

    def publish(self):
        (self.releases/'active.json').write_text(json.dumps(self.config))

    def test_selection_and_rollback(self):
        with self.assertRaises(ValueError):
            rr.selected('health')
        self.publish()
        self.assertEqual(rr.selected('health')[0], self.binary)
        for action in ('deliver','done','compare','blocked','grant','health --apply'):
            with self.assertRaises(ValueError):
                rr.selected(action)
        self.project['health'] = False
        self.publish()
        with self.assertRaises(ValueError):
            rr.selected('health')

    def test_changed_release_or_project(self):
        self.publish()
        self.binary.with_suffix('.sha256').rename(self.binary.with_suffix('.old'))
        with self.assertRaises(ValueError):
            rr.selected('health')
        self.binary.with_suffix('.old').rename(self.binary.with_suffix('.sha256'))
        self.ledger.rename(self.ledger.with_suffix('.old'))
        self.ledger.touch()
        with self.assertRaises(ValueError):
            rr.selected('health')

    def test_incremental_witness_required(self):
        self.assertEqual(rr.inspection_args([]), ['--all'])
        params=['--since','3','--marker','a'*64]
        self.assertEqual(rr.inspection_args(params), ['--all',*params])
        for bad in (params[:2],['--since','3','--marker',''],['--since','-1',*params[2:]],
                    [*params,'--apply'],['--prefix','agent'],['--since',str(2**63),*params[2:]]):
            with self.assertRaises(ValueError):
                rr.inspection_args(bad)
