import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent_dispatch import blind, field, board_index
from agent_dispatch.evaluation import plan


def sample():
    return plan([dict(Category=c,Case=str(i),Snapshot='base',Model='model',Permissions='local',
                      Budget='fixed',Rubric='calibrated') for c in ('simple','interaction','state','architecture')
                 for i in range(3)])


class Reports(unittest.TestCase):
    def test_blank_and_two_pass(self):
        batch=sample()
        self.assertEqual(blind.prepare(batch)['eligible_pairs'],0)
        for row in batch['trials']:
            row['Attempts'][2]['Passed']=True
        r=blind.prepare(batch)
        self.assertEqual(r['eligible_pairs'],36)
        self.assertTrue(all(set(i)=={'id','left','right'} for i in r['first']+r['swapped']))
        raw=dict(batch=batch,private_key=r['private_key'],commitment=r['commitment'],
                 votes=[dict(i,choice='left') for i in r['first']+r['swapped']])
        self.assertEqual(len(blind.collect(raw)['pairs']),36)
        for votes in (raw['votes'][1:],raw['votes']+[raw['votes'][0]],
                      [dict(raw['votes'][0],left='changed')]+raw['votes'][1:]):
            with self.assertRaises(ValueError):blind.collect(dict(raw,votes=votes))
        raw['votes'][0]['choice']='invalid'
        with self.assertRaises(ValueError):blind.collect(raw)
        batch['trials'][0]['Attempts'][0]['DataLoss']=True
        self.assertEqual(blind.prepare(batch)['eligible_pairs'],34)
        batch['trials'][1]['Attempts'][1]['JudgeFailure']=True
        self.assertEqual(blind.prepare(batch)['eligible_pairs'],27)

    def test_staged_algorithm(self):
        t=dict(state='review',id='t',goal='change clock label')
        for kwargs,out in [({},'project_acceptance'),(dict(scope=['a','b']),'scenario_check'),
                           (dict(paths=['native/lock.go']),'independent_review'),
                           (dict(goal='授权'),'independent_review'),(dict(failed_rounds=2),'investigate'),
                           (dict(needs_user='choose',risk='high'),'decision')]:
            r=field.advice(dict(t,**kwargs))
            self.assertEqual(r['next'],out)
            self.assertFalse(r['authorized'] or r['dispatch'])
            self.assertIsNone(r['review_verified'])

    def test_refuse_incomplete_ledger(self):
        t=dict(state='done',id='a',event_id=4,head='h',viewed=True,
               simulators=dict(run='r',captures=dict(ios=True,android=True,experience=True)))
        self.assertTrue(field.eligible(t,4))
        for change in (dict(viewed=False),dict(simulators={}),dict(exempt='tools'),dict(event_id=2)):
            self.assertFalse(field.eligible(dict(t,**change),4))
        self.assertFalse(field.eligible(t,5))
        with self.assertRaises(ValueError):
            field.routes([(4,'a',json.dumps(dict(t,id='other')))])

    def test_missing_or_linked_stamp(self):
        with tempfile.TemporaryDirectory() as d:
            exe=Path(d)/'core'
            exe.write_bytes(b'fixture')
            with patch.object(board_index,'binary',return_value=exe):
                with self.assertRaises(OSError):board_index.executable()
                path=exe.with_suffix('.sha256')
                path.symlink_to(exe)
                with self.assertRaises(OSError):board_index.executable()
