package main

import (
	"slices"
	"strings"
)

// Include archived threads and the entire reservation second, even across pages.
func forkChildren(c channel, parent string, issued int64) []event {
	var children []event
	for _, archived := range []bool{false, true} {
		seen := map[string]bool{}
		previous := int64(1<<63 - 1)
		params := object("archived", archived, "sortKey", "created_at", "sortDirection", "desc", "limit", 100, "modelProviders", []string{})
		for {
			page := c.call("thread/list", params)
			check(string(page["data"]) != "null", "分叉记录不明")
			for _, row := range page.rows("data") {
				created := row.num("createdAt")
				check(created > 0 && created <= previous, "分叉时间不明")
				previous = created
				if created >= issued && row.str("forkedFromId") == parent {
					check(!archived && row.str("id") != "" && row.str("cwd") != "", "分叉已归档或身份不明")
					children = append(children, row)
				}
			}
			if previous < issued || page["nextCursor"] == nil || string(page["nextCursor"]) == "null" {
				break
			}
			cursor := page.str("nextCursor")
			check(cursor != "" && !seen[cursor], "分叉分页不明")
			seen[cursor] = true
			params.put("cursor", cursor)
		}
	}
	return children
}

func (s *session) inspectChildren(owner event, parent string, issued int64) []event {
	resume := s.pauseWriter()
	defer resume()
	c := s.dial()
	defer c.close()
	if owner != nil {
		inspectDesktop(c, owner)
	}
	return forkChildren(c, parent, issued)
}

func (s *session) resolveFork(t event, args []string) event {
	s.manager()
	check((len(args) == 1 || len(args) == 2 && args[1] == "--failed") && args[0] != "" && t.str("ticket") == args[0] && t.str("state") == "planned" && t.str("route") == "fork" && t.num("issued") > 0, "分叉凭据失效")
	for _, k := range strings.Fields("thread directory dispatch_id delivery native_token turn_id claimed rotation") {
		check(t[k] == nil, "任务已使用")
	}
	owner := s.by[t.str("related")]
	parent := t.str("parent")
	check(parent != "" && owner.str("thread") == parent && owner.str("directory") == t.str("parent_directory") && owner.str("state") != "cancel", "分叉来源冲突")
	for _, v := range s.items {
		check(v.str("id") == t.str("id") || v.str("parent") != parent || v.str("state") != "planned", "并发预留冲突")
	}
	children := s.inspectChildren(owner, parent, t.num("issued"))
	var fresh []string
	for _, dir := range s.trees() {
		if !slices.Contains(t.list("existing_trees"), dir) {
			fresh = append(fresh, dir)
		}
	}
	if len(children) > 0 {
		thread, dir := children[0].str("id"), children[0].str("cwd")
		check(len(children) == 1 && slices.Equal(fresh, []string{dir}), "分叉目标冲突")
		s.unused(t, thread, dir, true)
		s.belongs(dir)
		st := s.desktopPreflight(object("thread", thread, "directory", dir))
		check(st.bindable && st.parent == parent && st.created >= t.num("issued"), "分叉身份或状态不符")
		return object("route", "fork", "thread", thread, "directory", dir, "ticket", args[0])
	}
	check(len(args) == 2 && len(fresh) == 0 && git(s.root, "branch", "--list", branch(t)) == "", "未确认分叉失败或出现新工作树、分支，暂停")
	n := countWorker(owner)
	check(n >= 0, "压缩次数未知")
	t.put("fork_failure", object("source", owner.str("id"), "issued", t.num("issued"), "reason", "explicit_failure"))
	old := t.str("base")
	s.rotate(t, owner, n, "")
	git(s.root, "merge-base", "--is-ancestor", old, t.str("base"))
	s.dependencies(t)
	s.save(t)
	return s.planned(t)
}
