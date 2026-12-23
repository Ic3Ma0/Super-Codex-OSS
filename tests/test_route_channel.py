"""No real socket, account, workspace, tool call or model is used."""
from contextlib import contextmanager
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

from agent_dispatch import route_channel as channel


def obj(**fields):
    return dict(type='object', properties=fields, required=list(fields), additionalProperties=False)


TEXT = dict(type='string')
SCHEMA = obj(verdict=dict(type='string', enum=['ok', 'change']),
             checks=dict(type='array', items=obj(evidence=TEXT)))
RESULT = dict(verdict='ok', checks=[dict(evidence='verified')])


class Server:
    def __init__(self, cwd):
        self.log, self.history = [], []
        self.account = 'chatgpt'
        self.user = 'test1'
        self.unindexed = False
        self.key = str(uuid.uuid4())
        self.thread = dict(id=self.key, sessionId=self.key, originator='agent_dispatch',
                           modelProvider='openai', source='vscode', cwd=cwd, ephemeral=False,
                           environments=[dict(environmentId='local', cwd=cwd, runtimeWorkspaceRoots=[cwd])],
                           canAcceptDirectInput=True, status=dict(type='idle'), turns=[], preview='')
        self.queue = dict(data=[])
        self.sandbox = {}
        self.lost, self.archived = False, False
        self.listed = {}

    @contextmanager
    def connect(self):
        yield self.request

    def request(self, method, **params):
        self.log.append((method, params))
        if 'threadId' in params:
            assert params['threadId'] == self.key
        if method == 'account/read':
            assert params == dict(refreshToken=False)
            return dict(account=dict(type=self.account, user=self.user))
        if method in ('thread/start', 'thread/resume'):
            self.thread.update(status=dict(type='idle'), canAcceptDirectInput=True)
            policy = dict(type='readOnly', networkAccess=False)
            if params['sandbox'] == 'workspace-write':
                policy.update(type='workspaceWrite', writableRoots=[],
                              excludeSlashTmp=True, excludeTmpdirEnvVar=True)
            policy.update(self.sandbox)
            return dict(thread=self.thread, cwd=self.thread['cwd'], approvalPolicy='never',
                        modelProvider='openai', sandbox=policy)
        if method == 'thread/read':
            return dict(thread=dict(self.thread, turns=self.history if params['includeTurns'] else []))
        if method == 'thread/list':
            if params['archived']:
                return dict(data=[self.thread] if self.archived else [])
            assert params == dict(includedThreadIds=[self.key], limit=1, archived=False,
                                  currentAccountOnly=True, sourceKinds=['vscode'])
            row = dict(self.thread, canAcceptDirectInput=None)
            row.update(self.listed)
            return dict(data=[] if self.archived or self.unindexed else [row])
        if method == 'thread/queue/list':
            return self.queue
        if method == 'thread/turns/list':
            assert not self.unindexed, '未入索引前不应请求 turn 历史'
            assert params['limit'] == 1 and params['sortDirection'] == 'desc'
            offset = int(params.get('cursor') or 0)
            rows = copy.deepcopy(self.history[offset:offset+1])
            if params['itemsView'] == 'notLoaded' and rows:
                rows[0].update(items=[], itemsView='notLoaded')
            return dict(data=rows, nextCursor=str(offset+1) if offset+1 < len(self.history) else None)
        if method == 'turn/start':
            user = dict(type='userMessage', clientId=params['clientUserMessageId'], content=params['input'])
            answer = dict(type='agentMessage', phase='final_answer', text=json.dumps(RESULT))
            turn = dict(id=str(uuid.uuid4()), status='completed', items=[user, answer], itemsView='full')
            self.history.insert(0, turn)
            self.unindexed = False
            if self.lost:
                raise TimeoutError('response lost')
            return dict(turn=dict(id=turn['id'], status='inProgress'))
        raise AssertionError(method)

    def authorize(self):
        self.log.append(('authorized', {}))

    def unload(self):
        self.thread.update(status=dict(type='notLoaded'), canAcceptDirectInput=None)

    def methods(self):
        return [m for m, _ in self.log]


class RouteChannel(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cwd = str(Path(temp.name).resolve())
        self.server = Server(self.cwd)
        self.thread = self.server.key
        socket = patch.object(channel.desktop, 'connect', self.server.connect)
        socket.start()
        self.addCleanup(socket.stop)
        credentials = patch.dict(channel._fresh, {}, clear=True)
        credentials.start()
        self.addCleanup(credentials.stop)

    def submit(self, previous=None, nonce='unique', readonly=True, authorize=None):
        return channel.submit(self.thread, self.cwd, readonly, previous, nonce, 'review',
                              SCHEMA, authorize or self.server.authorize)

    def read(self, turn=None, nonce='unique', readonly=True):
        return channel.read(self.thread, self.cwd, turn, nonce, readonly)

    def test_review_protocol_and_unloaded_read(self):
        self.assertEqual(channel.create(self.cwd, True), self.thread)
        args = self.server.log[-1][1]
        self.assertNotIn('model', args)
        self.assertEqual(args['sandbox'], 'read-only')
        self.assertEqual(args['approvalPolicy'], 'never')
        self.assertEqual(args['config']['web_search'], 'disabled')
        for feature in ('multi_agent', 'multi_agent_v2', 'unified_exec', 'shell_tool',
                        'apps', 'plugins', 'hooks', 'memories'):
            self.assertIs(args['config']['features.' + feature], False)
        turn = self.submit()
        self.assertEqual(self.server.methods()[-2:], ['authorized', 'turn/start'])
        request = self.server.log[-1][1]
        self.assertEqual(request['clientUserMessageId'], 'unique')
        self.assertTrue(request['input'][0]['text'].startswith('unique\n'))
        self.assertEqual(request['sandboxPolicy'], dict(type='readOnly', networkAccess=False))
        self.assertEqual(request['approvalPolicy'], 'never')
        self.assertEqual(request['outputSchema'], SCHEMA)
        self.assertNotIn('model', request)
        self.server.unload()
        self.server.log.clear()
        channel.inspect_idle(self.thread, self.cwd, turn)
        self.assertEqual(self.read(turn), dict(turn=turn, result=RESULT))
        self.assertNotIn('thread/resume', self.server.methods())
        self.assertNotIn('turn/start', self.server.methods())

    def test_worker_restricted_resume_and_local_tools(self):
        channel.create(self.cwd, False)
        previous = self.submit(readonly=False)
        self.server.unload()
        turn = self.submit(previous, nonce='second', readonly=False)
        self.assertIn('thread/resume', self.server.methods())
        policy = self.server.log[-1][1]['sandboxPolicy']
        self.assertEqual(policy, dict(type='workspaceWrite', writableRoots=[], networkAccess=False,
                                      excludeTmpdirEnvVar=True, excludeSlashTmp=True))
        steps = self.server.history[0]['items']
        steps[1:1] = [dict(type='agentMessage', phase='commentary'),
                      dict(type='commandExecution', command='python3 -m unittest', cwd=self.cwd,
                           status='completed', source='agent'),
                      dict(type='fileChange', changes=[dict(path='src/label', kind=dict(type='add'))],
                           status='completed')]
        self.assertEqual(self.read(turn, 'second', readonly=False)['result'], RESULT)
        for replacement in [dict(status='declined'), dict(cwd='/'), dict(command='codex exec'),
                            dict(command='python3 tools/dispatch.py plan'), dict(pluginId='plugin')]:
            original = steps[2]
            steps[2] = dict(original, **replacement)
            with self.subTest(replacement=replacement), self.assertRaises(ValueError):
                self.read(turn, 'second', readonly=False)
            steps[2] = original
        steps[3]['changes'][0]['kind']['move_path'] = '../escape'
        with self.assertRaises(ValueError):
            self.read(turn, 'second', readonly=False)

    def test_never_start_outside_sandbox(self):
        for changes in (dict(type='dangerFullAccess'), dict(networkAccess=True),
                        dict(writableRoots=['/tmp']), dict(excludeSlashTmp=False),
                        dict(excludeTmpdirEnvVar=False)):
            self.server.sandbox = changes
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                channel.create(self.cwd, False)
            self.server.unload()
            with self.assertRaises(ValueError):
                self.submit(readonly=False)
        self.assertNotIn('turn/start', self.server.methods())

    def test_desktop_origin_requires_verified_version_and_stable_owner(self):
        self.server.thread.update(originator='Codex Desktop', cliVersion='0.180.0')
        channel.create(self.cwd, True)
        with patch.dict(self.server.thread, originator='agent_dispatch'), self.assertRaises(ValueError):
            self.submit()
        with patch.dict(self.server.thread, cliVersion='unknown'), self.assertRaises(ValueError):
            self.submit()
        self.assertNotIn('turn/start', self.server.methods())

    def test_chatgpt_only_and_identity(self):
        self.server.account = 'apiKey'
        for fn in [lambda: channel.create(self.cwd, True), self.read, self.submit]:
            with self.assertRaises(ValueError):
                fn()
        self.assertEqual(self.server.methods(), ['account/read'] * 3)
        self.server.account = 'chatgpt'
        channel.create(self.cwd, True)
        for changes in (dict(source='cli'), dict(originator='Codex Desktop'), dict(cwd='/'),
                        dict(hostId='remote'), dict(environments=[dict(hostId='remote')]),
                        dict(sessionId='other'), dict(ephemeral=True), dict(parentThreadId='parent'),
                        dict(forkedFromId='fork'), dict(attachedToThreadId='worker'),
                        dict(modelProvider='other'), dict(canAcceptDirectInput=False),
                        dict(status=dict(type='active', activeFlags=['waitingOnApproval']))):
            with self.subTest(changes=changes), patch.dict(self.server.thread, changes):
                with self.assertRaises(ValueError):
                    self.submit()
            self.server.listed = changes
            with self.assertRaises(ValueError):
                self.submit()
        self.server.listed = {}
        self.server.archived = True
        with self.assertRaises(ValueError):
            self.submit()
        self.assertNotIn('turn/start', self.server.methods())

    def test_queue_busy_revocation_and_late_race(self):
        channel.create(self.cwd, True)
        for q in [dict(data=[{}]), dict(data=[], nextCursor='q')]:
            self.server.queue = q
            self.assertIsNone(self.read())
            with self.assertRaises(ValueError):
                self.submit()
        self.server.queue = dict(data=[])
        self.server.thread.update(status=dict(type='active'))
        self.assertIsNone(self.read())
        with self.assertRaises(ValueError):
            self.submit()
        self.server.thread.update(status=dict(type='idle'))
        with self.assertRaises(ValueError):
            self.submit(authorize=lambda: False)
        channel.create(self.cwd, True)
        with self.assertRaises(PermissionError):
            self.submit(authorize=lambda: self.deny())
        channel.create(self.cwd, True)
        request = self.server.request

        def race(method, **params):
            result = request(method, **params)
            if method == 'thread/queue/list':
                self.server.queue = dict(data=[{}])
            return result

        self.server.request = race
        with self.assertRaises(ValueError):
            self.submit()
        self.assertNotIn('turn/start', self.server.methods())

    @staticmethod
    def deny():
        raise PermissionError('revoked')

    def test_fresh_unindexed_credential_and_live_direct_flag(self):
        self.server.unindexed = True
        with self.assertRaises(ValueError):
            self.submit()
        channel.create(self.cwd, True)
        channel.inspect_idle(self.thread, self.cwd, None)
        self.server.user = 'test2'
        with self.assertRaises(ValueError):
            self.submit()
        self.server.user = 'test1'
        with self.assertRaises(ValueError):
            self.submit(readonly=False)
        with patch.dict(self.server.thread, canAcceptDirectInput=None), self.assertRaises(ValueError):
            self.submit()
        with patch.dict(self.server.thread, preview='history'), self.assertRaises(ValueError):
            self.submit()
        with patch.dict(self.server.thread, environments=None), self.assertRaises(ValueError):
            self.submit()
        with patch('agent_dispatch.route_channel.os.getpid', return_value=-1), self.assertRaises(ValueError):
            self.submit()
        self.assertNotIn('turn/start', self.server.methods())
        turn = self.submit()
        self.assertEqual(self.read(turn)['result'], RESULT)
        self.assertNotIn(self.thread, channel._fresh)
        self.server.unindexed = True
        with self.assertRaises(ValueError):
            self.read(turn)

    def test_local_environment_extra_root_rejected(self):
        channel.create(self.cwd, True)
        self.server.thread['environments'][0]['runtimeWorkspaceRoots'].append('/tmp')
        with self.assertRaises(ValueError):
            self.submit()
        self.assertNotIn('turn/start', self.server.methods())

    def test_invalid_schema_and_nonce_rejected_before_start(self):
        for nonce, schema in [('bad\nnonce', SCHEMA), ('n', dict(SCHEMA, additionalProperties=True)),
                              ('n', obj(items=dict(type='array', items=dict(type='null'))))]:
            with self.subTest(nonce=nonce, schema=schema), self.assertRaises(ValueError):
                channel.submit(self.thread, self.cwd, True, None, nonce, 'review', schema,
                               self.server.authorize)
        self.assertEqual(self.server.log, [])

    def test_changed_message_body_and_duplicate_final(self):
        channel.create(self.cwd, True)
        turn = self.submit()
        row = self.server.history[0]
        user, final = row['items']
        with patch.dict(row, items=[user, final, final]), self.assertRaises(ValueError):
            self.read(turn)
        content = user['content'][0]
        with patch.dict(content, text=content['text'].replace('unique', 'alien')):
            with self.assertRaises(ValueError):
                self.read(turn)
        with patch.dict(content, text_elements=[{}]), self.assertRaises(ValueError):
            self.read(turn)

    def test_lost_reply_recovered_without_replay(self):
        channel.create(self.cwd, True)
        self.assertIsNone(self.read())
        self.server.lost = True
        with self.assertRaises(TimeoutError):
            self.submit()
        turn = self.server.history[0]['id']
        self.assertEqual(self.read(), dict(turn=turn, result=RESULT))
        self.assertIsNone(self.read(nonce='missing'))
        self.assertEqual(self.server.methods().count('turn/start'), 1)
        for kwargs in (dict(), dict(previous=turn), dict(previous='wrong', nonce='ok'),
                       dict(previous=turn, nonce='other', readonly=False)):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.submit(**kwargs)
        self.assertEqual(self.server.methods().count('turn/start'), 1)

    def test_two_phase_chain_and_latest_only(self):
        channel.create(self.cwd, True)
        first = self.submit()
        self.server.unload()
        second = self.submit(first, nonce='verdict')
        self.assertEqual(self.read(second, 'verdict'), dict(turn=second, result=RESULT))
        self.assertEqual(self.read(None, 'verdict')['turn'], second)
        with self.assertRaises(ValueError):
            self.read(first)
        with self.assertRaises(ValueError):
            self.read(second, 'verdict', False)
        with self.assertRaises(ValueError):
            self.submit(second, 'unique')
        prior = self.server.history[1]['items'][0]
        prior['clientId'] = 'verdict'
        prior['content'][0]['text'] = prior['content'][0]['text'].replace('unique', 'verdict')
        with self.assertRaises(ValueError):
            self.read(None, 'verdict')
        self.assertEqual(self.server.methods().count('turn/start'), 2)

    def test_bind_message_prompt_schema_and_previous_after_timeout(self):
        channel.create(self.cwd, True)
        first = self.submit()
        prompt = '核实差异。\n保留 "原始" 要求。'
        digest = hashlib.sha256(json.dumps(prompt, ensure_ascii=False, separators=(',', ':'),
                                           sort_keys=True).encode()).hexdigest()
        self.server.lost = True
        with self.assertRaises(TimeoutError):
            channel.submit(self.thread, self.cwd, True, first, 'final', prompt, SCHEMA,
                           self.server.authorize)
        latest = self.server.history[0]
        pin = dict(expected_prompt=digest, expected_previous=first, expected_schema=SCHEMA)

        def read(**overrides):
            return channel.read(self.thread, self.cwd, None, 'final', True, **dict(pin, **overrides))

        self.assertEqual(read(), dict(turn=latest['id'], result=RESULT))
        for changes in (dict(expected_previous=None), dict(expected_previous='other'),
                        dict(expected_prompt='wrong'), dict(expected_schema=TEXT)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                read(**changes)
        content = latest['items'][0]['content'][0]
        with patch.dict(content, text=content['text'] + ' '), self.assertRaises(ValueError):
            read()
        self.assertEqual(self.server.methods().count('turn/start'), 2)

    def test_only_authenticated_complete_and_unambiguous_items(self):
        channel.create(self.cwd, True)
        turn = self.submit()
        row = self.server.history[0]
        user, final = row['items']
        for changes in (dict(status='failed'), dict(status='interrupted'), dict(error={}),
                        dict(itemsView='summary'), dict(rootTurnId='unrelated'),
                        dict(items=[dict(user, clientId='other'), final]), dict(items=[final]),
                        dict(items=[user, user, final]), dict(items=[user]),
                        dict(items=[user, dict(final), final]),
                        dict(items=[user, dict(final, phase='commentary')]),
                        dict(items=[user, dict(final, questions=['approval'])]),
                        dict(items=[user, dict(final, moderation=dict(moderated=True))])):
            with self.subTest(changes=changes), patch.dict(row, changes), self.assertRaises(ValueError):
                self.read(turn)
        for tool in ('commandExecution', 'fileChange', 'subAgentActivity', 'collabAgentToolCall',
                     'mcpToolCall', 'dynamicToolCall', 'webSearch', 'functionCallOutput',
                     'enteredReviewMode', 'hookPrompt', 'plan', 'unknown'):
            with self.subTest(tool=tool), patch.dict(row, items=[user, dict(type=tool), final]):
                with self.assertRaises(ValueError):
                    self.read(turn)
        for text in ('{}', '[]', 'ok', '{"verdict":"ok","checks":[],"other":"x"}',
                     '{"verdict":"ok","verdict":"change","checks":[]}',
                     '{"verdict":"ok","checks":[{"evidence":"a","evidence":"b"}]}',
                     '{"verdict":"unknown","checks":[]}', '{"verdict":"ok","checks":[1]}',
                     '{"verdict":"ok","checks":[{"evidence":true}]}'):
            with self.subTest(text=text), patch.dict(final, text=text), self.assertRaises(ValueError):
                self.read(turn)


if __name__ == '__main__':
    unittest.main()
