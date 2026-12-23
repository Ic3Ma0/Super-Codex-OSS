"""Black-box entry tests. All subprocesses use a temporary HOME and local fixtures."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid

from agent_dispatch import smart


SOURCE = Path(smart.__file__).resolve().parents[1]
OWNER = str(uuid.UUID(int=123))
PLAN = ['--goal', '修改欢迎标题', '--accept', '标题显示松果手记，其他内容不变', '--scope', 'title.txt']

# Loaded before the actual entry script, including after native exec or a
# switch to the project's Python interpreter. The source manifests are real.
GUARD = r'''
import hashlib, os, sys, traceback, uuid
from pathlib import Path

try:
    home = Path.home()
    trace = home / 'trace'
    legacy = Path(os.environ['STUB_NATIVE'])
    root = Path(os.environ['TEST_CORE'])

    def log(name):
        with trace.open('a') as handle:
            print(name, file=handle)

    def deny(*args, **kwargs):
        traceback.print_stack()
        log('forbidden')
        os._exit(93)

    def guard(event, args):
        if event.startswith('socket.'):
            deny()
        if event == 'subprocess.Popen' and str(args[0]) not in ('git', '/usr/bin/git', str(legacy)):
            deny()
    sys.addaudithook(guard)

    sys.path.insert(0, str(root))
    from agent_dispatch import board, board_index, desktop, route_channel as channel
    sys.path.pop(0)
    assert Path(channel.__file__).resolve().is_relative_to(root)
    desktop.connect = channel.inspect_idle = deny
    desktop.compactions = lambda *args: 0
    board.automatic = lambda *args, **kwargs: None
    board_index.executable = lambda: legacy

    def create(cwd, readonly):
        assert not readonly and Path(cwd).resolve().is_relative_to(home / '.codex/worktrees')
        log('create')
        return str(uuid.uuid4())

    def submit(thread, cwd, readonly, previous, nonce, prompt, schema, authorize):
        assert not readonly and previous is None and 'title.txt' in prompt
        authorize()
        title = Path(cwd) / 'title.txt'
        assert title.resolve().is_relative_to(home / '.codex/worktrees')
        assert title.read_text() == 'Welcome\n'
        title.write_text('松果手记\n')
        log('submit')
        return str(uuid.uuid4())

    def read(thread, cwd, turn, nonce, readonly, **kwargs):
        assert turn and not readonly and kwargs['expected_previous'] is None
        log('read')
        body = (Path(cwd) / 'title.txt').read_bytes()
        file = dict(path='title.txt', sha256=hashlib.sha256(body).hexdigest(), mode='100644')
        return dict(turn=turn, result=dict(status='ready', evidence='title.txt updated',
                    checks='read title.txt, expected exact title', scenarios='reopened title matches', files=[file]))

    channel.create, channel.submit, channel.read = create, submit, read
except BaseException:
    traceback.print_exc()
    os._exit(94)
'''


class SmartEntry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = tempfile.TemporaryDirectory()
        cls.addClassCleanup(base.cleanup)
        cls.base = Path(base.name).resolve()
        cls.core = cls.base / 'Super-Codex'
        cls.active = cls.core / '.git/smart-routing/active.json'
        cls.active.parent.mkdir(parents=True)
        (cls.core / 'agent_dispatch').mkdir()
        for name in smart.sources(SOURCE):
            shutil.copyfile(SOURCE / name, cls.core / name)
        (cls.core / 'agent_dispatch/search').mkdir()
        for name in ('schema.sql', 'query.sql'):
            shutil.copyfile(SOURCE / 'agent_dispatch/search' / name, cls.core / 'agent_dispatch/search' / name)
        cls.guard = cls.base / 'guard'
        cls.guard.mkdir()
        (cls.guard / 'sitecustomize.py').write_text(GUARD)
        cls.original = cls.base / 'original/super-codex'
        cls.original.parent.mkdir()
        cls.original.write_text('#!/bin/sh\necho legacy >> "$HOME/trace"\nexit 81\n')
        cls.original.chmod(0o700)
        cls.launcher = cls.base / 'bin/super-codex'
        cls.launcher.parent.mkdir()
        sha = hashlib.sha256(cls.original.read_bytes()).hexdigest()
        flags = f"-X 'main.home={cls.core}' -X 'main.original={cls.original}' -X main.sha={sha}"
        env = dict(PATH=os.environ['PATH'], HOME=str(cls.base), TMPDIR=str(cls.base),
                   GOPROXY='off', GOTOOLCHAIN='local', GOENV='off', GOCACHE=str(cls.base / 'go-cache'))
        subprocess.run(['go', 'build', '-buildvcs=false', '-ldflags', flags, '-o', cls.launcher,
                        SOURCE / 'cmd/smart-launch/main.go'], cwd=cls.base, env=env, check=True, timeout=120)

    def setUp(self):
        self.home = self.base / str(uuid.uuid4())
        self.home.mkdir()
        self.repo = self.base / str(uuid.uuid4())
        self.repo.mkdir()
        self.env = dict(PATH='/usr/bin:/bin', HOME=str(self.home), TMPDIR=str(self.home),
                        CODEX_HOME=str(self.home / '.codex'), CODEX_THREAD_ID=OWNER,
                        STUB_NATIVE=str(self.original), TEST_CORE=str(self.core),
                        PYTHONPATH=str(self.guard), PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1')
        self.git('init', '-q')
        (self.repo / 'title.txt').write_text('Welcome\n')
        self.git('add', 'title.txt')
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=test@invalid', 'commit', '-qm', 'baseline')
        self.common = self.repo / '.git'
        self.ledger = self.common / 'agent-dispatch.sqlite3'
        self.invoke('init', python=True)
        self.config = dict(sources=smart.sources(self.core), generic=True, generic_since=2**40,
                           allow=[smart.identity(self.common)], projects={})
        self.select()

    def select(self):
        self.active.write_text(json.dumps(self.config))

    def git(self, *args):
        return subprocess.check_output(['git', '-c', 'core.hooksPath=/dev/null',
                                        '-c', 'commit.gpgsign=false', *args],
                                       cwd=self.repo, env=self.env, text=True, timeout=10).strip()

    def trace(self):
        path = self.home / 'trace'
        return path.read_text().splitlines() if path.exists() else []

    def invoke(self, *args, code=0, python=False, native=False, adapter=False, actor=OWNER):
        entry = self.repo / 'tools/dispatch.py' if adapter else self.core / 'dispatch.py'
        command = [self.launcher] if native else [sys.executable, '-B', entry]
        env = dict(self.env, CODEX_THREAD_ID=actor)
        if python:
            env['SUPER_CODEX_CORE'] = 'python'
        proc = subprocess.run([*command, *args], cwd=self.repo, env=env, capture_output=True,
                              text=True, timeout=20, stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, code, (args, proc.stderr, proc.stdout))
        self.assertNotIn('forbidden', self.trace())
        if code in (0, 2):
            return json.loads(proc.stdout)
        return proc.stderr

    def append(self, **event):
        with closing(sqlite3.connect(self.ledger)) as db, db:
            db.execute('INSERT INTO events(id,data) VALUES(?,?)', (event['id'], json.dumps(event)))

    def snapshot(self):
        return {str(p.relative_to(self.common)): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest())
                for p in self.common.rglob('*') if p.is_file()}

    def pilot(self, **changes):
        from agent_dispatch import runtime
        from unittest.mock import patch
        with patch.object(runtime.index, 'executable', return_value=self.original):
            pin = dict(release=runtime.manifest(self.common, 'agent'), readonly=False,
                       routing='off', review='off', resources='off', learning='off')
        pin.update(changes)
        target = self.common / 'agent-pilot.json'
        target.write_text(json.dumps(pin))
        return target

    def test_pilot_readonly_and_ledger_drift_stop_smart_writes(self):
        for flags in (dict(native=True), dict(python=True), {}):
            self.pilot(readonly=True)
            before = self.snapshot()
            self.invoke('plan', 'frozen', *PLAN, '--send', '--wait', '0', code=1, **flags)
            self.invoke('route-status', **flags)
            self.assertEqual(self.snapshot(), before)
        self.pilot()
        shutil.copyfile(self.ledger, self.home / 'replacement')
        (self.home / 'replacement').replace(self.ledger)
        self.invoke('plan', 'frozen', *PLAN, code=1)
        self.assertEqual(self.trace(), [])

    def test_revoke_settlement_is_bound_to_ledger_identity(self):
        self.invoke('plan','pause',*PLAN,'--risk','decision','--send','--wait','0',code=2)
        self.assertEqual(self.invoke('route-revoke','pause')['phase'],'revoked')
        original=self.ledger.rename(self.ledger.with_suffix('.original'))
        shutil.copyfile(original,self.ledger)
        before=self.ledger.read_bytes()
        self.assertIn('代际',self.invoke('route-revoke','pause','--settle',native=True,code=1))
        self.assertEqual(self.ledger.read_bytes(),before)
        self.ledger.rename(self.ledger.with_suffix('.restored'))
        original.rename(self.ledger)
        self.assertEqual(self.invoke('route-revoke','pause','--settle')['phase'],'closed')

    def test_pilot_changed_during_wait_stops_resume_but_allows_revocation(self):
        self.pilot()
        self.invoke('plan', 'waiting', *PLAN, '--send', '--wait', '0', native=True, code=2)
        path = self.pilot(resources='shadow')
        self.assertFalse(self.invoke('route-status', 'waiting')['active_authorization'])
        self.invoke('route-resume', 'waiting', code=1)
        path.rename(self.home / 'withdrawn')
        self.invoke('route-resume', 'waiting', code=1)
        self.invoke('route-revoke', 'waiting', native=True)
        self.assertEqual(self.trace(), ['create', 'submit'])

    def test_inherited_writer_pin_must_not_be_replaced_or_removed(self):
        original = self.pilot()
        self.env['SUPER_CODEX_PIN'] = hashlib.sha256(original.read_bytes()).hexdigest()
        self.pilot(resources='shadow')
        for iteration in range(2):
            if iteration:
                original.rename(self.home / 'withdrawn')
            before = self.snapshot()
            for flags in (dict(native=True), dict(python=True), {}):
                self.invoke('plan', 'stale', *PLAN, '--send', '--wait', '0', code=1, **flags)
            self.assertEqual(self.snapshot(), before)
            self.assertEqual(self.trace(), [])

    def test_accepted_route_cannot_resume_after_pilot_change(self):
        self.pilot()
        args = ['plan', 'stale', *PLAN, '--send', '--wait', '0']
        self.invoke(*args, code=2)
        self.assertEqual(self.invoke('route-resume', 'stale')['phase'], 'accepted')
        self.pilot(resources='shadow')
        self.assertEqual(self.invoke('route-status', 'stale')['next'], 'stop')
        self.invoke('route-resume', 'stale', native=True, code=1)
        self.invoke(*args, python=True, code=1)
        self.assertEqual(self.trace(), ['create', 'submit', 'read'])

    def test_pilot_cannot_be_rebound_during_a_write(self):
        from agent_dispatch import runtime
        from unittest.mock import patch
        path = self.pilot()
        with patch.dict(os.environ, self.env, clear=True), patch.object(runtime.index, 'executable', return_value=self.original):
            runtime.guard(self.common, 'agent', 'deliver')
            self.pilot(resources='shadow')
            with self.assertRaises(SystemExit):
                runtime.guard(self.common, 'agent', 'deliver')
            path.rename(self.home / 'removed')
            with self.assertRaises(SystemExit):
                runtime.guard(self.common, 'agent', 'deliver')

    def test_pilot_conflicting_keys_cannot_enable_a_send(self):
        path = self.pilot()
        path.write_text('{"readonly":true,' + path.read_text()[1:])
        before = self.snapshot()
        self.invoke('plan', 'blocked', *PLAN, '--send', '--wait', '0', code=1)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.trace(), [])

    def test_pilot_enforced_policy_cannot_be_skipped_by_smart(self):
        for feature in ('routing', 'review'):
            self.pilot(**{feature: 'enforce'})
            self.invoke('plan', 'blocked', *PLAN, code=1)
        self.assertEqual(self.trace(), [])

    def test_status_and_selection_are_project_local_and_read_only(self):
        initial = self.snapshot()
        for flags in ({}, dict(python=True), dict(native=True)):
            self.assertTrue(self.invoke('route-status', **flags)['enabled'])
        self.config['allow'] = []
        self.select()
        self.assertFalse(self.invoke('route-status', native=True)['enabled'])
        self.config['generic_since'] = 0
        self.select()
        self.assertTrue(self.invoke('route-status', native=True)['enabled'])
        self.active.rename(self.home / 'saved.json')
        self.assertFalse(self.invoke('route-status')['enabled'])
        self.assertEqual(self.snapshot(), initial)
        self.assertEqual(self.trace(), [])

    def test_legacy_plan_send_resume_and_rollback(self):
        self.active.rename(self.home / 'disabled.json')
        planned = self.invoke('plan', 'old', '--base', 'HEAD', *PLAN, python=True)
        self.assertEqual(planned['state'], 'planned')
        self.select()
        waiting = self.invoke('send', 'old', '--wait', '0', native=True, code=2)
        self.assertEqual(waiting['phase'], 'waiting')
        before = self.snapshot()
        status = self.invoke('route-status', 'old', python=True)
        self.assertEqual(status['turn'], waiting['turn'])
        self.assertEqual(before, self.snapshot())
        saved = self.home / 'saved.json'
        self.active.rename(saved)
        self.assertFalse(self.invoke('route-status', 'old')['enabled'])
        self.invoke('route-resume', 'old', '--wait', '0', code=1)
        self.invoke('tasks', native=True, code=81)
        self.assertEqual(before, self.snapshot())
        saved.rename(self.active)
        result = self.invoke('route-resume', 'old', '--wait', '0')
        self.assertEqual((result['phase'], result['next']), ('accepted', 'project_acceptance'))
        self.assertEqual((self.repo / 'title.txt').read_text(), 'Welcome\n')
        self.assertTrue(self.invoke('send', 'old', '--wait', '0', native=True)['duplicate'])
        self.assertEqual(self.trace(), ['create', 'submit', 'legacy', 'read'])

    def test_waiting_activation_retries_match_original_parameters(self):
        self.append(id='prior', state='done', scope=[], goal='inspect', accept='checked')
        planned = self.invoke('plan', 'next', '--after', 'prior', *PLAN, python=True)
        self.assertEqual(planned['state'], 'waiting')
        command = ['activate', 'next', '--send', '--base', 'HEAD', '--wait', '0',
                   '--request-id', 'activation', '--risk', 'low', '--reason', 'chosen baseline']
        first = self.invoke(*command, python=True, code=2)
        retry = self.invoke(*command, native=True, code=2)
        self.assertTrue(retry['duplicate'])
        self.assertEqual(first['dispatch_id'], retry['dispatch_id'])
        self.invoke(*command[:-1], 'changed reason', code=1)
        self.assertEqual(self.trace(), ['create', 'submit'])

    def test_queue_receipt_shared_across_entry_points(self):
        cmd = ['plan', 'draft', *PLAN, '--request-id', 'plan.1']
        first = self.invoke(*cmd, native=True)
        self.assertEqual(first['state'], 'planned')
        initial = self.ledger.read_bytes()
        self.invoke('plan', 'different', *PLAN, '--request-id', 'plan.1', python=True, code=1)
        self.invoke('send', 'draft', '--request-id', 'plan.1', code=1)
        self.invoke(*cmd, '--risk', 'high', code=1)
        second = self.invoke(*cmd, python=True)
        self.assertTrue(second['replayed'])
        self.assertEqual(second['current_state'], 'planned')
        self.assertEqual(self.ledger.read_bytes(), initial)
        self.assertEqual(self.trace(), [])
        self.assertEqual(self.invoke('send', 'draft', '--wait', '0', code=2)['phase'], 'waiting')
        self.invoke(*cmd, code=1)
        self.assertEqual(self.trace(), ['create', 'submit'])

    def test_activate_replays_own_receipt_without_second_transition(self):
        self.append(id='prior', state='done', scope=[], goal='inspect', accept='checked')
        self.invoke('plan', 'next', '--after', 'prior', *PLAN, '--request-id', 'pending')
        cmd = ['activate', 'next', '--base', 'HEAD']
        self.invoke(*cmd, '--request-id', 'pending', code=1)
        self.invoke(*cmd, '--request-id', 'activate1')
        reply = self.invoke(*cmd, '--request-id', 'activate1', native=True)
        self.assertTrue(reply['replayed'])
        self.assertEqual(reply['current_state'], 'planned')
        self.invoke('plan', 'other', *PLAN, '--request-id', 'activate1', code=1)
        self.assertEqual(self.trace(), [])

    def test_queue_rejects_superseded_version_and_conflicting_ids(self):
        self.env.update(CODEX_REQUEST_ID='q1', CODEX_EXPECTED_VERSION='17')
        before = self.ledger.read_bytes()
        self.invoke('plan', 'old', *PLAN, code=1)
        self.invoke('plan', 'stale', *PLAN, '--send', '--wait', '0', code=1)
        self.env['CODEX_EXPECTED_VERSION'] = '0'
        self.invoke('plan', 'other', *PLAN, '--request-id', 'q2', native=True, code=1)
        self.assertEqual(before, self.ledger.read_bytes())
        self.assertEqual(self.trace(), [])
        self.invoke('plan', 'ok', *PLAN)
        self.assertTrue(self.invoke('plan', 'ok', *PLAN, native=True)['replayed'])

    def test_smart_waiting_for_decision_resumes_only_verified_review(self):
        self.invoke('plan', 'title', *PLAN, '--send', '--wait', '0', code=2)
        accepted = self.invoke('route-resume', 'title')
        self.assertEqual(accepted['phase'], 'accepted')
        block = ['blocked', 'title', 'pending', '--needs-user', 'Blue?', '--request-id', 'waiting1']
        first = self.invoke(*block, native=True)
        self.assertEqual(first['needs_user'], 'Blue?')
        self.assertTrue(self.invoke(*block, python=True)['replayed'])
        self.assertEqual(self.invoke('route-resume', 'title')['next'], 'decision')
        self.assertEqual(self.invoke('route-status', 'title')['next'], 'decision')
        self.invoke('done', 'title', 'ignore', code=1)
        resume = ['resume', 'title', 'Blue approved', '--request-id', 'resume1']
        self.invoke(*resume, actor=str(uuid.uuid4()), code=1)
        title = Path(accepted['directory'])/'title.txt'
        saved = title.read_bytes()
        title.write_text('different')
        self.invoke(*resume, native=True, code=1)
        title.write_bytes(saved)
        reviewed = self.invoke(*resume, native=True)
        self.assertEqual(reviewed['state'], 'review')
        self.assertNotIn('needs_user', reviewed)
        self.assertEqual(reviewed['smart_proof'], first['smart_proof'])
        self.assertEqual(self.invoke(*block)['current_state'], 'review')
        self.assertTrue(self.invoke(*resume, python=True)['replayed'])
        self.assertEqual(self.invoke('route-status', 'title')['next'], 'project_acceptance')
        self.assertEqual(self.trace(), ['create', 'submit', 'read'])

    def test_new_plan_without_send_has_no_manual_binding_escape(self):
        planned = self.invoke('plan', 'planned', *PLAN, native=True)
        self.assertEqual(planned['state'], 'planned')
        self.assertNotIn('request', planned)
        self.assertEqual(self.trace(), [])
        before = self.ledger.read_bytes()
        for flags in (dict(native=True), dict(python=True)):
            self.invoke('bind', 'planned', str(uuid.uuid4()), '.', code=1, **flags)
            self.invoke('prompt', 'planned', code=1, **flags)
        self.assertEqual(self.ledger.read_bytes(), before)
        self.assertEqual(self.trace(), [])
        self.assertEqual(self.invoke('send', 'planned', '--wait', '0', code=2)['phase'], 'waiting')
        self.assertEqual(self.trace(), ['create', 'submit'])

    def test_duplicate_or_downgraded_decision_risk_is_rejected(self):
        before = self.ledger.read_bytes()
        for override in (['--risk', 'low'], ['--risk=low']):
            self.invoke('plan', 'duplicate', *PLAN, '--risk', 'decision', *override,
                        '--send', '--wait', '0', native=True, code=1)
        self.assertEqual(self.ledger.read_bytes(), before)
        self.invoke('plan', 'choose', *PLAN, '--risk', 'decision', native=True)
        before = self.ledger.read_bytes()
        self.invoke('send', 'choose', '--risk', 'high', '--wait', '0', python=True, code=1)
        self.assertEqual(self.ledger.read_bytes(), before)
        hold = self.invoke('send', 'choose', '--wait', '0', native=True, code=2)
        self.assertEqual((hold['phase'], hold['decision']['next']), ('hold', 'decision'))
        self.assertEqual(self.trace(), [])

    def test_revoked_unsent_plan_is_closed_and_never_sent(self):
        self.invoke('plan', 'withdraw', *PLAN, native=True)
        self.assertEqual(self.invoke('route-revoke', 'withdraw', native=True)['phase'], 'closed')
        self.invoke('send', 'withdraw', '--wait', '0', native=True, code=1)
        status = self.invoke('route-status', 'withdraw')
        self.assertEqual(status['project_state'], 'cancel')
        self.assertNotIn('send', status['next'])
        self.assertEqual(self.trace(), [])

    def test_wrong_role_and_unverified_binding_cannot_call_channel(self):
        self.append(id='bound', state='planned', scope=['title.txt'], goal='title', accept='check',
                    route='new', thread=str(uuid.uuid4()), base=self.git('rev-parse', 'HEAD'))
        before = self.ledger.read_bytes()
        self.invoke('plan', 't', *PLAN, '--send', '--wait', '0', actor=str(uuid.uuid4()), native=True, code=1)
        self.invoke('send', 'bound', '--wait', '0', code=1)
        self.invoke('bind', 'bound', 'other', '.', '--send', native=True, code=1)
        self.assertEqual(self.ledger.read_bytes(), before)
        self.assertEqual(self.trace(), [])

    def test_invalid_selection_cannot_fall_back_to_legacy_send(self):
        self.config['sources']['dispatch.py'] = '0' * 64
        self.select()
        for native in (True, False):
            self.invoke('plan', 't', *PLAN, '--send', '--wait', '0', native=native, code=1)
        self.assertEqual(self.trace(), [])

    def test_mobile_adapter_and_native_prefix_share_one_ledger(self):
        tools = os.getenv('SC_TEST_MOBILE_TOOLS')
        if not tools:
            # Never discover or import code from a neighboring project.
            tools = self.home / 'fixture'
            (tools / 'device_tests').mkdir(parents=True)
            (tools / 'dispatch.py').write_text(
                "import sys, os\nsys.path.insert(0, os.environ['TEST_CORE'])\n"
                "from dispatch_project import Mobile\nfrom agent_dispatch.cli import main\nmain(Mobile)\n")
            (tools / 'dispatch_project.py').write_text(
                "from agent_dispatch.policy import Policy\nclass Mobile(Policy):\n"
                "    prefix='mobile'\n    env='MOBILE'\n")
            for name in ('simulator_delivery.py', 'device_tests/drivers.py', 'device_tests/evidence.py'):
                (tools / name).write_text('# isolated adapter fixture\n')
        for name in (*smart.ADAPTER, 'device_tests/drivers.py', 'device_tests/evidence.py'):
            dest = self.repo / 'tools' / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(tools) / name, dest)
        self.ledger = self.ledger.rename(self.common / 'mobile-dispatch.sqlite3')
        self.assertFalse(self.invoke('route-status', adapter=True)['enabled'])
        self.config['projects'][smart.identity(self.common)] = dict(
            adapter=smart.adapter(self.repo), ledger=smart.identity(self.ledger))
        self.select()
        before = self.snapshot()
        for args, flags in (([], dict(adapter=True)), (['--prefix', 'mobile'], dict(native=True)), ([], dict(native=True))):
            with self.subTest(args=args, flags=flags):
                status = self.invoke(*args, 'route-status', **flags)
                self.assertEqual((status.get('project'), status['enabled']), ('mobile', True))
        self.assertEqual(self.snapshot(), before)
        args = ['plan', 'mobile', '--readonly', '--goal', 'test', '--accept', 'ok', '--request-id', 'mobile1']
        self.invoke(*args, native=True)
        self.invoke('plan', 'mobile-new', *args[2:], adapter=True, code=1)
        self.assertTrue(self.invoke(*args, adapter=True)['replayed'])
        self.invoke('route-revoke', 'mobile', adapter=True)
        frozen = self.common / 'mobile-pilot.json'
        frozen.write_text('{"readonly":true}')
        before = self.snapshot()
        for flags in (dict(native=True), dict(adapter=True)):
            self.invoke('plan', 'title', *PLAN, '--send', '--wait', '0', code=1, **flags)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.trace(), [])
        frozen.rename(self.home / 'frozen')
        waiting = self.invoke('plan', 'title', *PLAN, '--send', '--wait', '0', native=True, code=2)
        self.assertEqual(self.invoke('route-status', 'title', adapter=True)['dispatch_id'], waiting['dispatch_id'])
        self.invoke('--prefix', 'agent', 'send', 'title', native=True, code=1)
        from agent_dispatch import runtime
        from unittest.mock import patch
        with patch.object(runtime.index, 'executable', return_value=self.original):
            pin = dict(release=runtime.manifest(self.common, 'mobile'), readonly=False,
                       routing='off', review='enforce', resources='off', learning='off')
        frozen.write_text(json.dumps(pin))
        self.assertEqual(self.invoke('route-status', 'title', native=True)['next'], 'stop')
        self.assertEqual(self.invoke('route-revoke', 'title', native=True)['phase'], 'revoked')
        self.assertEqual(self.invoke('route-revoke', 'title', adapter=True)['phase'], 'revoked')
        self.assertEqual(self.trace(), ['create', 'submit'])
        (self.repo / 'tools/dispatch_project.py').write_text('# changed adapter\n')
        self.invoke('--prefix', 'mobile', 'route-status', native=True, code=1)
