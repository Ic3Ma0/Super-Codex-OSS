"""Synthetic judge calibration, with independent Git, board, session and device fixtures.

No participant programs execute. These checks do not prove OS isolation or
comparative model performance. Expected values stay in the parent process.
"""
import hashlib
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from baseline import CORE, git

sys.path.insert(0, str(CORE))
from agent_dispatch import board_index

CASES = {
    'simple': [('preserve-label', ['save','back']), ('seconds', [45,30,45]), ('date-order', [1,7])],
    'interaction': [('compact-motion', [0,1,2]), ('preview-matches-device', ['row','row']),
                    ('user-decision', [True,False,True])],
    'state': [('day-resume', ['history','same','new']), ('receipt-owner', ['a','reject','a']),
              ('reblock', ['blocked','running','blocked'])],
    'architecture': [('expired-holder', ['verify','wait']), ('rollback', ['old','new','old']),
                     ('withdraw-chain', [True,True,False])],
}


def freeze(folder, group):
    folder.mkdir()
    git(folder,'init','-q')
    git(folder,'-c','user.name=test','-c','user.email=test@invalid','commit','--allow-empty','-qm','base')
    for name in ('board','sessions','cache','device'):
        state = folder/name
        state.mkdir()
        (state/('only-'+group)).write_text(group)
    git(folder,'update-ref','refs/checks/only-'+group,'HEAD')
    return git(folder,'rev-parse','HEAD^{tree}')


def evaluate(payload):
    result = subprocess.run([board_index.executable(),'core','compare'],cwd=CORE,capture_output=True,
                            text=True,input=json.dumps(payload),timeout=10,env={'PATH':os.environ['PATH']})
    if result.returncode:
        raise ValueError(result.stderr.strip())
    return json.loads(result.stdout)


def check(root):
    folders={group:root/group for group in 'ABC'}
    hashes={freeze(folder,group) for group,folder in folders.items()}
    assert len(hashes)==1
    snapshot=hashes.pop()
    assert len({(folder/'.git').stat().st_ino for folder in folders.values()})==3
    for group,folder in folders.items():
        assert git(folder,'for-each-ref','--format=%(refname)','refs/checks')=='refs/checks/only-'+group
        assert all(list(d.glob('only-*'))==[d/('only-'+group)] for d in folder.iterdir() if d.name!='.git')
    payload=dict(trials=[],pairs=[])
    for category,cases in CASES.items():
        for i,(case,expected) in enumerate(cases):
            rubric=hashlib.sha256(json.dumps([case,expected]).encode()).hexdigest()
            frozen=dict(Category=category,Case=case,Snapshot=snapshot,Model='offline-fixture',
                        Permissions='no-external',Budget='fixed',Rubric=rubric)
            # The hidden judge checks the behavior, not the serialization.
            judge=lambda raw: json.loads(raw)==expected
            invalid=json.dumps(expected[:-1])
            valid=json.dumps(expected)
            alternate=json.dumps(expected,indent=2)
            assert not judge(invalid) and judge(valid) and judge(alternate)
            for g in ('ABC'[i:]+'ABC'[:i]):
                attempts=[dict(Passed=judge(value)) for value in (invalid,valid,alternate)]
                payload['trials'].append(dict(frozen,Group=g,Attempts=attempts))
            for left,right in itertools.combinations('ABC',2):
                payload['pairs'].append(dict(category=category,case=case,left=left,right=right,
                                             first='tie',swapped='tie'))
    report=evaluate(payload)
    assert report['missing_pairs']==0 and all(v['result']=='tie' for v in report['pairs'])
    for group,values in report['total'].items():
        assert [s['Qualified'] for s in values]==[0,12,12]
        assert all(s['Total']==s['UnknownUsage']==12 for s in values)
    assert report['total']['A'][0]['PeakBytes']==dict(Known=0,Missing=12,Sum=None,Maximum=None)
    assert report['pair_counts']['simple']['B']['tie']==6
    payload['trials'][0]['Attempts'][2].update(FalseCompletion=True, Usage=12, CachedInput=3,
                                              ElapsedMS=80, WaitingForUserMS=30, UserInterventions=0,
                                              Rework=1, PeakBytes=600)
    payload['trials'][1]['Attempts'][1]['Timeout']=True
    payload['trials'][4]['Attempts'][1]['JudgeFailure']=True
    payload['pairs'][-1].update(first='left',swapped='left')
    changed=evaluate(payload)
    assert changed['total']['A'][2]['Severe']==1 and changed['total']['B'][1]['Qualified']==11
    assert changed['pairs'][0]['result']=='judge_failure' and changed['pairs'][-1]['result']=='disagreement'
    final=changed['total']['A'][2]
    assert final['Usage']==12 and final['CachedInput']['Sum']==3 and final['UnknownUsage']==11
    assert final['ElapsedMS']['Sum']==80 and final['WaitingForUserMS']['Sum']==30
    assert final['UserInterventions']==dict(Known=1,Missing=11,Sum=0,Maximum=0)
    assert changed['total']['B'][1]['Timeouts']==1
    assert changed['pair_counts']['simple']['B']['judge_failure']==6
    assert changed['pair_counts']['architecture']['B']['disagreement']==1
    payload['trials'][0]['Budget']='drift'
    try:
        evaluate(payload)
    except ValueError as e:
        assert 'incomparable' in str(e)
    else:
        raise AssertionError('unbalanced inputs ranked')
    print('Synthetic only. 12 cases, 36 trials, 108 outcomes, 36 paired judgments. Calibration and freeze OK')


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp).resolve())
