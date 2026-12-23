import unittest
import os
import subprocess
import tempfile
import sqlite3
from unittest.mock import patch
from pathlib import Path

from agent_dispatch import state_model


class LifecycleModel(unittest.TestCase):
    def test_legacy_projection_and_idempotency(self):
        task = {"id": "shelf-lean-progress", "state": "waiting", "goal": "old UI"}
        state_model.enrich(task)
        self.assertEqual(task["lifecycle"]["state"], "planning")
        first = list(task["lifecycle_history"])
        state_model.enrich(task, task)
        self.assertEqual(task["lifecycle_history"], first)
        task.update(state="running", delivery="claimed", dispatch_id="d")
        state_model.enrich(task, {"lifecycle": {"state": "planning"}})
        self.assertEqual(task["lifecycle"]["state"], "claimed")
        self.assertTrue(task["lifecycle"]["idempotency_key"])

    def test_reason_evidence_and_dependencies(self):
        dep = {"id": "shared-regression", "state": "done", "lifecycle": {"state": "done"}}
        task = {"id": "shelf-lean-progress", "state": "blocked", "blocked": "tests: old_label",
                "after": ["shared-regression", "missing"]}
        state_model.enrich(task)
        report = state_model.dependency_report(task, {"shared-regression": dep})
        self.assertEqual(task["lifecycle"]["state"], "blocked")
        self.assertIn("old_label", task["lifecycle"]["reason"])
        self.assertEqual(report["missing"], ["missing"])
        plan = state_model.integration_plan(task, {task["id"]: task, dep["id"]: dep}, ".")
        self.assertEqual(plan["next"], "complete dependencies: missing")

    def test_transition_graph_rejects_terminal_reopen(self):
        task = {"id": "done-task", "state": "done"}
        state_model.enrich(task)
        with self.assertRaises(ValueError):
            state_model.validate({"id": "done-task", "state": "running",
                                  "lifecycle": {"state": "developing"}}, task)

    def test_typed_graph_and_parallel_block(self):
        tasks = {
            "provider": {"id": "provider", "state": "running", "scope": ["lib/api.dart"]},
            "consumer": {"id": "consumer", "state": "waiting", "scope": ["lib/api.dart"],
                         "dependencies": [{"kind": "shared_file", "id": "provider"}]},
            "external": {"id": "external", "state": "waiting", "scope": [],
                         "dependencies": [{"kind": "external", "id": "vendor", "satisfied": False}]},
        }
        report = state_model.dependency_report(tasks["consumer"], tasks)
        self.assertIn("provider", report["blocked_by"])
        self.assertFalse(report["can_parallel"])
        self.assertEqual(report["next_safe_action"], "complete explicit dependencies")
        graph = state_model.dependency_graph(tasks)
        self.assertIn({"from": "consumer", "to": "provider", "kind": "shared_file",
                       "reason": "explicit dependency"}, graph["edges"])
        self.assertIn("vendor", state_model.dependency_report(tasks["external"], tasks)["missing"])

    def test_queue_keeps_explicit_order_and_exposes_safe_action(self):
        tasks = {
            "a": {"id": "a", "state": "done", "scope": []},
            "b": {"id": "b", "state": "review", "scope": ["lib/b.dart"],
                  "after": ["a"], "base": "missing", "head": "missing"},
            "c": {"id": "c", "state": "review", "scope": ["lib/c.dart"],
                  "dependencies": [{"kind": "acceptance", "id": "b"}],
                  "base": "missing", "head": "missing"},
        }
        queue = state_model.integration_queue(tasks, ".")
        self.assertLess(queue["order"].index("b"), queue["order"].index("c"))
        self.assertIn("b", next(row for row in queue["tasks"] if row["id"] == "c")["blocked_by"])

    def test_command_help_and_unknown_task_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
            (root / "README.md").write_text("fixture\n")
            subprocess.run(["git", "add", "README.md"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-qm", "fixture"], cwd=root, check=True)
            script = Path(__file__).resolve().parents[1] / 'dispatch.py'
            env = dict(os.environ, CODEX_THREAD_ID="boss")
            subprocess.run(["python3", str(script), "init"], cwd=root, env=env, check=True,
                           capture_output=True, text=True)
            for command in ("task-status", "integration-plan", "drift-diagnosis", "replan"):
                result = subprocess.run(["python3", str(script), command, "missing"], cwd=root,
                                        env=env, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("未知任务", result.stderr)
            for command in ("integration-queue", "dependency-graph", "integration-prepare", "integration-apply"):
                result = subprocess.run(["python3", str(script), command, "--help"], cwd=root,
                                        env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_verified_deferral(self):
        task = dict(state="blocked", blocked="验收延后｜整合与测试 198项通过｜三端实看 延后")
        result = state_model.issue_projection(task, [], "integrated")
        self.assertEqual(result["issue_class"], "acceptance_deferred")
        self.assertFalse(result["action_required"])
        self.assertEqual(state_model.issue_projection(task, [], "inspect")["issue_class"], "integration_blocked")
        self.assertEqual(state_model.issue_projection(task, ["test/a::case"], "integrated")["issue_class"], "test_blocked")

    def test_issue_projection_requires_exact_evidence(self):
        self.assertEqual(state_model.issue_projection(
            {"id": "t", "state": "blocked", "blocked": "tests: test/a.dart::old"},
            ["test/a.dart::old"])["issue_class"], "test_blocked")
        self.assertEqual(state_model.issue_projection(
            {"id": "t", "state": "blocked", "blocked": "manual: 三端截图延期"})["issue_class"],
                         "acceptance_deferred")
        self.assertEqual(state_model.issue_projection(
            {"id": "t", "state": "blocked", "blocked": "等待公钥"})["issue_class"],
                         "external_deferred")
        self.assertEqual(state_model.issue_projection(
            {"id": "t", "state": "done"})["action_required"], False)

    def test_inspection_filter_all_and_invalid_cursor(self):
        from agent_dispatch import coordination
        with tempfile.TemporaryDirectory() as folder:
            ledger = Path(folder) / "agent-dispatch.sqlite3"
            with sqlite3.connect(ledger) as db:
                db.execute("create table events (id text, data text, at text)")
                db.execute("insert into events values ('old', ?, '')", ('{"id":"old","state":"blocked","blocked":"old","issue_class":"acceptance_deferred"}',))
                db.execute("insert into events values ('new', ?, '')", ('{"id":"new","state":"blocked","blocked":"new","issue_class":"acceptance_deferred"}',))
                db.execute("insert into events values ('done', ?, '')", ('{"id":"done","state":"done"}',))
            tasks = {"old": {"id":"old","state":"blocked","blocked":"old","issue_class":"acceptance_deferred","scope":[]},
                     "new": {"id":"new","state":"blocked","blocked":"new","issue_class":"acceptance_deferred","scope":[]},
                     "done": {"id":"done","state":"done","scope":[]}}
            with patch.object(coordination.c, 'latest_tasks', return_value=tasks), \
                 patch.object(coordination, 'cases', return_value=[]), \
                 patch.object(coordination, 'test_paths', return_value=set()), \
                 patch.object(coordination.runtime, 'status', return_value={'state':'ready'}):
                filtered = coordination.report(ledger, 2)
                self.assertEqual(filtered['tasks'], [])
                self.assertFalse(filtered['cursor_invalid'])
                full = coordination.report(ledger, 2, True)
                self.assertEqual(len(full['tasks']), 3)
                self.assertEqual(full["change_counts"], {"known":2,"new":1,"resolved":0})
                self.assertEqual(full["state_counts"], {"blocked":2,"done":1})
                self.assertEqual(full["counts"]["unknown"],0)
                self.assertEqual(full["action_required_count"],0)
                self.assertEqual(full['issue_counts']['acceptance_deferred'], 2)
                degraded = coordination.report(ledger, 999)
                self.assertTrue(degraded['cursor_invalid'])
                self.assertEqual(degraded['tasks'], [])

    def test_active_and_terminal_tasks_do_not_inherit_blockers(self):
        for state in ("done", "cancel", "running", "planned", "review"):
            task = dict(state=state, accept="UI device 三端 等待截图 主目录",
                        issue_class="code_blocked", blocked="冲突", failure_record={"cases":["old"]})
            self.assertEqual(state_model.issue_projection(task, [], "inspect")["issue_class"], "none")
        self.assertEqual(state_model.issue_projection(dict(state="blocked", blocked="unknown"))["issue_class"],
                         "unknown_manual")

    def test_historical_fixture_issue_replay(self):
        fixtures = [
            ('shelf-lean-progress', {'issue_class': 'integration_blocked'}, 'integration_blocked', True),
            ('shelf-focus', {'failure_record': {'cases': ['test/shelf_focus_test.dart::label']}}, 'test_blocked', True),
            ('shelf-swipe', {'issue_class': 'code_blocked'}, 'code_blocked', True),
            ('share-volume', {'issue_class': 'acceptance_deferred'}, 'acceptance_deferred', False),
            ('android-update-mirror', {'issue_class': 'external_deferred'}, 'external_deferred', True),
            ('actions-duplicate-plan', {'issue_class': 'unknown_manual'}, 'unknown_manual', True),
        ]
        for task_id, fields, expected, required in fixtures:
            task = dict(id=task_id, state='blocked', blocked='fixture evidence', scope=[], **fields)
            issue = state_model.issue_projection(task)
            self.assertEqual(issue['issue_class'], expected, task_id)
            self.assertEqual(issue['action_required'], required, task_id)


if __name__ == "__main__":
    unittest.main()
