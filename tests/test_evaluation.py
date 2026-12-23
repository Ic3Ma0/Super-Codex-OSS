import json
import unittest
from agent_dispatch.evaluation import assess, plan, validate_comparison, unique_object


def scenario(i):
    return dict(Category=('simple','interaction','state','architecture')[i//3],Case=str(i),Snapshot='base',
                Model='same',Permissions='offline',Budget='equal',Rubric='fixed')


class EvidenceTests(unittest.TestCase):
    def test_precommit(self):
        cases=[scenario(i) for i in range(12)]
        batch=plan(cases)
        self.assertEqual(len(batch['trials']),36)
        self.assertEqual(len(batch['pairs']),0)
        self.assertEqual(''.join(t['Group'] for t in batch['trials'][:9]), 'ABCBCACAB')
        self.assertEqual(len({id(r) for t in batch['trials'] for r in t['Attempts']}),108)
        validate_comparison(batch)
        batch['trials'][0]['Attempts'][1]['Passed'] = True
        validate_comparison(batch)
        for row in batch['trials']:
            row['Budget']='changed'
        with self.assertRaises(ValueError):
            validate_comparison(batch)
        for altered in (cases[1:],cases+[cases[0]],cases[:-1]+[cases[0]],
                        cases[:-1]+[dict(cases[-1],Snapshot=' ')],cases[:-1]+[dict(cases[-1],Budget='other')]):
            with self.assertRaises(ValueError):
                plan(altered)
        with self.assertRaises(ValueError):
            json.loads('{"Passed":true,"Passed":false}',object_pairs_hook=unique_object)

    def test_reject_silent_coercion(self):
        for obj in (dict(Passed=1),dict(ElapsedMS=-1),dict(FalseCompletion=None),
                    {'DataLoss':True,'dataloss':False},dict(Usage=True)):
            batch=plan([scenario(i) for i in range(12)])
            batch['trials'][0]['Attempts'][0]=obj
            with self.assertRaises(ValueError):
                validate_comparison(batch)
        batch=plan([scenario(i) for i in range(12)])
        batch['pairs'].append(dict(category='simple',case='0',left='A',right='B',first='bogus',swapped='right'))
        with self.assertRaises(ValueError):
            validate_comparison(batch)

    def test_preview_safety(self):
        row=dict(at=3,valid_until=4,policy=1,delivery='fixture',synthetic=False,expected_candidate=True,
                 protected_object=False,selected=True,recovery_verified=True,paused=False,revoked=False,
                 false_selection=False,items=1,bytes=8,max_bytes=20,max_items=2)
        self.assertEqual(assess([row,row])['distinct_deliveries'],1)
        self.assertFalse(assess([row])['activation'])
        self.assertEqual(assess([dict(row,synthetic=True)])['distinct_deliveries'],0)
        for bad in (None,dict(row,path='private'),dict(row,items=True),dict(row,selected=False,protected_object=True),
                    dict(row,bytes=9),dict(row,selected=False)):
            self.assertEqual(assess([row,bad])['status'],'stop_and_investigate')
