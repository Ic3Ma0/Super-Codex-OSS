package main

import (
	"context"
	"encoding/json"
	"fmt"
	"github.com/google/uuid"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"
)

func (s *session) close() { s.tx.Rollback(); s.db.Close() }
func (s *session) save(t event) {
	checked(saveEvent(s.tx, t))
	if s.operation != nil {
		checked(s.operation.record(s.tx, s.planned(t)))
	}
	checked(s.tx.Commit())
}
func (s *session) handoff(args []string) event {
	check(must(os.Getwd()) == s.root && actor() != "" && len(args) > 0, "请在主目录交接")
	var raw string
	checked(s.tx.QueryRow("select data from coordinator where id=1").Scan(&raw))
	var r event
	checked(json.Unmarshal([]byte(raw), &r))
	pending := r.str("pending")
	create := false
	switch args[0] {
	case "reserve":
		check(actor() == s.auth.Current, "当前会话不是总指挥")
		if s.auth.Pending == nil {
			r.put("pending", "creating")
			create = true
		}
	case "offer":
		check(actor() == s.auth.Current && len(args) == 2 && (pending == "creating" || pending == args[1]), "先预留交接，禁止更换已指定的接班人")
		k := args[1]
		s.target(k)
		check(regexp.MustCompile("^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$").MatchString(k), "接班 ID 无效")
		for _, t := range s.items {
			check(t.str("thread") != k, "执行会话不能接班")
		}
		s.verifySuccessor(k)
		r.put("pending", k)
	case "accept":
		if actor() == s.auth.Current && s.auth.Pending == nil {
			r.put("create", false)
			return r
		}
		check(pending == actor() && actor() != "creating", "非指定接班会话")
		s.verifySuccessor(actor())
		r.put("current", actor())
		r.put("retired", append(s.auth.Retired, s.auth.Current))
		r.put("pending", nil)
	default:
		check(false, "未知交接操作")
	}
	_, e := s.tx.Exec("update coordinator set data=? where id=1", string(must(json.Marshal(r))))
	checked(e)
	checked(s.tx.Commit())
	r.put("create", create)
	return r
}
func (s *session) unused(t event, thread, dir string, fresh bool) {
	s.target(thread)
	check(thread != actor() || t.str("route") == "rollover" && t.str("state") == "planned", "不能派给当前会话")
	for _, v := range s.items {
		if v.str("id") == t.str("id") {
			continue
		}
		if !fresh && slices.Contains([]string{"done", "cancel"}, v.str("state")) {
			continue
		}
		check(v.str("thread") != thread && v.str("directory") != dir && (v.str("standby") == "" || s.by[v.str("reuse")].str("thread") != thread), "工作树或会话已占用")
	}
}
func (s *session) rotate(t, owner event, n int, revision string) {
	check((n >= 2 || t["fork_failure"] != nil && t.str("route") == "fork") && len(t.list("scope")) > 0, "未达到换班条件")
	s.belongs(owner.str("directory"))
	check(git(owner.str("directory"), "branch", "--show-current") == branch(owner), "换班来源分支不符")
	lock := s.lock("", false)
	defer lock.Close()
	base, main, accepted, excluded := s.snapshot(t)
	if revision != "" && revision != tip(owner) {
		git(s.root, "merge-base", "--is-ancestor", commitAt(s.root, revision), base)
	}
	token := uuid.NewString()
	name := "codex/" + t.str("id")
	if git(s.root, "branch", "--list", name) != "" {
		name += "-rollover-" + token[:8]
	}
	for _, key := range strings.Fields("reuse routed_turn follow standby wait_pid expires parent parent_directory ticket existing_trees issued worker_count hold thread directory dispatch_id delivery") {
		delete(t, key)
	}
	t.put("route", "rollover")
	t.put("branch", name)
	t.put("base", base)
	t.put("state", "planned")
	t.put("related", owner.str("id"))
	t.put("route_check", true)
	t.put("rotation", object("source", owner.str("id"), "count", n, "main", main, "accepted", accepted, "excluded", excluded, "phase", "reserved", "token", token, "issued", time.Now().Unix(), "existing", s.trees()))
	git(s.root, "update-ref", "refs/agent-rollover/"+token, base, "")
}
func (s *session) convert(t event) bool {
	if !slices.Contains([]string{"fork", "reuse"}, t.str("route")) {
		return false
	}
	if !(t.str("state") == "running" && slices.Contains([]string{"native", "pending"}, t.str("delivery")) || t.str("state") == "planned" && t.str("route") == "fork") {
		return false
	}
	owner := s.by[t.str("related")]
	if owner == nil {
		owner = s.by[t.str("reuse")]
	}
	n := countWorker(owner)
	check(n >= 0, "压缩次数未知")
	if n < 2 {
		return false
	}
	fresh := event{}
	for _, k := range strings.Fields("id goal scope accept after behind dependencies repair parallel reason_override risk failed_rounds assurance") {
		if t[k] != nil {
			fresh[k] = t[k]
		}
	}
	s.rotate(fresh, owner, n, "")
	s.dependencies(fresh)
	s.save(fresh)
	return true
}
func (s *session) rotation(t event, op string, args []string) event {
	if op == "rollover" {
		s.manager()
		if s.convert(t) {
			return object("id", t.str("id"), "route", "rollover", "phase", "reserved", "create", false)
		}
	}
	r := t.obj("rotation")
	check(t.str("route") == "rollover" && r != nil, "没有换班预留")
	out := object("id", t.str("id"), "route", "rollover", "phase", r.str("phase"), "create", false)
	if op == "arrive" {
		check(len(args) == 1 && t.str("state") == "planned" && r.str("phase") == "creating" && r.str("token") == args[0], "预留失效或已登记")
		dir := must(os.Getwd())
		s.unused(t, actor(), dir, true)
		s.belongs(dir)
		check(!slices.Contains(r.list("existing"), dir) && git(dir, "branch", "--show-current") == "" && git(dir, "rev-parse", "HEAD") == r.str("main"), "需要预留的独立 detached 工作树")
		incoming := object("thread", actor(), "directory", dir, "route", "rollover")
		check(countWorker(incoming) == 0, "新会话日志不符")
		st := s.desktopPreflight(incoming)
		check(st.parent == "" && st.created >= r.num("issued"), "会话来源或时间不符")
		r.put("thread", actor())
		r.put("directory", dir)
		r.put("phase", "arrived")
		out.put("phase", "arrived")
	} else {
		s.manager()
		if t.str("state") != "planned" {
			out.put("phase", t.str("state"))
			if t.str("state") == "running" {
				out.put("phase", "bound")
				out.put("thread", t.str("thread"))
				out.put("delivery", t.str("delivery"))
			}
			return out
		}
		switch {
		case len(args) == 3 && args[0] == "--retry":
			check(r.str("phase") == "creating" && r.str("token") == args[1] && strings.TrimSpace(args[2]) != "", "仅可在确认未创建后重置原预留")
			r.put("token", uuid.NewString())
			r.put("retry", args[2])
			r.put("phase", "reserved")
			out.put("phase", "reserved")
		case r.str("phase") == "reserved" && slices.Equal(args, []string{"--create"}):
			check(s.unbound(t) == nil, "未绑定工作树，核实 recover-binding，禁止重复创建")
			s.verifyRotation(t)
			name := git(s.root, "branch", "--show-current")
			check(name != "" && git(s.root, "rev-parse", "refs/heads/"+name) == r.str("main"), "主目录分支不符")
			r.put("phase", "creating")
			r.put("issued", time.Now().Unix())
			out.put("phase", "creating")
			out.put("create", true)
			out.put("branch", name)
			out.put("prompt", fmt.Sprintf("换班预登记。仅在新独立工作树执行 %s arrive %s %s。禁止开发、改分支或派发，立即结束本轮。", s.entry(), t.str("id"), r.str("token")))
		case r.str("phase") == "arrived":
			st := s.desktopPreflight(r)
			if st.bindable && st.turn != "" {
				out.put("phase", "ready")
				out.put("thread", r.str("thread"))
				out.put("directory", r.str("directory"))
				out.put("ticket", r.str("token"))
			}
			return out
		default:
			return out
		}
	}
	t.put("rotation", r)
	s.save(t)
	return out
}
func (s *session) bind(t event, thread, dir, ticket string) {
	check(len(blockers(t, s.by)) == 0, "依赖未满足")
	check(t.str("state") == "planned", "任务已派发或已结束")
	dir = resolved(dir)
	route := t.str("route")
	check(actor() != thread, "不能派给当前会话")
	s.unused(t, thread, dir, route != "reuse")
	s.belongs(dir)
	t.put("thread", thread)
	t.put("directory", dir)
	if s.observed != nil {
		check(observation(s.observed, t) == "idle", "绑定前桌面未确认空闲")
	}
	if len(t.list("scope")) > 0 {
		st := s.desktopPreflight(t)
		switch route {
		case "fork":
			check(st.bindable && ticket != "" && ticket == t.str("ticket") && thread != t.str("parent") && !slices.Contains(t.list("existing_trees"), dir) && st.parent == t.str("parent") && st.created >= t.num("issued"), "分叉凭据或来源不符")
			if s.observed != nil && git(dir, "branch", "--show-current") == "" {
				guard(t)
				check(git(dir, "rev-parse", "HEAD") == t.str("base") && git(dir, "status", "--porcelain", "--untracked-files=all") == "", "分叉基线不符")
				git(dir, "checkout", "--no-overwrite-ignore", "-q", "-b", branch(t))
			}
			delete(t, "existing_trees")
		case "rollover":
			r := t.obj("rotation")
			check(r.str("phase") == "arrived" && ticket == r.str("token") && r.str("thread") == thread && r.str("directory") == dir && st.bindable && st.turn != "" && st.parent == "" && st.created >= r.num("issued") && countWorker(t) == 0, "换班目标未就绪")
			lock := s.lock("", false)
			defer lock.Close()
			s.verifyRotation(t)
			check(git(dir, "status", "--porcelain", "--untracked-files=all") == "", "工作树不干净")
			if git(dir, "branch", "--show-current") != branch(t) {
				check(git(dir, "branch", "--show-current") == "" && git(dir, "rev-parse", "HEAD") == r.str("main"), "换班基线不符")
				git(dir, "checkout", "--no-overwrite-ignore", "-q", "-b", branch(t), t.str("base"))
			}
			check(len(s.drift(dir, t.list("scope"))) == 0, "换班范围版本不同")
			r.put("phase", "bound")
			for _, k := range []string{"token", "existing", "thread", "directory"} {
				delete(r, k)
			}
			t.put("rotation", r)
		case "reuse":
			check(st.idle && st.turn == t.str("routed_turn"), "桌面状态变化")
		case "new":
			check(ticket == "" && st.parent == "" && st.bindable, "新会话来源或状态不符")
		default:
			check(false, "未知路由")
		}
		if st.turn != "" {
			t.put("routed_turn", st.turn)
		}
		t.put("worker_count", guard(t))
	}
	s.inspect(t, true)
	t.put("state", "running")
	t.put("delivery", "pending")
	t.put("dispatch_id", uuid.NewString())
}
func commitAt(root, rev string) string {
	if rev == "" {
		rev = "HEAD"
	}
	return git(root, "rev-parse", "--verify", "--end-of-options", rev+"^{commit}")
}
func (s *session) entry() string {
	return "'" + strings.ReplaceAll(must(os.Executable()), "'", "'\\''") + "' core --prefix " + s.prefix
}
func (s *session) prepare(t event, owner event, rev string) {
	base := commitAt(s.root, rev)
	t.put("state", "planned")
	t.put("base", base)
	t.put("environment", object("type", "worktree"))
	if owner == nil {
		t.put("route", "new")
		return
	}
	s.target(owner.str("thread"))
	check(owner.str("thread") != actor() && owner.str("state") != "cancel" && len(owner.list("scope")) > 0 && len(t.list("scope")) > 0, "原任务不符")
	var v Task
	checked(json.Unmarshal(must(json.Marshal(owner)), &v))
	if strings.TrimSpace(t.str("reason_override")) == "" {
		check(len(measure(v, t.list("scope"), t.str("goal"), s.prefix == "mobile").Risks) == 0, "需提供复用理由")
		chosen := s.choose(t)
		check(chosen != nil && chosen.str("thread") == v.Thread, "指定来源不匹配，需核实并提供理由")
	}
	n := countWorker(owner)
	check(n >= 0, "执行会话压缩次数未知")
	if n >= 2 {
		s.rotate(t, owner, n, rev)
		return
	}
	dir, thread := v.Directory, v.Thread
	s.belongs(dir)
	check(git(dir, "branch", "--show-current") == branch(owner), "父工作树分支不符")
	st := s.desktopPreflight(owner)
	n = countWorker(owner)
	check(n >= 0, "执行会话压缩次数未知")
	if n >= 2 {
		s.rotate(t, owner, n, rev)
		return
	}
	for _, item := range s.items {
		if item.str("state") != "cancel" && item.str("state") != "done" && (item.str("thread") == thread || item.str("directory") == dir || item.str("standby") != "" && s.by[item.str("reuse")].str("thread") == thread) {
			st.busy = true
		}
	}
	if s.observed != nil {
		status := observation(s.observed, owner)
		check(status != "unknown", "请核实桌面状态")
		st.busy = st.busy || status == "busy"
	}
	if st.busy {
		t.put("route", "fork")
		t.put("parent", thread)
		t.put("parent_directory", dir)
		t.put("existing_trees", s.trees())
		t.put("issued", time.Now().Unix())
		t.put("ticket", uuid.NewString())
		return
	}
	check(st.idle, "桌面状态不明，禁止投递")
	for _, item := range s.items {
		if item.str("state") == "done" && item.str("thread") == thread && item.str("directory") == dir && branch(item) == branch(owner) {
			owner = item
		}
	}
	check(owner.str("state") == "done" && (rev == "" || base == tip(owner)), "续派基线不匹配")
	lock := s.lock("", false)
	defer lock.Close()
	proof := s.syncProof(owner, t.list("scope"), st.turn)
	t.put("route", "reuse")
	t.put("reuse", owner.str("id"))
	t.put("branch", branch(owner))
	t.put("base", proof.str("base"))
	t.put("route_check", true)
	t.put("routed_turn", st.turn)
	s.bind(t, thread, dir, "")
	check(len(s.drift(dir, t.list("scope"))) == 0, "绑定前主目录再次变化")
	if len(proof.list("paths")) > 0 {
		checked(saveEvent(s.tx, owner))
	}
}
func (s *session) verifyStart(t event) int {
	check(len(blockers(t, s.by)) == 0, "依赖未满足")
	s.inspect(t, true)
	s.verifyRotation(t)
	if t.flag("route_check") && t["recovered_work"] == nil {
		check(len(s.drift(t.str("directory"), t.list("scope"))) == 0, "派发前主目录变化")
	}
	return guard(t)
}
func (s *session) prompt(t event) string {
	text := fmt.Sprintf("任务 %s\n目标 %s\n验收 %s\n范围 %s\n基线 %s\n在绑定工作树执行 %s claim %s。只有本单 claim 成功才准写入，失败立即停报。整合前 review，持锁 deliver。遇到 reconcile 时在绑定树核查三方合并，解决后测试、提交、重新 review 和 deliver，勿因可解冲突直接挂起，验收后 done。", t.str("id"), t.str("goal"), t.str("accept"), strings.Join(t.list("scope"), ", "), t.str("base"), s.entry(), t.str("id"))
	if noticesEnabled(s.common, s.prefix) {
		text += "\n完成通知由台账自动触发，不重复发送。仅确需用户决定或授权时给 blocked 追加 --needs-user 具体问题，勿附日志或敏感信息。"
	}
	if owners := t.list("overlap_at_plan"); len(owners) > 0 {
		text += "\n计划时范围重叠：" + strings.Join(owners, ", ") + "。交付前核对最新变更，按净增量整合。"
	}
	if rec := t.obj("recovered_work"); rec != nil {
		text += "\n接续已核实提交 " + rec.str("head") + "，先成功认领。" + rec.str("evidence")
	}
	if t["fork_failure"] != nil {
		text += "\n独立新会话，未继承历史。关联任务 " + t.str("related") + "，仅执行当前单。"
	}
	text += "\n只在当前执行会话交付，不递归派发。禁止覆盖已有改动、删除原件、发布或推送。"
	if len(t.list("scope")) > 0 {
		text += fmt.Sprintf("\n只在独立工作树分支 %s 开发并提交。回主目录 %s 核对 review，持锁 deliver 仅整合本轮增量，复测后 done。", branch(t), s.root)
	} else {
		text += "\n全程只读，禁止写项目文件或整合。"
	}
	base := filepath.Join(s.common, s.prefix+"-board")
	if regular(base+".enabled") && regular(base+".sqlite3") && string(must(os.ReadFile(base+".enabled"))) == "1" {
		var task Task
		checked(json.Unmarshal(must(json.Marshal(t)), &task))
		if summary := autoRead(s.repository, task); summary != "" {
			text += "\n" + summary
		}
	}
	for _, tip := range s.advice(t) {
		text += "\n项目规则优先。" + tip
	}
	return text
}
func (p repository) send(key string, packet event, confirm string) event {
	return p.sendBound(key, packet, confirm, "")
}
func (p repository) sendBound(key string, packet event, confirm, expected string) event {
	path := filepath.Join(p.common, p.prefix+"-dispatch.sqlite3")
	initialLedger := generation(path)
	revalidate := func() {
		check(regular(path) && generation(path) == initialLedger, "投递台账已变化")
		p.pilot()
	}
	revalidate()
	s := p.open()
	defer s.close()
	s.manager()
	t := s.by[key]
	check(t != nil && t.str("state") == "running", "非执行任务")
	s.target(t.str("thread"))
	check(expected == "" || t.str("dispatch_id") == expected, "绑定变化，禁止投递")
	if confirm == "" && s.convert(t) {
		return object("id", key, "phase", "reserved", "route", "rollover", "state", "planned")
	}
	token := t.str("dispatch_id")
	check(token != "", "缺少投递凭据")
	out := object("id", key, "delivery", t.str("delivery"))
	if confirm == "" && !slices.Contains([]string{"pending", "native"}, t.str("delivery")) {
		out.put("skipped", true)
		return out
	}
	if confirm != "" {
		check(token == confirm && t.str("native_token") == token && t.str("delivery") == "prepared" && !t.flag("confirmed") && len(t.list("native_seen")) == 0 && !t.flag("paused_receipt") && now() <= t.number("expires_at"), "预留失效或已确认，禁止重发")
	}
	// No SQLite write transaction across the desktop request.
	before := canonical([]any{s.auth, s.items})
	resume := s.pauseWriter()
	c := s.dial()
	defer c.close()
	st := inspectDesktop(c, t)
	resume()
	check(canonical([]any{must(control(s.tx)), must(latest(s.tx))}) == before, "任务或授权已变化，停止投递")
	check(st.safe && st.turn != "" && (t.str("routed_turn") == "" || st.turn == t.str("routed_turn")), "桌面状态不明或上轮变化")
	if packet != nil {
		check(observation(packet, t) == "idle", "未确认桌面空闲")
	}
	if confirm != "" {
		check(packet != nil && t.str("idle_turn") == st.turn && int(t.num("prepared_count")) == s.verifyStart(t) && now() <= t.number("expires_at"), "预留变化，禁止发送")
		t.put("confirmed", true)
		revalidate()
		s.save(t)
		return object("threadId", t.str("thread"), "expires_at", t.number("expires_at"))
	}
	initial := guard(t)
	prompt := s.prompt(t)
	n := s.verifyStart(t)
	check(initial == n, "生成提示时压缩次数变化")
	if packet != nil {
		check(observation(packet, t) == "idle", "桌面观察已过期")
	}
	t.put("prepared_count", n)
	t.put("idle_turn", st.turn)
	if !st.idle {
		check(packet != nil && observation(packet, t) == "idle", "需补查桌面")
		deadline := packet.number("observed_at") + 30
		t.put("delivery", "prepared")
		t.put("native_token", token)
		t.put("expires_at", deadline)
		revalidate()
		s.save(t)
		return object("id", key, "delivery", "prepared", "token", token, "expires_at", deadline, "request", object("tool", "send_message_to_thread", "arguments", object("threadId", t.str("thread"), "hostId", "local", "prompt", prompt)), "receipt", s.entry()+" receipt "+key+" "+token)
	}
	t.put("delivery", "sending")
	revalidate()
	s.save(t)
	// The durable reservation precedes the only external call. A lost response
	// never returns the task to pending.
	var turn string
	func() {
		defer func() { _ = recover() }()
		revalidate()
		result := c.call("turn/start", object("threadId", t.str("thread"), "clientUserMessageId", token, "input", []event{object("type", "text", "text", prompt, "text_elements", []string{})}))
		reply := result.obj("turn")
		for _, row := range []event{result, reply} {
			for _, name := range []string{"submitted", "success", "accepted", "ok"} {
				check(row[name] == nil || string(row[name]) == "true", "提交状态不明")
			}
			check(row["status"] == nil || slices.Contains([]string{"inProgress", "completed"}, row.str("status")), "投递失败")
			check(row["hostId"] == nil || row.str("hostId") == "local", "投递主机不符")
			check(row["clientUserMessageId"] == nil || row.str("clientUserMessageId") == token, "投递请求不符")
			check(row["threadId"] == nil || row.str("threadId") == t.str("thread"), "投递目标不符")
			check(row["turnId"] == nil || row.str("turnId") == reply.str("id"), "投递轮次不符")
			check(row["error"] == nil || string(row["error"]) == "null", "服务错误")
			check(row["isError"] == nil || string(row["isError"]) == "false", "服务状态不明")
		}
		if slices.Contains([]string{"inProgress", "completed"}, reply.str("status")) && turnRE.MatchString(reply.str("id")) && reply.str("id") != st.turn {
			turn = reply.str("id")
		}
	}()
	revalidate()
	post := p.open()
	defer post.close()
	current := post.by[key]
	check(current.str("dispatch_id") == token && current.str("thread") == t.str("thread") && current.str("directory") == t.str("directory") && canonical(post.auth) == canonical(s.auth), "投递凭据变化，禁止重发")
	if turn != "" {
		if known, err := replay(post.tx, t, turn); err != nil || known {
			turn = ""
		}
	}
	if current.str("delivery") == "claimed" {
		check(current.str("state") != "cancel" && (turn == "" || current.str("turn_id") == "" || current.str("turn_id") == turn), "回执冲突或已撤销，须核实")
		if turn != "" && current.str("turn_id") == "" {
			current.put("turn_id", turn)
			post.save(current)
		}
	} else {
		check(current.str("state") == "running" && current.str("delivery") == "sending", "结果待核，禁止重发")
		if turn == "" {
			current.put("delivery", "uncertain")
			current.put("reason", "结果未知，禁止重发")
		} else {
			current.put("delivery", "sent")
			current.put("turn_id", turn)
		}
		post.save(current)
	}
	return object("id", key, "delivery", current.str("delivery"), "turn_id", turn)
}
func autoRead(p repository, task Task) (text string) {
	defer func() { _ = recover() }()
	ctx, cancel := context.WithTimeout(context.Background(), 180*time.Millisecond)
	defer cancel()
	ns, e := read(ctx, p.common, p.prefix, Request{Task: task})
	if e != nil {
		return ""
	}
	return render(ns, 560)
}
