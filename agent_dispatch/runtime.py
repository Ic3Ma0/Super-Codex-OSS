"""Explicit release step. Normal commands never call the compiler."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import uuid

from . import board_index as index


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def status():
    path = index.binary()
    info = dict(path=str(path), version=path.parent.name, state='missing',
                disabled=os.getenv('SUPER_CODEX_CORE') == 'python')
    if os.path.lexists(path):
        info['state'] = 'invalid'
        if not path.is_symlink() and path.is_file() and os.access(path, os.X_OK):
            receipt = path.with_suffix('.sha256')
            info['sha256'] = checksum(path)
            if not receipt.exists():
                info['state'] = 'unverified'
            elif not receipt.is_symlink() and receipt.is_file() and receipt.read_bytes() == info['sha256'].encode():
                info['state'] = 'ready'
    if info['state'] != 'ready':
        info['next'] = 'python3 dispatch.py upgrade'
    failure = path.with_suffix('.failed')
    if failure.exists():
        info['last_upgrade_error'] = failure.read_text()[:160]
    return info


def upgrade():
    dest = index.binary()
    folder = dest.parent
    folder.mkdir(parents=True, exist_ok=True)
    failure = dest.with_suffix('.failed')
    with (folder/'upgrade.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            if status()['state'] == 'ready':
                return status()
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                candidate = Path(tmp)/dest.name
                for cmd in (['go','build','-buildvcs=false','-o',candidate,'.'],
                            ['go','test','./...'], [candidate,'core','--help']):
                    output = subprocess.check_output(cmd,cwd=index.MODULE,timeout=300)
                if not all(word in output.split() for word in (b'recover',b'resolve-fork',b'deliver')):
                    raise ValueError('核心命令校验失败')
                if index.binary()!=dest:
                    raise ValueError('构建期间源码变化')
                stamp = candidate.with_suffix('.sha256')
                stamp.write_text(checksum(candidate))
                if os.path.lexists(dest):
                    if dest.is_symlink() or not dest.is_file():
                        raise ValueError('目标不是常规程序')
                    os.link(dest, folder/('previous-'+uuid.uuid4().hex))
                os.replace(stamp,dest.with_suffix('.sha256'))
                os.replace(candidate,dest)
            failure.unlink(missing_ok=True)
            return status()
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            if isinstance(exc, subprocess.CalledProcessError) and exc.output:
                print(exc.output.decode(errors="replace")[-2500:])
            failure.write_text(str(exc)[:160])
            raise SystemExit('Go 核心升级失败，未切换到其他版本。'+str(exc)) from exc


def manifest(common, prefix):
    """Fingerprint one verified release, its Python shim and project adapter."""
    binary = index.executable()
    root = Path(__file__).resolve().parent
    files = [root.parent/'dispatch.py', root.parent/'readonly_release.py', *sorted(root.glob('*.py'))]
    if prefix == 'mobile':
        tools = common.parent/'tools'
        files += [tools/name for name in ('dispatch.py', 'dispatch_project.py', 'simulator_delivery.py')]
        files += sorted(p for p in (tools/'device_tests').rglob('*')
                        if p.is_file() and '__pycache__' not in p.parts)
    if any(p.is_symlink() or not p.is_file() for p in files):
        raise ValueError('适配文件缺失或类型异常')
    source = hashlib.sha256(''.join(checksum(p) for p in files).encode()).hexdigest()
    ledger = common / (prefix+'-dispatch.sqlite3')
    stat = ledger.stat()
    generation = hashlib.sha256(f'{ledger}/{stat.st_dev}/{stat.st_ino}'.encode()).hexdigest()
    return dict(core=checksum(binary), source=source, generation=generation, prefix=prefix)


READS = frozenset('health compare compare-plan observation inspection tasks task-status list brief watch unread dependency-graph '
                  'integration-plan integration-queue drift-diagnosis replan audit'.split())


def _load_pilot(common, prefix):
    """Read and verify a single snapshot without exporting a write capability."""
    path = common / (prefix+'-pilot.json')
    if not os.path.lexists(path):
        return None, ''

    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError()
        return value

    if path.is_symlink() or not path.is_file():
        raise ValueError()
    raw = path.read_bytes()
    pin = json.loads(raw, object_pairs_hook=unique)
    if (not isinstance(pin, dict) or pin.get('readonly') is not False
            or pin.get('release') != manifest(common, prefix)
            or any(pin.get(k) not in ('off', 'shadow', 'enforce')
                   for k in ('review','routing','learning','resources'))):
        raise ValueError()
    return pin, hashlib.sha256(raw).hexdigest()


def verified_pilot(common, prefix):
    pin, stamp = _load_pilot(common, prefix)
    previous = os.getenv('SUPER_CODEX_PIN', '')
    if previous and previous != stamp:
        raise ValueError('写入授权已变更或撤回')
    return pin, stamp


def guard(common, prefix, action):
    """A moved ledger or changed release can only be diagnosed, never silently repinned."""
    if action in READS:
        return
    try:
        _, stamp = verified_pilot(common, prefix)
        if stamp:
            os.environ['SUPER_CODEX_PIN'] = stamp
    except (KeyError, OSError, ValueError, TypeError, AttributeError):
        raise SystemExit('项目版本、适配或台账待核，仅可只读诊断') from None
