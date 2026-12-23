"""A durable lifecycle view over the legacy dispatch ledger.

The dispatcher has deliberately kept its historical ``state`` field.  This
module adds a small, versioned state machine beside it so old ledgers can be
read without rewriting their history while new writes carry a uniform reason,
evidence and idempotency key.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path

DEPENDENCY_KINDS = (
    "code", "shared_file", "test_ownership", "integration", "external", "acceptance",
)

STATES = (
    "planning", "reserved", "creating", "claimed", "developing", "review",
    "integrated", "acceptance", "blocked", "deferred", "done", "cancelled",
)

# The graph is intentionally explicit.  A recovery may return to developing,
# while terminal states never silently move back into execution.
TRANSITIONS = {
    "planning": {"planning", "reserved", "creating", "deferred", "cancelled"},
    "reserved": {"reserved", "creating", "claimed", "developing", "blocked", "planning", "deferred", "cancelled"},
    "creating": {"creating", "claimed", "reserved", "blocked", "planning", "deferred", "cancelled"},
    "claimed": {"claimed", "developing", "review", "acceptance", "blocked", "deferred", "cancelled"},
    "developing": {"developing", "review", "blocked", "deferred", "cancelled"},
    "review": {"review", "integrated", "acceptance", "claimed", "done", "blocked", "developing", "cancelled"},
    "integrated": {"integrated", "acceptance", "review", "blocked", "done"},
    "acceptance": {"acceptance", "claimed", "done", "blocked", "review"},
    "blocked": {"blocked", "creating", "claimed", "developing", "review", "integrated", "acceptance", "done", "deferred", "cancelled"},
    "deferred": {"deferred", "planning", "reserved", "cancelled"},
    "done": {"done"},
    "cancelled": {"cancelled"},
}


def _state(task: dict) -> str:
    """Project legacy fields into the current lifecycle state."""
    legacy = task.get("state")
    if legacy == "cancel":
        return "cancelled"
    if legacy == "done":
        return "done"
    if legacy == "blocked":
        return "blocked"
    if legacy == "waiting":
        return "deferred" if task.get("hold") else "planning"
    if legacy == "planned":
        phase = task.get("rotation", {}).get("phase")
        return {"reserved": "reserved", "creating": "creating"}.get(phase, "planning")
    if legacy == "review":
        if task.get("integration_proof"):
            return "acceptance" if task.get("local_review") else "integrated"
        return "review"
    if legacy == "running":
        delivery = task.get("delivery")
        if delivery == "claimed" and task.get("reconciliation"):
            return "developing"
        if delivery == "claimed":
            return "developing" if task.get("head") or task.get("paths") else "claimed"
        if delivery in {"sending", "sent", "prepared", "native", "uncertain", "continue"}:
            return "creating"
        return "reserved"
    return "planning"


def _evidence(task: dict) -> dict:
    """Keep only reproducible, non-secret transition evidence."""
    fields = (
        "legacy_state", "delivery", "base", "head", "paths", "scope", "dispatch_id",
        "review_revision", "event_id", "integration_proof", "blocked", "hold",
        "after", "behind", "repair", "recheck", "drift", "conflicts",
    )
    value = {key: task[key] for key in fields if key in task}
    # A worktree path is useful for diagnosis but can contain local user names.
    # Store its existence and relative identity only through the dispatch id.
    return value


def _key(task_id: str, state: str, reason: str, evidence: dict) -> str:
    raw = json.dumps({"id": task_id, "state": state, "reason": reason,
                      "evidence": evidence}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _reason(task: dict, previous: dict | None, state: str) -> str:
    for field in ("blocked", "deferred", "done", "review", "resume", "cancel", "checkpoint"):
        if task.get(field):
            return str(task[field]).strip()[:240]
    if previous and previous.get("lifecycle", {}).get("state") != state:
        return f"legacy transition to {task.get('state', state)}"
    if task.get("after") or task.get("behind"):
        return "dependency check"
    return "state synchronized from legacy ledger"


def enrich(task: dict, previous: dict | None = None) -> dict:
    """Attach a lifecycle record and append one idempotent history entry."""
    state = _state(task)
    if state not in STATES:
        state = "planning"
    old = previous or {}
    old_lifecycle = old.get("lifecycle", {})
    old_state = old_lifecycle.get("state")
    reason = _reason(task, old, state)
    evidence = _evidence({**task, "legacy_state": task.get("state")})
    key = _key(task["id"], state, reason, evidence)
    history = list(task.get("lifecycle_history", old.get("lifecycle_history", [])))
    if not history or history[-1].get("idempotency_key") != key:
        # A legacy row has no trustworthy transition predecessor.  Mark the
        # first projection explicitly so compatibility never fabricates a past
        # transition.
        history.append({"state": state, "from": old_state, "reason": reason,
                        "evidence": evidence, "idempotency_key": key,
                        "at": int(time.time())})
    task["lifecycle_history"] = history[-64:]
    task["lifecycle"] = {"version": 1, "state": state, "from": old_state,
                          "reason": reason, "evidence": evidence,
                          "idempotency_key": key}
    return task


def validate(task: dict, previous: dict | None = None) -> str:
    """Validate a transition while allowing the first projection of history."""
    current = task.get("lifecycle", {}).get("state") or _state(task)
    before = (previous or {}).get("lifecycle", {}).get("state")
    if before and current not in TRANSITIONS.get(before, {current}):
        raise ValueError(f"invalid lifecycle transition {before}->{current}")
    return current


def dependency_records(task: dict) -> list[dict]:
    """Return only explicit dependencies, with legacy fields labelled.

    ``after`` and ``behind`` are historical contracts.  They are retained as
    typed edges, but no file overlap or topic similarity is promoted to a new
    dependency automatically.
    """
    records = []
    for item in task.get("dependencies", ()) or ():
        if isinstance(item, str):
            item = {"id": item, "kind": "code"}
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            item = {"id": "unknown", "kind": "external", "satisfied": False}
        kind = item.get("kind", "code")
        if not isinstance(kind, str):
            kind = "invalid"
        records.append({"id": item["id"], "kind": kind if kind in DEPENDENCY_KINDS else "external",
                       "reason": str(item.get("reason", "explicit dependency"))[:240],
                       "satisfied": item.get("satisfied") if kind in DEPENDENCY_KINDS else False})
    for key in task.get("after", ()) or ():
        records.append({"id": key, "kind": "code", "reason": "legacy after dependency"})
    for key in task.get("behind", ()) or ():
        records.append({"id": key, "kind": "integration", "reason": "legacy behind dependency", "legacy_behind": True})
    unique = {}
    for item in records:
        key = (item["kind"], item["id"])
        if key not in unique or item["kind"] == "external" and item.get("satisfied") is not True:
            unique[key] = item
    return list(unique.values())


def dependency_graph(tasks: dict) -> dict:
    edges = []
    for task in tasks.values():
        for dep in dependency_records(task):
            edges.append({"from": task["id"], "to": dep["id"], "kind": dep["kind"],
                          "reason": dep["reason"]})
    return {"nodes": sorted(tasks), "edges": edges}


ISSUE_NEXT = {
    "none": "none",
    "code_blocked": "resume original task",
    "integration_blocked": "verify scope and deliver in original worker",
    "test_blocked": "verify failures and coordinate exact test repair",
    "acceptance_deferred": "wait for acceptance",
    "external_deferred": "resolve external condition",
    "unknown_manual": "manual evidence review",
}


def issue_projection(task: dict, test_cases=(), integration="unknown") -> dict:
    """Classify the current impediment independently of lifecycle and cursor."""
    def result(kind, evidence, *keys):
        return dict(issue_class=kind, action_required=kind not in ("none", "acceptance_deferred"),
                    attention_reason=evidence, next=ISSUE_NEXT[kind], evidence_source=list(keys))

    state = task.get("state")
    if state in ("done", "cancel"):
        return result("none", "terminal task", "state")
    if state == "blocked":
        if test_cases or task.get("failure_record", {}).get("cases"):
            return result("test_blocked", "recorded test failures", "failure_record", "blocked")
        for key in ("issue_class", "deferred_kind"):
            if task.get(key) in ISSUE_NEXT and task[key] != "none":
                return result(task[key], "structured issue field", key)
    if any(d["kind"] == "external" and d["satisfied"] is not True for d in dependency_records(task)):
        return result("external_deferred", "explicit external dependency", "dependencies")
    if state not in ("blocked", "waiting", "planned", "running", "review"):
        return result("unknown_manual", "unrecognized task state", "state")
    if state != "blocked" and not (state == "waiting" and task.get("hold")):
        return result("none", "no reported blocker", "state")

    # Legacy prose is a reporting hint only. Never derive repair permissions
    # from it or from the task's acceptance criteria, file names or goal.
    key = "blocked" if state == "blocked" else "hold"
    text = str(task.get(key) or "").strip().casefold()
    if text.startswith("tests:") or any(w in text for w in (
            "测试失败", "断言", "仍要求旧", "复跑仍缺", "test failure", "failed tests")):
        return result("test_blocked", "reported failing tests, verify cases", key)
    if any(w in text for w in ("冲突", "未整合", "无法安全", "deliver hold", "replan hold", "merge conflict")):
        return result("integration_blocked", "reported integration failure", key)
    if any(w in text for w in ("等待公钥", "缺少公钥", "未找到已授权", "缺国内真机", "外部依赖", "external dependency")):
        return result("external_deferred", "external condition", key)
    if (text.startswith("验收延后") and (integration == "integrated" or task.get("integration_proof"))
            or "剩余仅验收" in text
            or any(w in text for w in ("截图", "三端", "simulator", "视觉"))
            and any(w in text for w in ("defer", "延期", "等待"))):
        return result("acceptance_deferred", "acceptance outstanding", key)
    if any(w in text for w in ("编译失败", "代码错误", "build failed", "compile error")):
        return result("code_blocked", "reported code failure", key)
    if integration in ("pending", "inspect", "partial") and not task.get("integration_proof"):
        return result("integration_blocked", "integration requires verification", "integration")
    return result("unknown_manual", "insufficient evidence for classification", key)


def dependency_report(task: dict, tasks: dict) -> dict:
    rows = []
    for item in dependency_records(task):
        dep = tasks.get(item["id"])
        if item["kind"] == "external":
            satisfied = item.get("satisfied") is True
        else:
            satisfied = bool(dep and (dep.get("state") == "done" or
                                      item.get("legacy_behind") and dep.get("state") == "cancel"))
        rows.append({"id": item["id"], "kind": item["kind"], "reason": item["reason"],
                     "state": dep.get("state") if dep else "missing",
                     "lifecycle": dep.get("lifecycle", {}).get("state") if dep else "missing",
                     "satisfied": satisfied})
    missing = [row for row in rows if not row["satisfied"]]
    # Shared-file edges must be explicit.  Legacy scope overlap is still
    # enforced by the dispatcher occupancy checks, but it is never promoted to
    # a new dependency in a historical ledger.
    active_conflicts = [row["id"] for row in missing if row["kind"] == "shared_file"]
    blockers = list(dict.fromkeys(row["id"] for row in missing))
    if missing:
        next_action = "complete explicit dependencies"
    elif active_conflicts:
        next_action = "hold for shared-file owners"
    elif task.get("state") == "waiting":
        next_action = "activate after baseline verification"
    elif task.get("state") in {"review", "blocked"}:
        next_action = "run integration-plan before deliver"
    else:
        next_action = "continue current task"
    return {"required": rows, "missing": [row["id"] for row in missing],
            "blocked_by": blockers, "active_conflicts": active_conflicts,
            "can_parallel": not blockers,
            "next_safe_action": next_action,
            "satisfied": not blockers}


def _stamp(root: str | Path, revision: str, name: str):
    try:
        raw = subprocess.check_output(["git", "--literal-pathspecs", "ls-tree", "-z", revision,
                                       "--", name], cwd=root, stderr=subprocess.DEVNULL).decode()
        if raw:
            record, _ = raw.rstrip("\0").split("\t", 1)
            mode, kind, blob = record.split()
            return [mode, blob] if kind == "blob" else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return None


def integration_plan(task: dict, tasks: dict, main_root: str | Path) -> dict:
    """Produce a read-only plan used before deliver and during patrol."""
    deps = dependency_report(task, tasks)
    root = task.get("directory")
    base, head = task.get("base"), task.get("head")
    files = []
    conflicts = []
    for name in sorted(set(task.get("paths") or task.get("scope") or [])):
        expected = _stamp(main_root, head, name) if head else None
        baseline = _stamp(main_root, base, name) if base else None
        current = _file_stamp(main_root, name)
        status = "ready"
        if expected and current == expected:
            status = "integrated"
        elif head and current != baseline and current != expected:
            status = "conflict"
            conflicts.append(name)
        files.append({"path": name, "status": status, "base": baseline,
                      "head": expected, "main": current})
    if deps["missing"]:
        next_step = "complete dependencies: " + ", ".join(deps["missing"])
    elif conflicts:
        next_step = "worker: reconcile " + task["id"] + " for " + ", ".join(conflicts)
    elif task.get("state") == "done":
        next_step = "complete"
    elif any(row["status"] == "ready" for row in files):
        next_step = "deliver under the delivery lock"
    elif task.get("state") == "review":
        next_step = "record acceptance evidence"
    else:
        next_step = "review current worktree and evidence"
    return {"id": task["id"], "state": task.get("lifecycle", {}).get("state", _state(task)),
            "dependencies": deps, "files": files, "conflicts": conflicts,
            "safe_increment": [row["path"] for row in files if row["status"] == "ready"],
            "next": next_step}


def drift_diagnosis(task: dict, main_root: str | Path) -> dict:
    root = task.get("directory")
    scope = sorted(set(task.get("scope", []) or task.get("paths", [])))
    changed = []
    for name in scope:
        baseline = _stamp(main_root, task.get("base"), name) if task.get("base") else None
        expected = _stamp(main_root, task.get("head"), name) if task.get("head") else None
        current = _file_stamp(main_root, name)
        if current != baseline and current != expected:
            changed.append(name)
    dirty = False
    if Path(main_root).is_dir():
        try:
            dirty = bool(subprocess.check_output(
                ["git", "status", "--porcelain", "--untracked-files=all", "--", *scope],
                cwd=main_root, stderr=subprocess.DEVNULL).strip())
        except (OSError, subprocess.SubprocessError):
            dirty = True
    decision = "hold" if changed or dirty else "sync" if task.get("state") == "done" else "rebase"
    return {"id": task["id"], "baseline": task.get("base"), "main": _git_head(main_root),
            "scope": scope, "drift": changed, "dirty": dirty, "decision": decision,
            "reason": "scope versions differ" if changed else "main scope has uncommitted changes"
            if dirty else "scope is aligned"}


def replan(task: dict, tasks: dict, main_root: str | Path) -> dict:
    """Classify a task after main changed without touching either worktree."""
    diagnosis = drift_diagnosis(task, main_root)
    base, head = task.get("base"), task.get("head")
    accepted_versions = {}
    for other in tasks.values():
        if other.get("state") == "done" and other.get("head"):
            for path in other.get("paths", []):
                stamp = _stamp(main_root, other["head"], path)
                if stamp:
                    accepted_versions.setdefault(path, set()).add(tuple(stamp))
    rows = []
    for name in sorted(set(task.get("scope", []) or task.get("paths", []))):
        main = _file_stamp(main_root, name)
        worker = _file_stamp(task.get("directory"), name) if task.get("directory") else None
        expected = _stamp(main_root, head, name) if head else None
        baseline = _stamp(main_root, base, name) if base else None
        if main == expected and expected is not None:
            classification = "safe"
        elif main == baseline:
            classification = "stale"
        elif tuple(main or ()) in accepted_versions.get(name, set()):
            classification = "affected"
        else:
            classification = "hold"
        rows.append({"path": name, "classification": classification,
                     "base": baseline, "head": expected, "main": main, "worker": worker})
    classes = {row["classification"] for row in rows}
    accepted_dirty = diagnosis["dirty"] and all(
        tuple(row["main"] or ()) in accepted_versions.get(row["path"], set())
        for row in rows if row["main"] is not None)
    if (diagnosis["dirty"] and not accepted_dirty) or "hold" in classes:
        decision, steps = "hold", ["preserve main changes", "inspect conflicts before deliver"]
    elif "affected" in classes:
        decision, steps = "sync", ["sync accepted files into the worker", "re-run review before deliver"]
    elif "stale" in classes:
        decision, steps = "rebase", ["rebuild from current main HEAD", "re-run scoped tests and review"]
    else:
        decision, steps = diagnosis["decision"], ["continue with integration-plan"]
    return {"id": task["id"], "baseline": base, "current_main": diagnosis["main"],
            "files": rows, "affected": [r["path"] for r in rows if r["classification"] == "affected"],
            "stale": [r["path"] for r in rows if r["classification"] == "stale"],
            "safe": [r["path"] for r in rows if r["classification"] == "safe"],
            "hold": [r["path"] for r in rows if r["classification"] == "hold"],
            "decision": decision, "steps": steps,
            "dependencies": dependency_report(task, tasks)}


def integration_queue(tasks: dict, main_root: str | Path) -> dict:
    """Order only explicit dependency edges and expose blockers per task."""
    pending = {key for key, task in tasks.items() if task.get("state") not in {"cancel", "done"}}
    order = []
    while pending:
        ready = sorted(key for key in pending if not any(
            edge["from"] == key and edge["to"] in pending
            for edge in dependency_graph(tasks)["edges"]))
        if not ready:
            ready = [sorted(pending)[0]]
        order.extend(ready)
        pending.difference_update(ready)
    rows = []
    for key in order:
        task = tasks[key]
        plan = integration_plan(task, tasks, main_root)
        report = dependency_report(task, tasks)
        rows.append({"id": key, "state": task.get("state"), "blocked_by": report["blocked_by"],
                     "can_parallel": report["can_parallel"], "files": plan["files"],
                     "safe_increment": plan["safe_increment"], "conflicts": plan["conflicts"],
                     "next_safe_action": report["next_safe_action"]})
    return {"tasks": rows, "order": [row["id"] for row in rows],
            "next": next((row for row in rows if not row["blocked_by"]), None)}


def _file_stamp(root: str | Path | None, name: str):
    if not root or not Path(root).is_dir():
        return None
    path = Path(root, name)
    try:
        if not path.is_file() or path.is_symlink():
            return None
        import hashlib as _hashlib
        mode = "100755" if path.stat().st_mode & 0o100 else "100644"
        return [mode, _hashlib.sha1(b"blob " + str(path.stat().st_size).encode() + b"\0" + path.read_bytes()).hexdigest()]
    except OSError:
        return None


def _git_head(root: str | Path):
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    except (OSError, subprocess.SubprocessError):
        return None
