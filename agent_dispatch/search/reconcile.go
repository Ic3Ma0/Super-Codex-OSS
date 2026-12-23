package main

import (
	"bytes"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

// Capture only diverged text files. Never stage the main checkout or choose
// a side for a semantic conflict. Both parents remain available for review.
func (p repository) reconcile(key string) event {
	lock := p.lock(key, true)
	defer lock.Close()
	s := p.open()
	defer s.close()
	return p.mergeReviewed(s, key)
}

func (p repository) mergeReviewed(s *session, key string) event {
	t := s.by[key]
	s.owner(t)
	check(t.str("delivery") == "claimed" && t["repair"] == nil && t["recheck"] == nil && t["rescue"] == nil, "须由已认领的原执行会话处理普通任务")
	if t.str("state") == "running" && t["reconciliation"] != nil {
		info := t.obj("reconciliation")
		dir := t.str("directory")
		if git(dir, "ls-files", "-u") != "" {
			info.put("merge", "agent_resolution")
		} else if command(dir, "", nil, "rev-parse", "--verify", "MERGE_HEAD").Run() == nil {
			info.put("merge", "merged_for_review")
		} else {
			info.put("merge", "inspect_worker")
		}
		return info
	}
	s.verified(t)
	s.dependencies(t)
	for _, other := range s.by {
		check(other.obj("reviewed_tests").str("id") != key || other.str("state") == "cancel", "关联测试修复须先核实版本")
	}
	base, head, dir := t.str("base"), t.str("head"), t.str("directory")
	entries := map[string]string{}
	for _, name := range t.list("paths") {
		check(filepath.IsLocal(name) && git(p.root, "--literal-pathspecs", "ls-files", "-u", "--", name) == "", "主目录存在未解决冲突")
		start, want, cur := versionAt(p.root, base, name), versionAt(p.root, head, name), fileAt(p.root, name)
		if cur == start || cur == want {
			continue
		}
		check(start != "" && want != "" && cur != "" && start[:6] == want[:6] && start[:6] == cur[:6], "删除、新增碰撞或权限变化，保留双方 "+name)
		for _, stamp := range []string{start, want} {
			check(!bytes.Contains(must(command(p.root, "", nil, "cat-file", "blob", stamp[7:]).Output()), []byte{0}), "二进制冲突 "+name)
		}
		data := must(os.ReadFile(filepath.Join(p.root, name)))
		check(!bytes.Contains(data, []byte{0}) && strings.TrimSpace(string(must(command(p.root, "", data, "hash-object", "-w", "--stdin").Output()))) == cur[7:], "二进制或主目录变化 "+name)
		entries[name] = cur
	}
	check(len(entries) > 0, "没有需要三方合并的文件，请核对 audit")
	snapshot := p.stage(base, entries, "Scoped integration baseline for "+key)
	for name, stamp := range entries {
		check(fileAt(p.root, name) == stamp && versionAt(p.root, snapshot, name) == stamp, "主目录变化，重新核对")
	}
	s.verified(t)
	ref := "refs/agent-reconcile/" + snapshot
	git(p.root, "update-ref", ref, snapshot)
	info := object("base", base, "head", head, "snapshot", snapshot, "files", entries, "directory", dir,
		"next", fmt.Sprintf("仅在绑定树核对 git status。若尚未合并，执行 git merge --no-commit --no-ff %s。执行 Agent 按目标解决冲突，保留双方意图，测试后提交合并，再 review %s 记录依据、deliver 并复测。", snapshot, key))
	t.put("reconciliation", info)
	t.put("base", snapshot)
	t.put("state", "running")
	for _, k := range strings.Fields("head paths review review_revision review_id local_review checkpoint integration_proof simulators viewed build_link blocked issue_class deferred_kind") {
		delete(t, k)
	}
	// Record recovery instructions before touching the worker. A retry only
	// returns the recorded plan, even after a crash during git merge.
	s.save(t)
	cmd := command(dir, "", nil, "-c", "rerere.enabled=false", "merge", "--no-commit", "--no-ff", "--no-autostash", snapshot)
	if err := cmd.Run(); err != nil {
		info.put("merge", "inspect_worker")
		if git(dir, "ls-files", "-u") != "" {
			info.put("merge", "agent_resolution")
		}
	} else {
		info.put("merge", "merged_for_review")
	}
	return info
}

func (p repository) planVersions(t event) event {
	files := t.list("paths")
	safe, conflicts, applied := []string{}, []string{}, []string{}
	decision := "review"
	if len(files) > 0 && t.str("base") != "" && t.str("head") != "" {
		decision = "integrated"
		for _, name := range files {
			check(filepath.IsLocal(name) && covered(name, t.list("scope")), "范围异常")
			cur := fileAt(p.root, name)
			switch {
			case git(p.root, "--literal-pathspecs", "ls-files", "-u", "--", name) != "":
				conflicts = append(conflicts, name)
			case cur == versionAt(p.root, t.str("head"), name):
				applied = append(applied, name)
			case cur == versionAt(p.root, t.str("base"), name):
				safe = append(safe, name)
			default:
				conflicts = append(conflicts, name)
			}
		}
		if len(safe) > 0 {
			decision = "deliver"
		}
		if len(conflicts) > 0 {
			decision = "reconcile"
		}
	}
	return object("id", t.str("id"), "state", t.str("state"), "files", files, "safe_increment", safe, "integrated", applied, "conflicts", conflicts, "decision", decision, "mode", "go-readonly")
}
