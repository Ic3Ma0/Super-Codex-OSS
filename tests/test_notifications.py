"""No OS notifications are emitted by these tests."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import test_dispatch as fixtures
from agent_dispatch import notifications as notices


class NotificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.real_post = notices.post
        patch = mock.patch.object(notices, 'post')
        self.post = patch.start()
        self.addCleanup(patch.stop)
        self.task = dict(id='a', state='done', scope=['lib'], goal='今日进度',
                         simulators=dict(captures=dict(ios=1, experience=1, android=1)))

    def test_simulators_and_viewed_required(self):
        def fire(**fields):
            notices.committed(self.root, 'mobile', dict(self.task, **fields))
        fire(viewed=True)
        (self.root/'mobile-notifications.enabled').touch()
        fire()
        fire(viewed=True, state='review')
        fire(viewed=True, exempt='tools')
        fire(viewed=True, scope=[])
        fire(viewed=True, simulators={'captures':{'ios':1,'android':1}})
        self.post.assert_not_called()
        fire(viewed=True)
        fire(viewed=True)
        self.post.assert_called_once()
        self.assertIn('Android', self.post.call_args.args[0])
        fire(viewed=True, id='b', simulators={}, build_link={'provider':'a'})
        self.assertEqual(self.post.call_count, 2)

    def test_failed_os_submission_not_repeated(self):
        (self.root/'agent-notifications.enabled').touch()
        self.post.side_effect = OSError()
        with mock.patch('sys.stderr'):
            for _ in range(2):
                notices.committed(self.root, 'agent', self.task)
        self.post.assert_called_once()
        self.assertIn('unconfirmed', next(self.root.glob('agent-notice-*')).read_text())

    def test_untrusted_labels_are_arguments(self):
        with mock.patch.object(notices.subprocess, 'run') as run:
            label = '"; do shell script "false'
            self.real_post('title', label)
            argv = run.call_args.args[0]
            self.assertEqual(argv[-1], label)
            self.assertNotIn(label, argv[2])


class TransitionTests(unittest.TestCase):
    setUp = fixtures.DispatchContract.setUp
    worker_log = fixtures.DispatchContract.worker_log
    git = fixtures.DispatchContract.git
    fixture_env = fixtures.DispatchContract.fixture_env
    call_cli = fixtures.DispatchContract.call_cli
    revision = fixtures.DispatchContract.revision
    claim = fixtures.DispatchContract.claim

    def test_post_commit_only(self):
        patch = fixtures.FAKE.replace('mode = os.environ', """
from agent_dispatch import notifications
import sqlite3
# A Python mock cannot intercept native programs calling the OS notifier.
# Fail before entering either native write path if compatibility routing drifts.
def guard(event, args):
    if event == 'subprocess.Popen':
        binary, argv = args[:2]
        if Path(binary).name == 'osascript' or (Path(binary).name == 'boardsearch'
                and ('--needs-user' in argv or 'done' in argv)):
            raise AssertionError('native notification escaped the fixture')
sys.addaudithook(guard)
def fake(title, body):
    with sqlite3.connect(root/'.git/agent-dispatch.sqlite3') as db:
        state = json.loads(db.execute('select data from events order by rowid desc limit 1').fetchone()[0])['state']
    with (root.parent/'sent').open('a') as out:
        out.write(state+' '+body+chr(10))
notifications.post = fake
mode = os.environ""")
        with mock.patch.object(fixtures, 'FAKE', patch):
            sent = self.repo.parent/'sent'
            (self.repo/'.git/agent-notifications.enabled').touch()
            run = self.call_cli
            run('plan','a',*self.plan,'--scope','docs')
            run('bind','a','one',self.worker)
            self.claim('a')
            run('blocked','a','tests failing','--kind','test_blocked')
            run('resume','a','tests fixed')
            self.assertFalse(sent.exists())
            run('blocked','a','approval','--needs-user','是否授权？')
            run('resume','a','resolved')
            self.revision('result')
            run('review','a','tests passed')
            run('done','a','premature',error='未完整整合')
            self.assertEqual(sent.read_text().splitlines(), ['blocked a · 是否授权？'])
            run('deliver','a')
            run('done','a','verified')
            self.assertEqual(sent.read_text().splitlines(), ['blocked a · 是否授权？','done sample'])
