package main

import (
	"database/sql"
	"encoding/json"
	"github.com/google/uuid"
)

func (p repository) integrationPrepare(id string) event { return p.integration(id, "", false) }
func (p repository) integrationApply(id, token string) event {
	check(token != "", "缺少整合令牌")
	return p.integration(id, token, false)
}

func (p repository) integration(id, token string, verifyOnly bool) event {
	lock := p.lock(id, false)
	defer lock.Close()
	s := p.open()
	defer s.close()
	s.manager()
	t := s.by[id]
	check(t != nil && len(t.list("scope")) > 0 && t.str("delivery") == "claimed" && t.str("dispatch_id") != "", "缺少认领或范围证据")
	check(t["repair"] == nil && t["recheck"] == nil, "公共修复须走专项验收")
	s.verified(t)
	s.dependencies(t)
	s.requireAssurance(t, false)
	main := git(p.root, "rev-parse", "HEAD")
	signature := fingerprint(canonical([]any{p.common, p.prefix, s.auth, actor(), main, version(s.tx, id), t}))
	d, patch := p.delta(t)
	check(d.Status != "inspect", "净增量冲突")
	_, err := s.tx.Exec("create table if not exists integration_plans(id text primary key,data text not null)")
	checked(err)
	var raw string
	var plan event
	err = s.tx.QueryRow("select data from integration_plans where id=?", id).Scan(&raw)
	if err == nil {
		checked(json.Unmarshal([]byte(raw), &plan))
	} else if err != sql.ErrNoRows {
		panic(err)
	}
	if verifyOnly {
		check(plan.str("signature") == signature && plan.str("token") == token && token != "" && plan.str("status") == "applying" && d.Status == "integrated", "仅可核实中断且已完整应用的整合")
		plan.put("status", "applied")
		plan.put("recovered", true)
	} else if token == "" {
		check(plan.str("status") != "applying", "整合中断，先核实原计划")
		if plan.str("status") == "applied" && (plan.str("head") == "" || plan.str("head") == t.str("head")) {
			check(d.Status == "integrated", "已消费令牌，主目录已变化")
		}
		if plan.str("signature") == signature {
			check(plan.str("status") == "prepared" && plan.str("digest") == d.Digest || plan.str("status") == "applied" && d.Status == "integrated", "计划变化，须重新审查")
			return plan
		}
		check(d.Status == "pending", "仅允许准备完整且未应用的净增量")
		plan = object("id", id, "head", t.str("head"), "main", main, "files", d.Missing, "signature", signature, "digest", d.Digest, "token", uuid.NewString(), "status", "prepared")
	} else {
		check(plan.str("signature") == signature && plan.str("token") == token, "整合凭据或版本已变化")
		if plan.str("status") == "applied" {
			check(d.Status == "integrated", "已消费令牌，主目录已变化")
			return object("id", id, "status", "applied", "idempotent", true)
		}
		check(plan.str("status") == "prepared" && d.Status == "pending" && d.Digest == plan.str("digest"), "净增量变化，核对现场")
		// Consume before touching Git. A crash leaves an explicit reconciliation
		// point even if the worktree is later reverted to the preimage.
		plan.put("status", "applying")
		_, err = s.tx.Exec("update integration_plans set data=? where id=?", canonical(plan), id)
		checked(err)
		checked(s.tx.Commit())
		s.tx = must(s.db.Begin())
		check(canonical(must(control(s.tx))) == canonical(s.auth) && canonical(must(latest(s.tx))) == canonical(s.items), "任务或授权已变化")
		s.verified(t)
		s.dependencies(t)
		s.requireAssurance(t, false)
		again, _ := p.delta(t)
		check(again.Digest == d.Digest && again.Status == d.Status && git(p.root, "rev-parse", "HEAD") == main, "主目录变化")
		checked(command(p.root, "", patch, "apply", "-").Run())
		after, _ := p.delta(t)
		check(after.Status == "integrated", "结果未确认，禁止重试")
		plan.put("status", "applied")
	}
	_, err = s.tx.Exec("insert or replace into integration_plans values(?,?)", id, string(must(json.Marshal(plan))))
	checked(err)
	checked(s.tx.Commit())
	return plan
}

// An owner resuming delivery cannot bypass an interrupted or consumed manager plan.
func (s *session) checkDeliveryPlan(t event) {
	var exists bool
	checked(s.tx.QueryRow("select exists(select 1 from sqlite_master where type='table' and name='integration_plans')").Scan(&exists))
	if !exists {
		return
	}
	var raw string
	err := s.tx.QueryRow("select data from integration_plans where id=?", t.str("id")).Scan(&raw)
	if err == sql.ErrNoRows {
		return
	}
	checked(err)
	var plan event
	checked(json.Unmarshal([]byte(raw), &plan))
	check(plan.str("status") != "applying", "整合中断，先核实原计划")
	if plan.str("status") == "applied" && (plan.str("head") == "" || plan.str("head") == t.str("head")) {
		d, _ := s.delta(t)
		check(d.Status == "integrated", "已消费令牌，主目录已变化")
	}
}
