package main

import (
	"github.com/google/uuid"
	"slices"
	"strings"
)

func (p repository) unbound(t event) event {
	if t.str("state") != "planned" || t.str("thread") != "" || len(t.list("scope")) == 0 {
		return nil
	}
	var root, head string
	for _, line := range zlist(git(p.root, "worktree", "list", "--porcelain", "-z")) {
		k, v, _ := strings.Cut(line, " ")
		switch k {
		case "worktree":
			root = v
			head = ""
		case "HEAD":
			head = v
		case "branch":
			if v == "refs/heads/"+branch(t) {
				return object("status", "unbound_worktree", "head", head, "directory", root, "committed", head != t.str("base"), "next", "先核实未绑定工作树，禁止重复创建或开发")
			}
		}
	}
	return nil
}

func (s *session) recoverBinding(t event, args []string) event {
	s.manager()
	check(len(args) >= 5, "需要原会话、提交、凭据、依据和工作树")
	thread, head, ticket, evidence, dir := args[0], args[1], args[2], strings.TrimSpace(args[3]), resolved(args[4])
	r := t.obj("rotation")
	check(t.str("route") == "rollover" && r.str("phase") == "reserved" && t["fork_failure"] == nil && t["delivery"] == nil && t["directory"] == nil && t["dispatch_id"] == nil && ticket != "" && ticket == r.str("token") && evidence != "", "仅可接续未发出创建许可的换班预留")
	work := s.unbound(t)
	check(work.flag("committed") && work.str("head") == head && work.str("directory") == dir && !slices.Contains(r.list("existing"), dir), "工作树或提交不符")
	s.unused(t, thread, dir, true)
	s.belongs(dir)
	original := t.list("scope")
	if len(args) > 5 {
		check(args[5] == "--include" && len(args) > 6, "追加范围无效")
		validScope(args[6:])
		t.put("scope", append(slices.Clone(original), args[6:]...))
	}
	t.put("thread", thread)
	t.put("directory", dir)
	s.dependencies(t)
	s.verifyRotation(t)
	guard(t)
	st := s.desktopPreflight(t)
	check(st.bindable && st.turn != "" && st.parent == "" && st.created >= r.num("issued"), "原会话未就绪")
	current, paths := s.inspect(t, false)
	check(current == head && len(paths) > 0, "提交已变或缺少增量")
	s.linearChanges(t, t.str("base"), head)
	t.put("recovered_work", object("head", head, "original_scope", original, "evidence", evidence))
	t.put("routed_turn", st.turn)
	t.put("state", "running")
	t.put("delivery", "pending")
	t.put("dispatch_id", uuid.NewString())
	r.put("phase", "bound")
	delete(r, "existing")
	delete(r, "token")
	t.put("rotation", r)
	s.save(t)
	return object("id", t.str("id"), "delivery", "pending", "head", head, "next", "send")
}
