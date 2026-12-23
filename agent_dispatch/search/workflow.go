package main

import (
	"encoding/json"
	"fmt"
	"github.com/google/uuid"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
)

type options struct {
	pos   []string
	flags map[string][]string
}

func (o options) has(k string) bool { _, ok := o.flags[k]; return ok }
func (o options) get(k string) string {
	if v := o.flags[k]; len(v) > 0 {
		return v[0]
	}
	return ""
}
func parse(args []string, allowed string) options {
	valid := fields(allowed)
	o := options{flags: map[string][]string{}}
	for i := 0; i < len(args); i++ {
		if !strings.HasPrefix(args[i], "--") {
			o.pos = append(o.pos, args[i])
			continue
		}
		k := args[i][2:]
		check(valid[k] && (!o.has(k) || k == "dependency"), "参数无效或重复 "+k)
		start := i + 1
		switch k {
		case "send", "desktop", "readonly", "recoverable", "resume", "create", "prepare":
		case "dependency":
			check(i+2 < len(args) && !strings.HasPrefix(args[i+2], "--") && args[i+2] != "", "缺少依赖类型或 ID")
			i += 2
		case "after", "scope":
			for i+1 < len(args) && !strings.HasPrefix(args[i+1], "--") {
				i++
			}
			check(i >= start, "缺少参数 "+k)
		default:
			check(i+1 < len(args) && !strings.HasPrefix(args[i+1], "--"), "缺少参数 "+k)
			i++
		}
		o.flags[k] = append(o.flags[k], args[start:i+1]...)
	}
	return o
}
func validScope(scope []string) {
	for _, s := range scope {
		check(s != "." && filepath.IsLocal(s) && filepath.Clean(s) == s && !slices.Contains(strings.Split(s, "/"), ".git"), "范围须为仓库相对路径")
	}
}

// Overlap alone is advisory. An explicit dependency still controls activation.
func (s *session) scopeOwners(scope []string) []string {
	var owners []string
outer:
	for _, other := range s.items {
		if !slices.Contains([]string{"planned", "running", "review"}, other.str("state")) {
			continue
		}
		for _, a := range scope {
			for _, b := range other.list("scope") {
				x, y := strings.ToLower(a), strings.ToLower(b)
				if under(x, y) || under(y, x) {
					owners = append(owners, other.str("id"))
					continue outer
				}
			}
		}
	}
	slices.Sort(owners)
	return owners
}

func explicitBlockers(t event, by map[string]event) []string {
	missing := []string{}
	if t["dependencies"] == nil {
		return missing
	}
	var records []json.RawMessage
	if json.Unmarshal(t["dependencies"], &records) != nil {
		return []string{"unknown"}
	}
	for _, raw := range records {
		var edge event
		if json.Unmarshal(raw, &edge) != nil {
			var name string
			if json.Unmarshal(raw, &name) != nil {
				return []string{"unknown"}
			}
			edge = object("id", name, "kind", "code")
		}
		id := edge.str("id")
		ok := false
		switch edge.str("kind") {
		case "external":
			ok = edge.flag("satisfied")
		case "code", "test_ownership", "integration", "shared_file", "acceptance":
			ok = by[id].str("state") == "done"
		case "":
			ok = edge["kind"] == nil && by[id].str("state") == "done"
		}
		if !ok || id == "" {
			missing = append(missing, id)
		}
	}
	return missing
}
func (s *session) ready(t event) bool {
	if len(explicitBlockers(t, s.by)) > 0 {
		return false
	}
	for _, k := range t.list("after") {
		if s.by[k].str("state") != "done" {
			return false
		}
	}
	for _, k := range t.list("behind") {
		if !slices.Contains([]string{"cancel", "done"}, s.by[k].str("state")) {
			return false
		}
	}
	if !t.flag("parallel") {
		for _, o := range s.items {
			if o.str("id") == t.str("id") || slices.Contains([]string{"waiting", "done", "cancel"}, o.str("state")) {
				continue
			}
			for _, x := range o.list("scope") {
				for _, y := range t.list("scope") {
					if under(strings.ToLower(x), strings.ToLower(y)) || under(strings.ToLower(y), strings.ToLower(x)) {
						return false
					}
				}
			}
		}
	}
	return true
}
func (s *session) dependencies(t event) {
	check(s.ready(t), "依赖未完成")
	ids := append(t.list("after"), t.list("behind")...)
	if t["dependencies"] != nil {
		var edges []json.RawMessage
		checked(json.Unmarshal(t["dependencies"], &edges))
		for _, edge := range edges {
			var name string
			if json.Unmarshal(edge, &name) != nil {
				var d event
				checked(json.Unmarshal(edge, &d))
				if d.str("kind") != "" && d.str("kind") != "code" {
					continue
				}
				name = d.str("id")
			}
			ids = append(ids, name)
		}
	}
	for _, k := range ids {
		dep := s.by[k]
		if dep.str("state") == "done" && len(dep.list("scope")) > 0 {
			check(s.includes(dep, t.str("base")), "基线未包含依赖提交 "+k)
		}
	}
}

// Only a bound, matching handover supersedes an earlier author.
func (s *session) successor(owner, t event) event {
	for _, item := range s.items {
		source := s.by[item.obj("rotation").str("source")]
		if item["fork_failure"] != nil || source == nil || source.str("thread") != owner.str("thread") || item.str("thread") == "" || item.str("state") == "cancel" {
			continue
		}
		var v Task
		checked(json.Unmarshal(must(json.Marshal(item)), &v))
		if len(measure(v, t.list("scope"), t.str("goal"), s.prefix == "mobile").Risks) == 0 {
			owner = item
		}
	}
	return owner
}
func (s *session) choose(t event) event {
	type scored struct {
		info evidence
		task event
	}
	best := map[string]scored{}
	for _, v := range s.items {
		if v.str("state") == "cancel" || len(v.list("scope")) == 0 || v.str("thread") == "" {
			continue
		}
		var candidate Task
		checked(json.Unmarshal(must(json.Marshal(v)), &candidate))
		info := measure(candidate, t.list("scope"), t.str("goal"), s.prefix == "mobile")
		if info.Score == 0 || s.successor(v, t).str("thread") != candidate.Thread {
			continue
		}
		prior, found := best[candidate.Thread]
		if !found || len(info.Risks) == 0 && len(prior.info.Risks) > 0 || (len(info.Risks) == 0) == (len(prior.info.Risks) == 0) && info.Score >= prior.info.Score {
			best[candidate.Thread] = scored{info, v}
		}
	}
	var top scored
	ambiguous := false
	for _, v := range best {
		if len(v.info.Risks) > 0 {
			continue
		}
		if v.info.Score > top.info.Score {
			top = v
			ambiguous = false
		} else if v.info.Score == top.info.Score {
			ambiguous = true
		}
	}
	check(!ambiguous && (len(best) == 0 || top.task != nil), "候选不明确，先核对 candidates 再指定来源或 --base")
	return top.task
}
func (s *session) plan(op, id string, o options) event {
	s.manager()
	check(len(o.pos) == 0, "参数无效")
	t := s.by[id]
	base := o.get("base")
	if op == "plan" {
		check(t == nil && regexp.MustCompile("^[a-z0-9][a-z0-9-]*$").MatchString(id), "任务名重复或无效")
		check(o.has("scope") != o.has("readonly") && o.get("goal") != "" && o.get("accept") != "", "须明确目标、验收和范围")
		check(!(o.has("follow") && o.has("reuse")) && !(o.has("base") && (o.has("after") || o.has("reuse") || o.has("follow"))), "起点冲突")
		scope := append([]string{}, o.flags["scope"]...)
		validScope(scope)
		t = object("id", id, "state", "waiting", "parallel", true, "goal", o.get("goal"), "accept", o.get("accept"), "scope", scope)
		if o.has("risk") {
			check(slices.Contains(strings.Fields("high scenario decision outside"), o.get("risk")), "风险类型无效")
			check(!slices.Contains([]string{"decision", "outside"}, o.get("risk")), "请先取得明确决定或范围授权，再接单")
			t.put("risk", o.get("risk"))
		}
		s.assess(t)
		if deps := o.flags["dependency"]; len(deps) > 0 {
			edges := []event{}
			for i := 0; i < len(deps); i += 2 {
				kind, key := deps[i], deps[i+1]
				check(slices.Contains(strings.Fields("code shared_file test_ownership integration external acceptance"), kind), "未知依赖类型")
				check(kind == "external" || key != id && s.by[key] != nil, "依赖不存在或形成自环")
				edges = append(edges, object("kind", kind, "id", key))
			}
			t.put("dependencies", edges)
		}
		if owners := s.scopeOwners(scope); len(owners) > 0 {
			t.put("overlap_at_plan", owners)
		}
		if o.has("reason") {
			t.put("reason_override", o.get("reason"))
		}
		related := o.get("follow") + o.get("reuse")
		if related != "" {
			owner := s.by[related]
			check(owner.str("thread") != "" && owner.str("state") != "cancel" && len(scope) > 0 && len(owner.list("scope")) > 0, "需指定已绑定的写任务")
			t.put("related", related)
		} else if !o.has("after") && !o.has("dependency") && base == "" && len(scope) > 0 {
			if chosen := s.choose(t); chosen != nil {
				t.put("related", chosen.str("id"))
			}
		}
		if o.has("after") || o.has("dependency") {
			for _, k := range o.flags["after"] {
				check(s.by[k] != nil && s.by[k].str("state") != "cancel", "依赖不存在或已取消 "+k)
			}
			t.put("after", o.flags["after"])
			s.save(t)
			return t
		}
	} else {
		check(t.str("state") == "waiting" && s.ready(t) && base != "", "依赖未完成或缺少基线")
		check(t.str("standby") == "" && !t.flag("follow") && t.str("reuse") == "", "旧预授权队列须用原入口核实")
		if o.has("reason") {
			t.put("reason_override", o.get("reason"))
		}
		if prior := t.str("base"); prior != "" {
			git(s.root, "merge-base", "--is-ancestor", prior, commitAt(s.root, base))
		}
	}
	owner := s.by[t.str("related")]
	check(t.str("related") == "" || owner != nil, "原任务不存在")
	if owner != nil {
		owner = s.successor(owner, t)
		t.put("related", owner.str("id"))
	}
	s.prepare(t, owner, base)
	s.dependencies(t)
	delete(t, "hold")
	s.save(t)
	return s.planned(t)
}
func (s *session) planned(t event) event {
	if t.str("state") != "planned" {
		return t
	}
	out := maps.Clone(t)
	switch t.str("route") {
	case "rollover":
		return object("id", t.str("id"), "state", "planned", "route", "rollover", "phase", t.obj("rotation").str("phase"), "base", t.str("base"))
	case "fork":
		out.put("request", object("tool", "fork_thread", "arguments", object("threadId", t.str("parent"), "environment", object("type", "worktree")), "ticket", t.str("ticket"), "base", t.str("base"), "branch", branch(t)))
		delete(out, "existing_trees")
	case "new":
		if len(t.list("scope")) > 0 {
			out.put("request", object("tool", "create_thread", "environment", object("type", "worktree"), "branch", branch(t), "base", t.str("base"), "prompt", fmt.Sprintf("仅核对工作树、分支 %s 和基线 %s，等待总指挥绑定，禁止开发或派发。", branch(t), t.str("base"))))
		}
	}
	return out
}
func binding(t event) event {
	out := event{}
	for _, k := range strings.Fields("id base head thread paths") {
		out[k] = t[k]
	}
	return out
}
func reviewToken(t event) string {
	rev := t.str("review_revision")
	if rev == "" {
		rev = fmt.Sprint(t.num("review_revision"))
	}
	if t["review_revision"] == nil {
		rev = t.str("id") + "-legacy"
	}
	return t.str("head") + "@" + rev
}

// Legacy events predate the delivery field. A present value must affirm a claim.
func claimedReview(t event) bool {
	return t["delivery"] == nil || t.str("delivery") == "claimed"
}

func (s *session) verified(t event) {
	check(claimedReview(t), "验收任务尚未认领")
	check(t.str("state") == "review" && (t.obj("rescue") == nil || t.obj("rescue").str("state") == "claimed"), "仅限验收中且已认领")
	if len(t.list("scope")) > 0 {
		check(t.obj("local_review") != nil && canonical(t.obj("local_review")) == canonical(binding(t)) && strings.TrimSpace(t.str("review")) != "", "核对记录失效或历史审批需原入口")
	}
	head, paths := s.inspect(t, false)
	check(head == t.str("head") && slices.Equal(paths, t.list("paths")), "验收对象变化")
}
func (s *session) nextEvent() int64 {
	var n int64
	checked(s.tx.QueryRow("select coalesce(max(rowid),0)+1 from events").Scan(&n))
	return n
}
func (s *session) annotate(t event, done bool) (out event) {
	out = maps.Clone(t)
	defer func() { _ = recover() }()
	base := filepath.Join(s.common, s.prefix+"-board")
	if !regular(base+".enabled") || !regular(base+".sqlite3") || string(must(os.ReadFile(base+".enabled"))) != "1" {
		return
	}
	var task Task
	checked(json.Unmarshal(must(json.Marshal(t)), &task))
	if done && len(task.Paths) > 0 {
		db := must(writer(base + ".sqlite3"))
		defer db.Close()
		tx := must(db.Begin())
		defer tx.Rollback()
		n := must(noteFor(tx, s.root, "delivery", input{Task: task.ID}, map[string]Task{task.ID: task}, role{}))
		must(storeNote(tx, n))
		checked(project(tx, false))
		checked(tx.Commit())
		out.put("board_written", true)
	}
	if text := autoRead(s.repository, task); text != "" {
		out.put("board", text)
	}
	return
}
func (s *session) release(finished event) event {
	out := maps.Clone(finished)
	ready := []string{}
	for _, q := range s.items {
		if q.str("state") != "waiting" || !s.ready(q) {
			continue
		}
		ready = append(ready, q.str("id"))
		// At most one approved continuation per binding. No cross-worker send.
		if !q.flag("follow") || q.flag("parallel") || !slices.Contains(append(q.list("after"), q.list("behind")...), finished.str("id")) {
			continue
		}
		prev := s.by[q.str("reuse")]
		same := prev.str("thread") == actor()
		if same && (q.str("standby") != "" || out["continue"] != nil || finished.str("state") != "done" || prev.str("directory") != finished.str("directory") || branch(prev) != branch(finished)) || !same && !liveOffer(q) {
			continue
		}
		func() {
			defer func() { _ = recover() }()
			candidate := maps.Clone(q)
			s.target(prev.str("thread"))
			latest := prev
			for _, o := range s.items {
				if o.str("thread") == prev.str("thread") || o.str("directory") == prev.str("directory") {
					check(o.str("state") == "done" || o.str("state") == "cancel", "会话占用")
					if o.str("state") == "done" && o.str("thread") == prev.str("thread") && o.str("directory") == prev.str("directory") && branch(o) == branch(prev) {
						latest = o
					}
				}
			}
			if same {
				latest = finished
			}
			check(latest.str("state") == "done", "来源未完成")
			candidate.put("base", tip(latest))
			candidate.put("directory", prev.str("directory"))
			candidate.put("thread", prev.str("thread"))
			candidate.put("branch", branch(prev))
			candidate.put("route", "reuse")
			candidate.put("state", "running")
			candidate.put("delivery", "continue")
			candidate.put("dispatch_id", uuid.NewString())
			s.dependencies(candidate)
			s.inspect(candidate, true)
			guard(candidate)
			check(len(s.drift(candidate.str("directory"), candidate.list("scope"))) == 0, "范围变化")
			prompt := ""
			if same {
				prompt = s.prompt(candidate)
			} else {
				check(liveOffer(q), "等待已过期")
			}
			checked(saveEvent(s.tx, candidate))
			if same {
				out.put("continue", prompt)
			} else {
				out.put("standby", append(out.list("standby"), candidate.str("id")))
			}
			maps.Copy(q, candidate)
			ready = ready[:len(ready)-1]
		}()
	}
	out.put("ready", ready)
	return out
}
func (s *session) transition(op string, t event, o options) event {
	if op == "claim" {
		s.target(actor())
		check(actor() == t.str("thread") && must(os.Getwd()) == t.str("directory"), "非绑定会话或工作树")
	} else if op == "withdraw" || op == "cancel" && (t.str("thread") == "" || actor() == s.auth.Current) {
		s.manager()
	} else {
		s.owner(t)
	}
	if prior := s.startOperation(t.str("id"), op, o); prior != nil {
		return prior
	}
	state := t.str("state")
	delivery := t.str("delivery")
	if op == "claim" {
		s.target(actor())
		check(actor() == t.str("thread") && must(os.Getwd()) == t.str("directory"), "非绑定会话或工作树")
		check(state == "running" && slices.Contains([]string{"prepared", "sending", "sent", "continue", "uncertain"}, delivery), "未送达或已认领，禁止重复执行")
		s.dependencies(t)
		s.inspect(t, true)
		s.verifyRotation(t)
		if t.flag("route_check") && t["recovered_work"] == nil {
			check(len(s.drift(t.str("directory"), t.list("scope"))) == 0, "派发后主目录变化")
		}
		if delivery == "continue" {
			guard(t)
		}
		t.put("delivery", "claimed")
		s.assess(t)
		delete(t, "reason")
		checked(saveEvent(s.tx, t))
		out := s.annotate(t, false)
		checked(s.operation.record(s.tx, out))
		checked(s.tx.Commit())
		return out
	}
	if op == "withdraw" {
		s.manager()
		check(state == "running" && slices.Contains([]string{"sent", "prepared", "sending", "uncertain", "continue", "failed"}, delivery), "仅可核实后撤销未认领投递")
		s.inspect(t, true)
		op = "cancel"
	} else if op == "cancel" && (t.str("thread") == "" || actor() == s.auth.Current && slices.Contains([]string{"pending", "native", "mismatch"}, delivery)) {
		s.manager()
	} else {
		s.owner(t)
	}
	if op == "checkpoint" {
		check(len(o.pos) == 3 && o.pos[0] == reviewToken(t) && strings.TrimSpace(o.pos[1]) != "" && strings.TrimSpace(o.pos[2]) != "", "断点令牌过期或证据缺失")
		s.verified(t)
		if t["review_id"] == nil {
			if t["review_revision"] != nil {
				t["review_id"] = t["review_revision"]
			} else {
				t.put("review_id", "legacy")
			}
		}
		point := object("verified", strings.TrimSpace(o.pos[1]), "next", strings.TrimSpace(o.pos[2]))
		if o.has("recoverable") {
			check(delivery == "claimed" && t.str("turn_id") != "" && s.integrated(t) == "integrated", "缺少可恢复证据")
			point.put("recoverable", true)
			point.put("at", time.Now().Unix())
		}
		t.put("checkpoint", point)
		t.put("review_revision", s.nextEvent())
	} else {
		check(len(o.pos) == 1 && strings.TrimSpace(o.pos[0]) != "", "缺少证据")
		switch op {
		case "review":
			check(state == "running" && claimedReview(t), "请先认领在办任务")
			head, paths := s.inspect(t, false)
			if rec := t.obj("reconciliation"); rec != nil {
				git(s.root, "merge-base", "--is-ancestor", rec.str("head"), head)
			}
			if len(t.list("scope")) > 0 {
				check(len(paths) > 0 && os.Getenv(s.env()+"_DELIVERY_TASK") == "", "写任务无差异或已持锁")
			}
			t.put("head", head)
			t.put("paths", paths)
			t.put("review_revision", s.nextEvent())
			t.put("state", "review")
			s.assess(t)
			if len(t.list("scope")) > 0 {
				t.put("local_review", binding(t))
			}
		case "done":
			s.checkDeliveryPlan(t)
			s.requireAssurance(t, true)
			s.dependencies(t)
			check(t["repair"] == nil && t["recheck"] == nil, "公共修复及接续须使用项目 Python 入口 done --regression")
			s.verified(t)
			if len(t.list("scope")) > 0 {
				check(s.prefix == "agent", "项目验收须使用项目适配入口")
				if o.has("exempt") {
					kind := o.get("exempt")
					check(slices.Contains([]string{"docs", "tools", "design"}, kind) && category(t.list("paths"), false) == kind, "豁免类型不符")
					t.put("exempt", kind)
				}
				check(s.integrated(t) == "integrated", "主目录未完整整合本次增量")
			}
			t.put("state", "done")
			t.put("acked", true)
			t.put("event_id", s.nextEvent())
		case "cancel":
			check(slices.Contains([]string{"waiting", "planned", "running", "blocked", "review"}, state), "任务已结束")
			t.put("state", "cancel")
		default:
			check(false, "未知状态")
		}
		t.put(op, o.pos[0])
	}
	if op == "done" || op == "cancel" {
		checked(saveEvent(s.tx, t))
		out := s.release(t)
		if op == "done" {
			id := t.str("id")
			n := version(s.tx, id)
			for _, kind := range []string{"notice", "board"} {
				checked(queueEffect(s.tx, id, n, kind))
			}
			result := maps.Clone(out)
			checked(s.operation.record(s.tx, result))
			checked(s.tx.Commit())
			consumeEffect(s.db, id, n, "board", func() string {
				if len(t.list("paths")) == 0 || !regular(filepath.Join(s.common, s.prefix+"-board.enabled")) {
					return "disabled"
				}
				annotated := s.annotate(out, true)
				if !annotated.flag("board_written") {
					return "unknown"
				}
				return "written"
			})
			consumeEffect(s.db, id, n, "notice", func() string { return notifyCommitted(s.common, s.prefix, t, postNotice) })
			return result
		}
		checked(s.operation.record(s.tx, out))
		checked(s.tx.Commit())
		return out
	}
	checked(saveEvent(s.tx, t))
	out := s.annotate(t, false)
	out.put("review_token", reviewToken(t))
	checked(s.operation.record(s.tx, out))
	checked(s.tx.Commit())
	return out
}

func (p repository) deliver(args []string) int {
	resume := len(args) > 0 && args[0] == "--resume"
	if resume {
		args = args[1:]
	}
	check(len(args) >= 2, "请提供整合命令")
	key := args[0]
	lock := p.lock(key, false)
	defer lock.Close()
	stage := func() string {
		s := p.open()
		defer s.close()
		t := s.by[key]
		s.owner(t)
		s.verified(t)
		s.dependencies(t)
		s.checkDeliveryPlan(t)
		s.requireAssurance(t, false)
		return s.integrated(t)
	}()
	check(stage == "pending" && !resume || stage == "integrated" && resume, "整合状态不符，冲突由原执行 Agent 运行 reconcile "+key+"，已整合用 --resume")
	cmd := exec.Command(args[1], args[2:]...)
	cmd.Dir = p.root
	cmd.Stdin = os.Stdin
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	cmd.ExtraFiles = []*os.File{lock}
	env := p.env()
	cmd.Env = append(os.Environ(), env+"_DELIVERY_TASK="+key, env+"_DELIVERY_FD=3", env+"_INTEGRATION="+stage)
	if err := cmd.Run(); err != nil {
		if exit, ok := err.(*exec.ExitError); ok {
			return exit.ExitCode()
		}
		panic(err)
	}
	return 0
}

// Standby is only for an older, explicitly approved follow-up. New plans never
// create it. No process sends a message on timeout, wake-up or loss of stdout.
func (s *session) offer(q, observed event) event {
	s.manager()
	prev := s.by[q.str("reuse")]
	check(q.str("state") == "waiting" && q.flag("follow") && !q.flag("parallel") && q.str("standby") == "" && prev.str("state") == "done" && !s.ready(q), "没有可预留的旧预授权队列")
	for _, k := range q.list("after") {
		check(s.by[k] != nil && s.by[k].str("state") != "cancel", "前置已取消")
	}
	s.unused(q, prev.str("thread"), prev.str("directory"), false)
	check(s.desktopPreflight(prev).safe && observation(observed, prev) == "idle", "未核实空闲")
	start := maps.Clone(prev)
	start.put("base", tip(prev))
	start.put("route", "reuse")
	s.inspect(start, true)
	guard(start)
	check(observation(observed, prev) == "idle", "观察过期")
	q.put("standby", "offered")
	q.put("expires", now()+120)
	s.save(q)
	return object("directory", prev.str("directory"), "command", s.entry()+" wait-ready "+q.str("id"))
}
func liveOffer(q event) bool {
	if q.number("expires") <= now() {
		return false
	}
	pid := q.num("wait_pid")
	return q.str("standby") == "offered" && pid == 0 || q.str("standby") == "waiting" && pid > 0 && syscall.Kill(int(pid), 0) == nil
}
func (p repository) waitReady(key string, args []string) event {
	seconds := 600
	if len(args) > 0 {
		check(len(args) == 2 && args[0] == "--seconds", "等待参数无效")
		seconds = must(strconv.Atoi(args[1]))
	}
	check(seconds >= 1 && seconds <= 900, "等待上限 900 秒")
	deadline := time.Now().Add(time.Duration(seconds) * time.Second)
	step := func(first bool) event {
		s := p.open()
		defer s.close()
		q := s.by[key]
		prev := s.by[q.str("reuse")]
		s.target(actor())
		check(q.flag("follow") && prev.str("thread") == actor() && prev.str("directory") == must(os.Getwd()), "非预留会话")
		if first {
			check(q.str("standby") == "offered" && liveOffer(q), "预留已消费或过期")
			guard(object("thread", actor(), "directory", prev.str("directory"), "scope", q.list("scope"), "route", "reuse"))
			q.put("standby", "waiting")
			q.put("wait_pid", os.Getpid())
			q.put("expires", now()+float64(seconds))
		}
		check(q.str("standby") == "waiting" && int(q.num("wait_pid")) == os.Getpid(), "等待归属变化")
		if q.str("state") == "running" && q.str("delivery") == "continue" {
			check(q.str("thread") == actor() && q.str("directory") == prev.str("directory"), "目标变化")
			s.verifyStart(q)
			text := s.prompt(q)
			if first {
				s.save(q)
			}
			return object("continue", text)
		}
		check(q.str("state") == "waiting" && q.str("hold") == "", "需核实预派任务")
		if !time.Now().Before(deadline) {
			q.put("standby", "expired")
			q.put("expires", 0)
			s.save(q)
			panic("等待结束，保留待办，禁止重发")
		}
		if first {
			s.save(q)
		}
		return nil
	}
	for first := true; ; first = false {
		if result := step(first); result != nil {
			return result
		}
		time.Sleep(min(time.Second, time.Until(deadline)))
	}
}
