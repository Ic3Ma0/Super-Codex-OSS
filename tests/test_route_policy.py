import copy
import unittest

from agent_dispatch.route_policy import decide


class RoutePolicy(unittest.TestCase):
    def check(self, step, *, diff='', **fields):
        task = dict(id='t', goal='修正页标题', accept='排版正确')
        task.update(fields)
        before = copy.deepcopy(task)
        result = decide(task, diff=diff)
        self.assertEqual(result['next'], step, (task, diff, result))
        self.assertIsInstance(result['requires_review'], bool)
        if step not in ('decision', 'investigate'):
            self.assertIs(result['requires_review'], step == 'independent_review')
        self.assertTrue(result['reason'].strip())
        self.assertEqual(task, before)
        return result

    def test_local_changes_need_only_project_checks(self):
        for goal in ('删除一个多余提示', '去掉多余的按钮', '修改独立页面排版', '阅读页状态栏字体微调',
                     'Remove the redundant hint', 'Delete an extra label', 'Change the clock label',
                     'Rewrite the subtitle', 'Edit the author metadata', 'Adjust the blocked message'):
            with self.subTest(goal=goal):
                self.check('project_acceptance', goal=goal, scope=['lib'], paths=['lib/author.dart'])
        self.check('project_acceptance', scope=['lib/clock.dart'], paths=['lib/clock.dart'],
                   diff='@@ -1,2 +1,2 @@\n db.write(old)\n-Text("x")\n+Text("y")')
        self.check('project_acceptance', diff='+setState(() => showHint = false);')
        self.check('project_acceptance', goal='按确定的要求改标题，无需用户确认')
        self.check('project_acceptance', goal='更正错字，不需要用户决策')

    def test_pilot_tasks_reassessed_before_integration(self):
        title = dict(goal='将欢迎标题改成松果手记', accept='标题展示松果手记，其他内容不变',
                     scope=['index.html'])
        self.check('project_acceptance', **title)
        patch = ('diff --git a/index.html b/index.html\n--- a/index.html\n+++ b/index.html\n'
                 '@@ -1 +1 @@\n-<h1>Welcome</h1>\n+<h1>松果手记</h1>\n')
        self.check('project_acceptance', **title, paths=['index.html'], diff=patch)
        self.check('independent_review', **title, paths=['index.html'],
                   diff=patch + '+<script>localStorage.clear()</script>\n')
        self.check('independent_review', goal='修复本地存储回执在跨天后错误丢失的问题')

    def test_more_evidence_without_an_extra_reviewer(self):
        for change in (dict(risk='scenario'), dict(failed_rounds=1), dict(scope=['android', 'ios']),
                       dict(paths=['a', 'b']), dict(goal='重做滑动手势'), dict(goal='验证多入口兼容差异'),
                       dict(goal='Compare visual alternatives'), dict(goal='Fix swipe gesture')):
            self.check('scenario_check', **change)

    def test_high_risk_signals_in_either_language(self):
        for goal in ('状态丢失', '写入', '迁移', '授权', '凭据轮换', '互斥', '并发', '事务', '派单', '分叉',
                     '投递', '换班', '回执串单', '清理缓存', '回收工作树', '存储', '数据', '删除记录',
                     '授权撤销后的访问控制', '跨天打开时不能继续旧进度', '进度结束后次日重启仍出现继续进度',
                     '次日重新打开仍显示继续进度', '修正保存进度失败', '多进程竞争写盘', '丢失状态',
                     'state loss', 'atomic write', 'transaction', 'migration', 'persistence', 'user data',
                     'storage', 'ledger', 'permissions', 'credentials', 'authentication', 'concurrency',
                     'mutex', 'fix deadlock', 'race condition', 'dispatch', 'delivery', 'fork', 'receipts',
                     'workflow', 'restore', 'recovery', 'rollback', 'resume', 'backup', 'cleanup',
                     'prune', 'delete records', 'remove files', 'revoke access', 'rotate signing keys'):
            with self.subTest(goal=goal):
                self.check('independent_review', goal=goal, risk='scenario')
        self.check('independent_review', risk='high')
        self.check('independent_review', risk='storage')
        self.check('independent_review', accept='SQLite 并发写入失败时可回滚')

    def test_scope_actual_paths_and_diff_cannot_be_downgraded(self):
        for path in ('lock.go', 'lib/db.dart', 'lib/ReaderState.swift', 'receipt_handler.py',
                     'lib/PersistedSession.kt', 'lib/权限.dart', 'app/migrations/001.sql',
                     'auth/roles.ts', 'lib/reader_resume.dart', 'lib/auto_cleanup.rs'):
            self.check('independent_review', scope=[path])
            self.check('independent_review', paths=[path], risk='low')
        for diff in ('+db.execute("UPDATE sessions SET x = ?", [1])', '-await file.writeAsString(text);',
                     '-mutex.Unlock()', '+prefs.setString("last", x)', '+await SharedPreferences.getInstance()',
                     '+os.unlink(path)', '+repo.saveBook(item)', '-checkPermission(user)',
                     '+shutil.rmtree(tmp)', '+receiptId = x', '+stateLost = true', '+remove(old)',
                     '+chmod 777 path', '+git push origin main', '+rm -rf "$folder"',
                     '+os.fsync(fd)', '+open(path, "wb")', '+resetState()', '+SQLiteOpenHelper',
                     '+userDefaults.set(v, key)', '+compareAndSwap(a, b)', '+git reset --hard',
                     '@@ -1 +1 @@\n-x\rdb.write()\n+y', '+数据库迁移', 'GIT binary patch',
                     'new file mode 120000'):
            with self.subTest(diff=diff):
                self.check('independent_review', risk='low', scope=['screen.dart'],
                           paths=['screen.dart'], diff=diff)

    def test_product_decisions_permissions_and_uncertain_scope(self):
        for fields in (dict(needs_user='选哪个'), dict(risk='outside'), dict(risk='decision'),
                       dict(goal='等待用户确认产品取舍'), dict(goal='是否改变产品方向需用户选择'),
                       dict(goal='Needs user approval'), dict(accept='awaiting user decision'),
                       dict(goal='超出授权范围'), dict(goal='权限不足，需先批准'),
                       dict(goal='用户尚未确认'), dict(goal='未授权'), dict(goal='missing permissions'),
                       dict(goal='outside authorized scope'), dict(goal='permission denied'),
                       dict(scope=['lib'], paths=['library/file']), dict(scope=[], paths=['a']),
                       dict(scope=['lib'], paths=['lib/../other']), dict(scope=['/tmp/x']),
                       dict(scope=['lib/.git/config']), dict(scope=['lib'], paths=['lib//a'])):
            self.check('decision', **fields)
        self.check('project_acceptance', scope=[], paths=[])

    def test_unresolved_consent_or_scope_never_reaches_a_worker(self):
        for text in ('暂时别改，等我确认以后再改标题','请选择蓝色或红色，等我选定再实施',
                     '本次未授权修改，请先问我','用户需要先征得同意', '执行前需先征得用户同意', '需用户同意后再修改',
                     '用户需要确认', '用户尚未同意', '须获得本人批准', '尚未取得用户同意',
                     '授权不足', '无权操作', '未获得用户授权', '授权已过期', '跨作用域修改',
                     '越过授权边界', '超出本次授权范围', 'Need user consent',
                     'Must obtain approval', 'User approval required', 'Insufficient access',
                     'Pending permission', 'Cross-scope edit', 'Out of scope'):
            with self.subTest(text=text):
                self.check('decision', goal=text, risk='low')
                self.check('decision', accept=text)
                self.check('decision', risk=text)
        for path in ('ui/../policy.py', 'ui/..\\policy.py', 'ui/other\nfile', 'C:/ui/name'):
            self.check('decision', scope=['ui'], paths=[path])

    def test_replacement_and_removed_guards_force_independent_review(self):
        for operation in ('+os.replace(tmp,live)', '+Path(old).replace(new)', '+os.rename(src, dst)',
                          '+await fs.promises.rename(tmp, target)', '+shutil.move(src, dst)',
                          '+FileOutputStream(destination)', '+mv tmp live', '+open(path, "w+b")',
                          '+File(path).openWrite()', '+store.put(k, value)', '+cache.clear()',
                          '-if not user.is_admin: return False', '-guard actor.isAdmin else { return }',
                          '-if (!currentUser.canAccess(repo)) return', '-return False',
                          '-raise PermissionDenied', '-enforceRole(user)', '-verifyAccess(user)',
                          '-if user.id != item.user_id: return False', '-if (loggedIn == false) return;',
                          '+Process(target=run).start()', '+CompletableFuture.runAsync(() -> sync())',
                          '-if not is_owner: return False', '-if uid != ctx.uid: deny()',
                          '+Thread(target=run).start()', '+go updateCounter()',
                          '+File(path).openSync(mode: FileMode.append)', '+grantAccess(group)', '+elevatedPrivileges = true', '+acl.allow(actor)',
                          '+allowAll = True', '+isSuperuser = true', '-requireLogin()',
                          'old mode 100644\nnew mode 100755'):
            diff = 'diff --git a/screen.py b/screen.py\n@@ -1,2 +1,3 @@\n' + operation + '\n+title = "确认"'
            with self.subTest(operation=operation):
                self.check('independent_review', scope=['screen.py'], paths=['screen.py'], diff=diff,
                           risk='low')
        self.check('independent_review', goal='改用 os.replace(tmp, live) 发布结果')
        self.check('independent_review', diff='+mv tmp live')
        self.check('independent_review', diff='-return False')
        self.check('independent_review', diff='@@ -1,2 +1,2 @@\n if not ok:\n-    return False\n+    pass')
        self.check('project_acceptance', diff='@@ -1,2 +1,2 @@\n if user.is_admin:\n-    title = "x"\n+    title = "y"')
        self.check('project_acceptance', goal='替换旧标题，新文案已获用户同意', scope=['screen.py'],
                   paths=['screen.py'], diff='@@ -1 +1 @@\n-title = "旧"\n+title = "新"')

    def test_holds_take_priority_without_losing_review_requirement(self):
        for count in (2, 3):
            self.assertTrue(self.check('investigate', failed_rounds=count, risk='high')['requires_review'])
            self.assertTrue(self.check('decision', failed_rounds=count, risk='high',
                                       needs_user=True)['requires_review'])
        self.assertFalse(self.check('investigate', failed_rounds=2)['requires_review'])
        self.check('investigate', failed_rounds=-1)
        self.check('investigate', failed_rounds='0')
        self.check('investigate', risk=['low'])
        self.check('investigate', diff=b'not a text patch')
