"""Restore a local Git bundle in an isolated bare repository for verification only."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_dispatch.evaluation import unique_object


def verify(path, expected):
    def valid(value, pattern):
        return isinstance(value, str) and re.fullmatch(pattern, value)
    if (not isinstance(expected, dict) or set(expected) != {'sha256', 'head', 'base', 'refs'}
            or not valid(expected['sha256'], '[0-9a-f]{64}')
            or not valid(expected['base'], '[0-9a-f]{40}')
            or not isinstance(expected['refs'], dict)
            or not isinstance(expected['head'], str) or expected['head'] not in expected['refs']):
        raise ValueError('缺少独立恢复清单')
    refs = expected['refs']
    if any(not valid(ref, 'refs/[a-zA-Z0-9._/-]+') or not valid(commit, '[0-9a-f]{40}')
           for ref, commit in refs.items()):
        raise ValueError('引用或提交格式错误')
    path = Path(path).absolute()
    if not path.is_file() or path.resolve() != path:
        raise ValueError('仅接受本地普通文件')
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        env = dict(PATH=os.environ['PATH'], HOME=str(root), GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM='1', GIT_NO_REPLACE_OBJECTS='1', GIT_TERMINAL_PROMPT='0')
        def git(*args):
            cmd = ['git','-c','core.hooksPath=/dev/null','-c','protocol.allow=never',
                   '-c','protocol.file.allow=always','-c','gc.auto=0',*args]
            return subprocess.check_output(cmd, cwd=root, env=env, text=True,
                                           stderr=subprocess.PIPE, timeout=120).strip()

        archive = root / 'recovery.bundle'
        digest = hashlib.sha256()
        with path.open('rb') as source, archive.open('xb') as dest:
            for block in iter(lambda: source.read(1024 * 1024), b''):
                digest.update(block)
                dest.write(block)
        if digest.hexdigest() != expected['sha256']:
            raise ValueError('归档摘要变化')
        git('init','--bare','--template=','-q')
        for ref in refs:
            git('check-ref-format', ref)
        git('bundle','verify',str(archive))
        heads = [line.split(' ', 1) for line in git('bundle','list-heads',str(archive)).splitlines()]
        if len(heads) != len(refs) or {name: oid for oid, name in heads} != refs:
            raise ValueError('归档引用缺失或发生变化')
        git('fetch','--no-auto-maintenance','--no-tags','--no-write-fetch-head',str(archive),
            *(f'{ref}:refs/restored/{i}' for i, ref in enumerate(refs)))
        if os.path.lexists(root / 'objects/info/alternates'):
            raise ValueError('恢复依赖外部对象库')
        git('fsck','--strict','--full','--no-dangling')
        for i, commit in enumerate(refs.values()):
            if git('rev-parse','--verify',f'refs/restored/{i}^{{commit}}') != commit:
                raise ValueError('还原提交不匹配')
        head = refs[expected['head']]
        git('merge-base','--is-ancestor',expected['base'],head)
        tree = git('rev-parse',head+'^{tree}')
        return dict(sha256=digest.hexdigest(), archive_bytes=archive.stat().st_size, tree=tree,
                    verified_refs=len(refs), head=head, base=expected['base'],
                    actual_reclaimed_bytes=0, activation=False)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('python3 checks/bundle_restore.py PATH < manifest.json')
    try:
        print(json.dumps(verify(sys.argv[1], json.load(sys.stdin, object_pairs_hook=unique_object))))
    except (ValueError, OSError, subprocess.SubprocessError, RecursionError):
        raise SystemExit('未能独立恢复全部引用，请保留原件并核对归档、基线和依赖') from None
