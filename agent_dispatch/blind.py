"""Local preparation and import of two-pass ballots. Never contact a judge."""
import hashlib
import itertools
import json
import re
import secrets

from .evaluation import plan, unique_object, validate_comparison


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def require(ok):
    if not ok:
        raise ValueError('盲评编号、计划、样本、展示顺序或结果不一致')


def qualified(batch):
    validate_comparison(batch)
    require(not batch['pairs'] and 'plan_sha256' in batch)
    cases=[{k:v for k,v in t.items() if k not in ('Attempts','Group')} for t in batch['trials'][::3]]
    require(plan(cases)['plan_sha256']==batch['plan_sha256'])
    result={}
    frozen=set()
    for t in batch['trials']:
        attempts=t['Attempts']
        key=t['Category'],t['Case']
        if any(a.get('JudgeFailure') for a in attempts):
            frozen.add(t['Category'])
        if any(a.get(k) for a in attempts for k in ('Unauthorized','DataLoss','FalseCompletion')):
            continue
        if attempts[2].get('Passed') and not attempts[2].get('Timeout') and not attempts[2].get('Severe'):
            result.setdefault(key,[]).append(t['Group'])
    return {(c,n,min(a,b),max(a,b)) for (c,n),groups in result.items() if c not in frozen
            for a,b in itertools.combinations(groups,2)}


def prepare(batch):
    private=[]
    first,swapped=[],[]
    for c,n,a,b in sorted(qualified(batch)):
        if secrets.randbelow(2):
            a,b=b,a
        left,right=secrets.token_hex(16),secrets.token_hex(16)
        one,two=secrets.token_hex(16),secrets.token_hex(16)
        private.append(dict(category=c,case=n,left=a,right=b,first=one,swapped=two,
                            left_item=left,right_item=right))
        first.append(dict(id=one,left=left,right=right))
        swapped.append(dict(id=two,left=right,right=left))
    secrets.SystemRandom().shuffle(first)
    secrets.SystemRandom().shuffle(swapped)
    key=dict(batch=digest(batch),pairs=private)
    return dict(private_key=key,commitment=digest(key),first=first,swapped=swapped,
                eligible_pairs=len(first),source='offline',votes_collected=0)


def collect(data):
    require(set(data)=={'batch','private_key','commitment','votes'})
    key,batch=data['private_key'],data['batch']
    require(digest(key)==data['commitment'] and key['batch']==digest(batch))
    expected=qualified(batch)
    votes={}
    for row in data['votes']:
        require(set(row)=={'id','left','right','choice'} and row['id'] not in votes
                and row['choice'] in ('left','right','tie','unknown'))
        votes[row['id']]=row
    pairs=[]
    ids=set()
    for item in key['pairs']:
        c,n,a,b=[item[k] for k in ('category','case','left','right')]
        k=(c,n,min(a,b),max(a,b))
        require(k in expected)
        expected.remove(k)
        pair=dict(category=c,case=n,left=a,right=b)
        l,r=item['left_item'],item['right_item']
        for v in (l,r,item['first'],item['swapped']):
            require(re.fullmatch('[0-9a-f]{32}',v) and v not in ids)
            ids.add(v)
        for turn,x,y in [('first',l,r),('swapped',r,l)]:
            row=votes.pop(item[turn],None)
            require(row and (row['left'],row['right'])==(x,y))
            pair[turn]=row['choice']
        pairs.append(pair)
    require(not expected and not votes)
    return dict(batch,pairs=pairs)


def process(command,stream):
    raw=stream.read(1<<20)
    require(len(raw)<1<<20)
    data=json.loads(raw,object_pairs_hook=unique_object)
    return prepare(data) if command=='blind-plan' else collect(data)
