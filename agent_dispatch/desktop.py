"""Connect only to an already running, local Codex app server."""
from contextlib import contextmanager, ExitStack
import hashlib
import json
import re
from pathlib import Path
import subprocess
import time


class Mismatch(ValueError):
    pass


@contextmanager
def connect():
    from websockets.sync.client import unix_connect
    server = json.loads(subprocess.check_output(
        ['codex', 'app-server', 'daemon', 'version'], timeout=3, stderr=subprocess.DEVNULL))
    if server['status'] != 'running':
        raise RuntimeError('App Server 未运行')
    with unix_connect(server['socketPath'], open_timeout=2, close_timeout=1) as ws:
        seq = 0

        def call(method, **params):
            nonlocal seq
            seq += 1
            ws.send(json.dumps(dict(method=method, params=params, id=seq)))
            deadline = time.monotonic() + 4
            while True:
                reply = json.loads(ws.recv(timeout=max(0, deadline - time.monotonic())))
                if reply.get('id') == seq:
                    if 'error' in reply:
                        raise RuntimeError(method + ' 调用失败')
                    return reply['result']

        call('initialize', clientInfo=dict(name='agent_dispatch', version='1'),
             capabilities=dict(experimentalApi=True))
        ws.send(json.dumps(dict(method='initialized', params={})))
        yield call


def inspect(call, task):
    key = task['thread']
    thread = call('thread/read', threadId=key, includeTurns=False)['thread']
    if (thread['id'] != key or thread['originator'] not in ('Codex Desktop', 'codex_work_desktop')
            or Path(thread['cwd']).resolve(strict=True) != Path(task['directory'])
            or thread['ephemeral'] or thread.get('attachedToThreadId')):
        raise Mismatch('桌面会话与工作树不匹配')
    listed = call('thread/list', includedThreadIds=[key], limit=1, archived=False,
                  sourceKinds=['vscode'])['data']
    if not listed or listed[0]['id'] != key:
        raise Mismatch('未找到未归档的原会话')
    turns = call('thread/turns/list', threadId=key, limit=1, sortDirection='desc',
                 itemsView='notLoaded')['data']
    queue = call('thread/queue/list', threadId=key, limit=1)
    status = thread['status']['type']
    last = turns[0] if turns else {}
    turn = last.get('status')
    queued = bool(queue['data'] or queue.get('nextCursor'))
    clear = (not queued and status == listed[0]['status']['type']
             and not thread['status'].get('activeFlags') and not listed[0]['status'].get('activeFlags'))
    direct = clear and status == 'idle' and thread.get('canAcceptDirectInput') is True
    error = (last.get('error') or {}).get('codexErrorInfo')
    transient = (error in ('serverOverloaded', 'internalServerError') or
                 isinstance(error, dict) and any(k in error and error[k].get('httpStatusCode') in (None, 500, 502, 503, 504)
                     for k in ('responseStreamDisconnected', 'responseStreamConnectionFailed', 'httpConnectionFailed')))
    return dict(thread=key, cwd=thread['cwd'], status=status, last_turn=turn, queued=queued,
                turn_id=last.get('id'), completed=last.get('completedAt'),
                parent=thread.get('forkedFromId'), created=thread.get('createdAt'),
                busy=bool(queued or turn == 'inProgress' or status == 'active'
                          or listed[0]['status']['type'] == 'active'
                          or thread['status'].get('activeFlags') or listed[0]['status'].get('activeFlags')),
                bindable=clear and status in ('idle', 'notLoaded') and turn in (None, 'completed'),
                idle=direct and turn == 'completed',
                native_safe=clear and (direct or status == 'notLoaded') and turn == 'completed',
                recoverable=direct and turn == 'failed' and transient)


@contextmanager
def checked(task):
    # Retry only connection setup, never a submission with an unknown outcome.
    with ExitStack() as stack:
        for delay in (0, .2, .6):
            if delay:
                time.sleep(delay)
            try:
                call = stack.enter_context(connect())
                break
            except (OSError, subprocess.TimeoutExpired):
                if delay == .6:
                    raise
        yield call, inspect(call, task)


def start(call, task, text):
    result = call('turn/start', threadId=task['thread'], clientUserMessageId=task['dispatch_id'],
                  input=[dict(type='text', text=text, text_elements=[])])
    return submitted_turn(result, task['thread'], task['dispatch_id'], task.get('idle_turn'))


def submitted_turn(result, thread, token, previous):
    turn = result['turn']
    allowed = ('inProgress', 'completed')
    if not valid_turn(turn.get('id')) or turn['id'] == previous or turn['status'] not in allowed:
        raise RuntimeError('未确认接收')
    binding = dict(threadId=thread, hostId='local', clientUserMessageId=token, turnId=turn['id'])
    for row in (result, turn):
        if (any(row.get(k, value) != value for k, value in binding.items())
                or any(row.get(k, True) is not True for k in ('submitted','accepted','success','ok'))
                or row.get('status', 'completed') not in allowed
                or row.get('error') is not None or row.get('isError', False) is not False):
            raise RuntimeError('投递回执矛盾，禁止重发')
    return turn['id']


def main_thread(thread_id, root):
    with connect() as call:
        thread = call('thread/read', threadId=thread_id, includeTurns=False)['thread']
    if (thread['id'] != thread_id or thread['originator'] not in ('Codex Desktop', 'codex_work_desktop')
            or Path(thread['cwd']).resolve(strict=True) != root or thread['ephemeral']
            or 'archived_sessions' in Path(thread['path']).parts):
        raise ValueError('接力会话与主项目不匹配')
    return thread


def compactions(thread_id, root):
    """Only inspect top-level rollout headers for this exact thread."""
    import mmap
    import os

    try:
        thread = main_thread(thread_id, root)
        sessions = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex'), 'sessions').resolve()
        path = Path(thread['path']).resolve(strict=True)
        if sessions not in path.parents or not path.name.endswith('-' + thread_id + '.jsonl'):
            return None
        header = re.compile(rb'\{\s*(?:(?:"timestamp"\s*:\s*"[^"]+"|"ordinal"\s*:\s*\d+)\s*,\s*)*"type"\s*:\s*"([^"]+)"')
        with path.open('rb') as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
            offset = count = 0
            while offset < len(data):
                end = data.find(b'\n', offset)
                if end < 0:
                    end = len(data)
                match = header.match(data, offset, min(end, offset + 256))
                if match:
                    count += match[1] == b'compacted'
                elif data[offset:offset + 10] == b'{"ordinal"':
                    # Some records serialize top-level keys alphabetically, with type last.
                    tail = re.search(rb',"type":"([^"]+)"}$', data[max(offset, end - 96):end])
                    if not tail:
                        return None
                    count += tail[1] == b'compacted'
                else:
                    return None
                offset = end + 1
            return count
    except Exception:
        return None


class receipt_object(dict):
    """Keep every occurrence for evidence. Never approve duplicate keys."""
    def __init__(self, pairs):
        super().__init__(pairs)
        self.pairs = pairs
        # Propagate duplicate ambiguity through ignored metadata and arrays.
        # Preserve the original pairs for the independent evidence pass.
        self.duplicate = len(self) != len(pairs)
        pending = list(self.values())
        while pending and not self.duplicate:
            value = pending.pop()
            if isinstance(value, list):
                pending.extend(value)
            elif isinstance(value, receipt_object):
                self.duplicate = value.duplicate
        if self.duplicate:
            self['isError'] = True


def parse_receipt(text):
    def invalid_constant(_):
        raise ValueError('not JSON')
    return json.loads(text, object_pairs_hook=receipt_object, parse_constant=invalid_constant)


def _values(source, key):
    if isinstance(source, receipt_object):
        return [v for k, v in source.pairs if k == key]
    return [source[key]] if key in source else []


def _matches(source, thread):
    return (all(v == thread for v in _values(source, 'threadId'))
            and all(v == 'local' for v in _values(source, 'hostId')))


def _sources(reply, thread):
    """Walk only the documented MCP positions. Never search arbitrary user text."""
    # (role, fields, target binding). Invalid framing vetoes delivery but never
    # short-circuits discovery of other records in the same receipt.
    def binding(source, parent):
        if parent is False or not isinstance(source, dict) or not _matches(source, thread):
            return False
        return True if 'threadId' in source else parent

    owner = binding(reply, None)
    wrapped = 'structuredContent' in reply or 'content' in reply
    yield ('envelope' if wrapped else 'payload', reply, owner)
    for body in _values(reply, 'structuredContent'):
        yield ('payload', body, binding(body, owner))
    for blocks in _values(reply, 'content'):
        if not isinstance(blocks, list):
            yield ('invalid', None, False)
            continue
        if len(blocks) != 1:
            yield ('invalid', None, False)
        for block in blocks:
            if (not isinstance(block, dict) or block.get('type') != 'text'
                    or any(t != 'text' for t in _values(block, 'type'))):
                yield ('invalid', None, False)
                continue
            bound = binding(block, owner)
            yield ('block', block, bound)
            for text in _values(block, 'text'):
                try:
                    body = parse_receipt(text) if isinstance(text, str) else None
                except (ValueError, RecursionError):
                    body = None
                yield ('payload', body, binding(body, bound))


def turn_fingerprint(turn):
    return hashlib.sha256(turn.encode('ascii')).hexdigest()


def valid_turn(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value)


def native_outcome(reply, thread, previous, seen=None):
    """Combine affirmative and negative evidence, never prefer one wrapper."""
    unknown = ('unknown', None)
    if not isinstance(reply, dict) or not isinstance(thread, str) or not thread.strip():
        return unknown
    records = list(_sources(reply, thread))
    # Evidence is a set union, computed *before* any verdict can short-circuit.
    if seen is not None:
        seen.update(turn_fingerprint(turn) for _, source, bound in records if bound
                    for turn in _values(source, 'turnId') if valid_turn(turn))
    # Older desktop reservations lack the previous turn. They can contribute
    # replay evidence but cannot authorize a delivery transition.
    if not valid_turn(previous):
        return unknown
    return _delivery_verdict(records, thread, previous)


def _delivery_verdict(records, thread, previous):
    unknown = ('unknown', None)
    votes = set()
    turns = set()
    not_submitted = False
    payloads = []
    for role, source, bound in records:
        if not isinstance(source, dict) or bound is False:
            return unknown
        if role == 'block':
            if 'text' not in source or set(source) - {'type', 'text', 'annotations', '_meta'}:
                return unknown
            continue
        if role == 'payload':
            payloads.append(source)
            if 'content' in source or 'structuredContent' in source:
                return unknown
        if (role == 'payload' or 'turnId' in source) and source.get('threadId') != thread:
            return unknown
        if (source.get('hostId', 'local') != 'local' or source.get('isError', False) is not False
                or source.get('error', False) is not False):
            return unknown
        if 'status' in source:
            if source['status'] not in ('accepted', 'sent', 'success', 'completed', 'inProgress'):
                return unknown
            votes.add(True)
        for key in ('submitted', 'success'):
            if key in source:
                if type(source[key]) is not bool:
                    return unknown
                votes.add(source[key])
        not_submitted |= source.get('submitted') is False
        if 'turnId' in source:
            turn = source['turnId']
            if not valid_turn(turn) or turn == previous:
                return unknown
            turns.add(turn)
            votes.add(True)
    if votes == {False} and not_submitted:
        return 'failed', None
    if votes == {True} and len(turns) == 1 and all('turnId' in body for body in payloads):
        return 'accepted', turns.pop()
    return unknown


def worker_compactions(task):
    """Count only this worker's own records. No app-server connection or wake."""
    import os
    try:
        key = task['thread']
        if not re.fullmatch('[A-Za-z0-9-]+', key):
            return None
        sessions = Path(os.environ.get('CODEX_HOME', Path.home()/'.codex'), 'sessions').resolve(strict=True)
        path, = sessions.rglob('rollout-*-'+key+'.jsonl')
        if path.resolve() != path or not path.is_file():
            return None
        root = Path(task['directory']).resolve(strict=True)
        before = path.stat()
        stamp = (path, before.st_ino, before.st_size, before.st_mtime_ns, root, key,
                 task.get('parent'), task.get('route'))
        if stamp in _worker_counts:
            return _worker_counts[stamp]
        count = 0
        with path.open('rb') as stream:
            first = json.loads(next(stream), object_pairs_hook=_unique_fields)
            meta = first['payload']
            parent = meta.get('forked_from_id')
            start = meta.get('forked_from_ordinal_exclusive')
            if (first['type'] != 'session_meta' or meta['id'] != key or meta.get('session_id', key) != key
                    or meta['originator'] not in (('agent_dispatch',) if task.get('smart_id') else
                                                  ('Codex Desktop', 'codex_work_desktop'))
                    or Path(meta['cwd']).resolve(strict=True) != root
                    or (task.get('parent') and task['parent'] != parent)
                    or (task.get('route') in ('new', 'rollover') and parent)
                    or (parent and (parent == key or type(start) is not int or start < 0))
                    or (not parent and start is not None)):
                return None
            ordinal = first.get('ordinal')
            if (parent or ordinal is not None) and (type(ordinal) is not int or ordinal != (start or 0)):
                return None
            for row in stream:
                value = json.loads(row, object_pairs_hook=_unique_fields)
                if ordinal is not None:
                    ordinal += 1
                if (value.get('ordinal') != ordinal or not isinstance(value['type'], str)
                        or value['type'] == 'session_meta' or 'payload' not in value):
                    return None
                count += value['type'] == 'compacted'
        after = path.stat()
        if (before.st_ino,before.st_size,before.st_mtime_ns) != (after.st_ino,after.st_size,after.st_mtime_ns):
            return None
        _worker_counts[stamp] = count
        return count
    except (ValueError, TypeError, AttributeError, OSError, KeyError, StopIteration, RecursionError):
        return None


_worker_counts = {}


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('重复字段')
    return result


def fork_children(call, parent, issued):
    """Scan both histories through the reservation second, including ties."""
    children = []
    for archived in (False, True):
        cursor, previous = None, float('inf')
        seen = set()
        while True:
            page = call('thread/list', archived=archived, sortKey='created_at',
                        sortDirection='desc', limit=100, cursor=cursor, modelProviders=[])
            if not isinstance(page['data'], list):
                raise Mismatch('分叉记录不明')
            for row in page['data']:
                created = row['createdAt']
                if type(created) is not int or not 0 < created <= previous:
                    raise Mismatch('分叉时间不明')
                previous = created
                if created >= issued and row.get('forkedFromId') == parent:
                    if archived or not row['id'] or not row['cwd']:
                        raise Mismatch('分叉已归档或身份不明')
                    children.append((row['id'], row['cwd']))
            cursor = page.get('nextCursor')
            if previous < issued or cursor is None:
                break
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise Mismatch('分叉分页不明')
            seen.add(cursor)
    return children
