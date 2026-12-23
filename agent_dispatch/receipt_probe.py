"""Fixed offline probes. Candidate functions run only after the macOS sandbox is locked."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

PATHS = ('agent_dispatch/cli.py', 'agent_dispatch/desktop.py')
CASES = ('normal', 'denied', 'paused', 'replayed', 'fresh')


def check(files):
    if sys.platform != 'darwin' or not all(p in files for p in PATHS):
        return {'status': 'unavailable'}
    try:
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryFile() as output:
            result = subprocess.run([sys.executable, '-IBS', str(Path(__file__).resolve())],
                                    input=json.dumps([files[p] for p in PATHS]).encode(),
                                    env={}, cwd=root, stdout=output, stderr=subprocess.DEVNULL, timeout=5)
            output.seek(0)
            bits = output.read(32)
        if result.returncode == 0 and len(bits) == len(CASES) and set(bits) <= {48, 49}:
            return dict(zip(CASES, [bool(value - 48) for value in bits]))
    except (OSError, subprocess.TimeoutExpired):
        pass
    return {'status': 'unavailable'}


def isolated():
    import ast
    import ctypes
    import hashlib
    import re
    import resource
    import sqlite3
    from types import SimpleNamespace

    sources = json.load(sys.stdin)
    for key, limit in [(resource.RLIMIT_CPU, 2), (resource.RLIMIT_FSIZE, 1024),
                       (resource.RLIMIT_CORE, 0)]:
        resource.setrlimit(key, (limit, limit))
    error = ctypes.c_char_p()
    lib = ctypes.CDLL('/usr/lib/libsandbox.dylib')
    if lib.sandbox_init(b'(version 1)(deny default)', 0, ctypes.byref(error)) != 0:
        raise SystemExit(1)

    def extract(source, names, **namespace):
        nodes = [item for item in ast.parse(source).body
                 if isinstance(item, (ast.ClassDef, ast.FunctionDef)) and item.name in names]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<probe>', 'exec'), namespace)
        return SimpleNamespace(**namespace)

    desktop = extract(sources[1], {'receipt_object', 'parse_receipt', '_values', '_matches',
                                  '_sources', 'valid_turn', 'turn_fingerprint', 'native_outcome',
                                  '_delivery_verdict'}, re=re, json=json, hashlib=hashlib)
    cli = extract(sources[0], {'save', 'require', 'known_turn', 'native_result'},
                  codex_desktop=desktop, json=json)
    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE events (id TEXT, data TEXT)')
    def begin(key, thread):
        task = dict(id=key, native_token=key, dispatch_id=key, thread=thread,
                    delivery='prepared', state='running', idle_turn='old')
        cli.save(db, task)
        return task

    def record(task, **fields):
        reply = dict(threadId=task['thread'], **fields)
        if cli.native_result(db, task, SimpleNamespace(token=task['id'], reply=reply)):
            cli.save(db, task)
        return task.get('delivery')

    normal = record(begin('n', 'other'), turnId='first')
    denied = record(begin('d', 'other'), submitted=False)
    task = begin('a', 'one')
    task['state'] = 'blocked'
    cli.save(db, task)
    try:
        record(task, turnId='first')
    except SystemExit:
        pass
    task = json.loads(db.execute('SELECT data FROM events ORDER BY rowid DESC LIMIT 1').fetchone()[0])
    task['state'] = 'running'
    cli.save(db, task)
    paused = record(task, submitted=False)
    task.update(state='done', delivery='claimed')
    cli.save(db, task)
    replayed = record(begin('b', 'one'), turnId='first')
    fresh = record(begin('c', 'one'), turnId='second')
    results = [normal == 'sent', denied == 'failed', paused == 'uncertain',
               replayed == 'uncertain', fresh == 'sent']
    sys.stdout.write(''.join(str(int(test)) for test in results))


if __name__ == '__main__':
    isolated()
