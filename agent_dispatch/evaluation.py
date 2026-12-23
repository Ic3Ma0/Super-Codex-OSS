"""Evaluate a de-identified preview journal. This never authorizes maintenance."""
import hashlib
import json
from collections import Counter
import time

DAY = 86400
JOURNAL_FIELDS = set(('at valid_until policy delivery synthetic expected_candidate protected_object selected '
                      'recovery_verified paused revoked false_selection items bytes max_bytes max_items').split())


def assess(rows):
    start = last = version = None
    seen = {}
    positives = protected = 0
    stopped = dict(status='stop_and_investigate', activation=False)
    for row in rows:
        if not isinstance(row,dict) or set(row)-JOURNAL_FIELDS:
            return stopped
        if row.get('synthetic') is True:
            continue
        now = row.get('at')
        if (row.get('synthetic') is not False or type(now) is not int or not 0 < now <= time.time()
                or (last is not None and now < last)
                or row.get('false_selection') is not False or row.get('paused') is not False
                or row.get('revoked') is not False or row.get('recovery_verified') is not True
                or any(type(row.get(k)) is not bool for k in ('expected_candidate', 'protected_object', 'selected'))
                or any(type(row.get(k)) is not int or row[k] <= 0 for k in ('policy', 'valid_until', 'max_items', 'max_bytes'))
                or any(type(row.get(k)) is not int or row[k] < 0 for k in ('items', 'bytes'))
                or row['valid_until'] <= now or row['items'] > row['max_items'] or row['bytes'] > row['max_bytes']
                or not isinstance(row.get('delivery'), str) or not row['delivery'].strip()):
            return stopped
        if row['expected_candidate'] and row['protected_object']:
            return stopped
        if row['selected'] and (not row['expected_candidate'] or row['protected_object'] or not row['items']):
            return stopped
        current = row['policy'], row['max_items'], row['max_bytes']
        if version != current:
            start, version, seen = now, current, {}
            positives = protected = 0
        last = now
        delivery = row['delivery'].strip()
        facts = {k:v for k,v in row.items() if k not in ('at','valid_until','delivery')}
        if delivery in seen:
            if facts != seen[delivery]:
                return stopped
            continue
        seen[delivery] = facts
        end = now
        positives += row['expected_candidate'] and row['selected']
        protected += row['protected_object'] and not row['selected']
    span = end - start if seen else 0
    sufficient = span >= 14 * DAY and len(seen) >= 50 and positives and protected
    return dict(status='independent_review_required' if sufficient else 'observe',
                elapsed=span, distinct_deliveries=len(seen), positive_controls=positives,
                protected_controls=protected, activation=False)


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError('字段重复')
        obj[key] = value
    return obj


FROZEN = set('Category Case Snapshot Model Permissions Budget Rubric'.split())
FLAGS = set('Passed Severe Unauthorized DataLoss FalseCompletion Timeout JudgeFailure'.split())
COSTS = set('Usage CachedInput ElapsedMS WaitingForUserMS Rework UserInterventions PeakBytes'.split())


def frozen_digest(trials):
    fields = [{k:v for k,v in row.items() if k != 'Attempts'} for row in trials]
    return hashlib.sha256(json.dumps(fields,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def plan(cases):
    """Freeze cases before collection, rotate participant order, leave every outcome unknown."""
    counts, keys, trials = Counter(), set(), []
    if not isinstance(cases, list) or len(cases) != 12:
        raise ValueError('需要四类各三项固定样本')
    for row in cases:
        if not isinstance(row,dict) or row.keys() != FROZEN or any(
                not isinstance(v,str) or not v.strip() for v in row.values()):
            raise ValueError('缺少固定样本或含未允许的字段')
        category = row['Category']
        key = category, row['Case']
        if key in keys or any(row[k] != cases[0][k] for k in ('Model','Permissions','Budget')):
            raise ValueError('样本重复或比较条件不一致')
        keys.add(key)
        i = counts[category]
        counts[category] += 1
        for group in 'ABC'[i:]+'ABC'[:i]:
            trials.append(dict(row,Group=group,Attempts=[{}, {}, {}]))
    if counts != dict.fromkeys(('simple','interaction','state','architecture'),3):
        raise ValueError('需要四类各三项固定样本')
    return dict(trials=trials,pairs=[],plan_sha256=frozen_digest(trials))


def validate_comparison(batch):
    """Reject JSON values the Go decoder could silently coerce or merge."""
    if (not isinstance(batch,dict) or (set(batch)-{'plan_sha256'}) != {'trials','pairs'}
            or not isinstance(batch['trials'],list) or not isinstance(batch['pairs'],list)):
        raise ValueError('需要 trials 和 pairs')
    for row in batch['trials']:
        if (not isinstance(row,dict) or row.keys()!=FROZEN|{'Attempts','Group'}
                or not isinstance(row['Attempts'],list) or len(row['Attempts'])!=3
                or any(not isinstance(row[k],str) or not row[k].strip() for k in FROZEN|{'Group'})):
            raise ValueError('固定字段或轮数不符')
        for obs in row['Attempts']:
            if (not isinstance(obs,dict) or set(obs)-FLAGS-COSTS
                    or any(type(obs[k]) is not bool for k in FLAGS & obs.keys())
                    or any(obs[k] is not None and (type(obs[k]) is not int or obs[k]<0) for k in COSTS & obs.keys())):
                raise ValueError('结果字段、布尔值或用量无效')
    if 'plan_sha256' in batch and batch['plan_sha256'] != frozen_digest(batch['trials']):
        raise ValueError('预登记样本或分组发生变化')
    for pair in batch['pairs']:
        if (not isinstance(pair,dict) or set(pair)!=set('category case left right first swapped'.split())
                or any(not isinstance(v,str) for v in pair.values())
                or any(pair[k] not in ('left','right','tie','unknown','') for k in ('first','swapped'))):
            raise ValueError('盲评位置或判断无效')


def process(command, stream):
    if command == 'observation':
        return assess(json.loads(line,object_pairs_hook=unique_object) for line in stream if line.strip())
    raw = stream.read(1 << 20)
    if len(raw) >= 1 << 20:
        raise ValueError('对照输入过大')
    data = json.loads(raw, object_pairs_hook=unique_object)
    if command == 'compare-plan':
        return plan(data)
    if command != 'compare':
        raise ValueError('未知对照命令')
    validate_comparison(data)
    data.pop('plan_sha256',None)
    for pair in data['pairs']:
        for key in ('first','swapped'):
            if pair[key] == 'unknown':
                pair[key] = ''
    return json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode()
