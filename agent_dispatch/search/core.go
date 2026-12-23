package main

import (
	"encoding/json"
	"fmt"
	"github.com/google/uuid"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"syscall"
)

func cli(args []string) (code int) {
	defer func() {
		if e := recover(); e != nil {
			fmt.Fprintln(os.Stderr, e)
			code = 1
		}
	}()
	check(len(args) > 0, "super-codex [--prefix agent|mobile] <command>")
	if args[0] == "--help" {
		fmt.Println("super-codex [--prefix agent|mobile] init health resource-preview resource-shadow compare lessons assurance brief list tasks task-status inspection dependency-graph integration-plan drift-diagnosis replan integration-queue integration-prepare integration-apply integration-confirm audit unread ack candidates board handoff plan desktop wait-ready activate bind rollover arrive sync send confirm-native receipt claim supplement watch recover probe prompt resolve-fork retry-fork review checkpoint recover-binding reconcile deliver done withdraw cancel blocked resume")
		return 0
	}
	if slices.Equal(args, []string{"compare"}) {
		output(compare(packet()))
		return 0
	}
	cwd := must(os.Getwd())
	common := resolved(git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir"))
	p := repository{filepath.Dir(common), common, "agent", connectDesktop}
	if !available(filepath.Join(common, "mobile-dispatch.sqlite3")) || !available(filepath.Join(common, "mobile-pilot.json")) || !available(filepath.Join(common, "mobile-ledger.bound")) {
		p.prefix = "mobile"
	}
	if args[0] == "--prefix" {
		check(len(args) >= 3 && slices.Contains([]string{"agent", "mobile"}, args[1]), "未知适配")
		check(p.prefix != "mobile" || args[1] == "mobile", "项目适配不可绕过")
		p.prefix = args[1]
		args = args[2:]
	}
	op := args[0]
	args = args[1:]
	if slices.Contains([]string{"blocked", "resume", "ack"}, op) {
		for i := 1; i < len(args); i++ {
			if args[i] == "--request-id" {
				check(i+1 < len(args) && args[i+1] != "" && (os.Getenv("CODEX_REQUEST_ID") == "" || os.Getenv("CODEX_REQUEST_ID") == args[i+1]), "请求号冲突")
				old, existed := os.LookupEnv("CODEX_REQUEST_ID")
				defer func() {
					if existed {
						os.Setenv("CODEX_REQUEST_ID", old)
					} else {
						os.Unsetenv("CODEX_REQUEST_ID")
					}
				}()
				checked(os.Setenv("CODEX_REQUEST_ID", args[i+1]))
				args = append(args[:i], args[i+2:]...)
				break
			}
		}
	}
	if !slices.Contains(strings.Fields("health inspection tasks task-status list brief watch unread dependency-graph integration-plan integration-queue drift-diagnosis replan audit delta"), op) {
		p.pilot()
	}
	switch op {
	case "lessons":
		check(len(args) == 1, "lessons ACTION")
		in := packet()
		if args[0] == "current" {
			output(object("advice", p.advice(in)))
		} else {
			output(p.lessons(args[0], in))
		}
	case "assurance":
		check(len(args) == 2, "assurance STEP TASK")
		if args[0] == "session" {
			p.reviewChannel(args[1], os.Stdin, os.Stdout)
			return 0
		}
		in := event{}
		if slices.Contains([]string{"assess", "grant", "lock", "verdict", "diagnose"}, args[0]) {
			in = packet()
		}
		output(p.assurance(args[0], args[1], in))
	case "health":
		if slices.Equal(args, []string{"--help"}) {
			fmt.Println("health 只读核对台账、依赖与未确认动作")
			return 0
		}
		check(len(args) == 0, "health 不接受参数")
		output(p.health())
	case "init":
		check(len(args) == 0, "初始化参数无效")
		p.initialize()
	case "brief", "tasks", "task-status", "inspection", "dependency-graph", "integration-plan", "drift-diagnosis", "replan", "integration-queue", "unread", "ack", "blocked", "resume", "candidates":
		if len(args) == 1 && args[0] == "--help" {
			usage := map[string]string{"inspection": "[--all] [--since ROWID] [--marker HASH]", "blocked": "ID EVIDENCE [--kind KIND] [--needs-user QUESTION]", "resume": "ID EVIDENCE", "task-status": "ID", "integration-plan": "ID", "drift-diagnosis": "ID", "replan": "ID", "ack": "EVENT"}
			fmt.Println(op, usage[op])
			return 0
		}
		if op == "candidates" {
			check(cwd == p.root, "请在主目录执行")
			o := parse(args, "goal scope desktop")
			check(o.has("goal") && o.has("scope"), "缺少目标或路径")
			args = append([]string{o.get("goal")}, o.flags["scope"]...)
		}
		if op == "blocked" || op == "resume" {
			check(len(args) == 2 || op == "blocked" && len(args) >= 4 && len(args) <= 6 && len(args)%2 == 0, "缺少证据")
			checked(changeState(common, p.prefix, filepath.Join(common, p.prefix+"-dispatch.sqlite3"), op, append([]string{args[0]}, args[2:]...), strings.NewReader(args[1])))
		} else if slices.Contains([]string{"inspection", "dependency-graph", "integration-plan", "drift-diagnosis", "replan", "integration-queue"}, op) {
			checked(controlView(op, common, p.prefix, args))
		} else {
			checked(taskView(op, common, p.prefix, args))
		}
	case "list":
		items := must(readonlyTasks(filepath.Join(common, p.prefix+"-dispatch.sqlite3")))
		fmt.Println(git(p.root, "-c", "core.quotePath=false", "worktree", "list"))
		for _, t := range items {
			output(t)
		}
	case "integration-prepare":
		if len(args) == 1 && args[0] == "--help" {
			fmt.Println("integration-prepare <任务>")
			return 0
		}
		check(len(args) == 1, "缺少任务 ID")
		output(p.integrationPrepare(args[0]))
	case "integration-confirm":
		check(len(args) == 2, "需要任务与原整合令牌")
		output(p.integration(args[0], args[1], true))
	case "integration-apply":
		if len(args) == 1 && args[0] == "--help" {
			fmt.Println("integration-apply <任务> <令牌>")
			return 0
		}
		check(len(args) == 2, "需要任务 ID 和整合令牌")
		output(p.integrationApply(args[0], args[1]))
	case "receipt":
		checked(dispatchReceipt(common, p.prefix, args))
	case "audit", "delta":
		check(len(args) == 1 && cwd == p.root, "主目录任务 ID")
		for _, t := range must(readonlyTasks(filepath.Join(common, p.prefix+"-dispatch.sqlite3"))) {
			if t.str("id") == args[0] {
				d, patch := p.delta(t)
				if op == "audit" {
					output(d)
				} else {
					output(object("proof", d, "patch", patch))
				}
				return 0
			}
		}
		panic("未知任务")
	case "recover-binding":
		check(len(args) > 0 && p.prefix == "agent", "请用项目入口恢复绑定")
		lock := p.lock(args[0], false)
		defer lock.Close()
		s := p.open()
		defer s.close()
		output(s.recoverBinding(s.by[args[0]], args[1:]))
	case "reconcile":
		check(len(args) == 1, "需要任务 ID")
		output(p.reconcile(args[0]))
	case "resource-shadow":
		check(len(args) == 1, "resource-shadow TASK")
		output(p.shadowAdmission(args[0]))
	case "resource-preview":
		check(len(args) == 0, "resource-preview")
		output(p.preview())
	case "resource-hold":
		check(len(args) == 1, "resource-hold TASK")
		p.hold(args[0])
	case "deliver":
		if len(args) > 0 {
			key := args[0]
			if key == "--resume" && len(args) > 1 {
				key = args[1]
			}
			defer p.admit(key)()
		}
		if len(args) == 1 && p.prefix == "agent" {
			output(p.heal(args[0]))
			return 0
		}
		check(p.prefix == "agent", "请使用项目验收入口")
		return p.deliver(args)
	case "board":
		p.board(args)
	default:
		check(p.prefix == "agent" || slices.Contains([]string{"desktop-target", "supplement", "watch", "recover", "probe"}, op), "项目派发与验收须沿用适配入口")
		output(p.action(op, args))
	}
	return 0
}
func output(x any) {
	if s, ok := x.(string); ok {
		fmt.Println(s)
	} else {
		checked(json.NewEncoder(os.Stdout).Encode(x))
	}
}
func (p repository) board(args []string) {
	base := filepath.Join(p.common, p.prefix+"-board")
	if len(args) == 0 {
		for _, t := range must(readonlyTasks(filepath.Join(p.common, p.prefix+"-dispatch.sqlite3"))) {
			if !slices.Contains([]string{"done", "cancel"}, t.str("state")) {
				fmt.Println(t.str("id"), "|", t.str("state"), "|", t.str("goal"))
			}
		}
		return
	}
	op := args[0]
	args = args[1:]
	switch op {
	case "on", "off":
		lock := p.switchLock()
		defer lock.Close()
		check(must(os.Getwd()) == p.root, "仅限主目录")
		for _, path := range []string{base + ".enabled", base + ".sqlite3"} {
			_, e := os.Lstat(path)
			check(os.IsNotExist(e) || regular(path), "黑板路径异常")
		}
		if op == "off" {
			checked(os.WriteFile(base+".enabled", nil, 0600))
			fmt.Println("off")
			return
		}
		prepareBoard(base+".sqlite3", base+".enabled")
		p.board([]string{"status"})
		return
	case "engine", "status", "history":
		if op == "engine" && len(args) > 0 {
			break
		}
		if !regular(base+".enabled") || string(must(os.ReadFile(base+".enabled"))) != "1" {
			fmt.Println("off")
			return
		}
		check(regular(base+".sqlite3"), "黑板路径异常")
		db := must(ro(base + ".sqlite3"))
		defer db.Close()
		if op == "engine" {
			var name string
			checked(db.QueryRow("select engine from kb_meta where version=1").Scan(&name))
			fmt.Println(name)
		} else if op == "status" {
			var n int
			checked(db.QueryRow("select count(*) from notes").Scan(&n))
			fmt.Println("on", n)
		} else {
			rows := must(db.Query("select id,data from notes order by rowid desc limit 10"))
			defer rows.Close()
			for rows.Next() {
				var key, raw string
				checked(rows.Scan(&key, &raw))
				var v Note
				checked(json.Unmarshal([]byte(raw), &v))
				fmt.Println(key, v.Kind, v.Scope, v.Topic)
			}
			checked(rows.Err())
		}
		return
	case "index":
		check(len(args) == 1 && slices.Contains([]string{"build", "refresh", "check"}, args[0]), "index build|refresh|check")
		op = args[0]
		args = nil
	case "add", "import", "delivery", "feedback", "show", "find", "summary", "panel", "check", "refresh", "build", "rebuild", "receipt":
	default:
		check(false, "未知黑板操作")
	}
	previous := os.Args
	defer func() { os.Args = previous }()
	os.Args = append([]string{previous[0], op, p.common, p.prefix}, args...)
	checked(native())
}
func packet() event {
	raw := must(io.ReadAll(io.LimitReader(os.Stdin, 1<<20)))
	_, ok := parseObject(raw)
	check(ok && len(raw) < 1<<20, "桌面观察无效")
	var p event
	checked(json.Unmarshal(raw, &p))
	return p
}
func (p repository) action(op string, args []string) any {
	check(len(args) > 0, "缺少任务 ID")
	key := args[0]
	rest := args[1:]
	if op == "wait-ready" {
		return p.waitReady(key, rest)
	}
	if op == "send" || op == "confirm-native" {
		var observed event
		token := ""
		if op == "confirm-native" {
			check(len(rest) == 1, "缺少凭据")
			token = rest[0]
			observed = packet()
		} else if len(rest) > 0 {
			check(slices.Equal(rest, []string{"--desktop"}), "未知投递参数")
			observed = packet()
		}
		return p.send(key, observed, token)
	}
	if slices.Contains([]string{"sync", "done", "cancel", "withdraw"}, op) {
		lock := p.lock(key, true)
		defer lock.Close()
	}
	s := p.open()
	defer s.close()
	if op == "handoff" {
		return s.handoff(args)
	}
	t := s.by[key]
	if op != "plan" {
		check(t != nil, "未知任务")
	}
	switch op {
	case "desktop-target", "supplement":
		s.manager()
		if op == "supplement" {
			check(slices.Contains([]string{"running", "blocked", "review"}, t.str("state")) && (t.str("delivery") == "" || t.str("delivery") == "claimed"), "仅可补充已认领原单")
			s.target(t.str("thread"))
			return object("id", key, "threadId", t.str("thread"), "directory", t.str("directory"))
		}
		if t.str("thread") == "" {
			t = s.by[t.str("related")]
		}
		out := object("threadId", t.str("thread"), "worker_count", nil)
		if t.str("thread") != "" {
			if n := countWorker(t); n >= 0 {
				out.put("worker_count", n)
			}
		}
		return out
	case "watch", "recover", "probe":
		check(t.str("thread") != "", "任务尚未绑定")
		check(slices.Contains([]string{"running", "blocked", "review"}, t.str("state")) && t.str("directory") != "", "仅核查已绑定在办任务")
		out := event{}
		for _, k := range strings.Fields("id state thread directory base scope goal accept blocked head rescue delivery turn reconciliation") {
			if t[k] != nil {
				out[k] = t[k]
			}
		}
		out.put("branch", branch(t))
		if t.str("state") == "review" {
			out.put("review_token", reviewToken(t))
		}
		if op != "watch" {
			check(actor() == s.auth.Current || actor() == t.str("thread"), "无权核查")
			out.put("next", "核对原线程与进程，禁止重复发送")
			if t.str("head") != "" {
				stage := s.integrated(t)
				out.put("integration", stage)
				if stage == "partial" && s.prefix == "agent" {
					out.put("next", "deliver "+key)
				}
			}
			if op == "probe" {
				status := s.desktopPreflight(t)
				out.put("idle", status.idle)
				out.put("busy", status.busy)
				out.put("last_turn", status.turn)
			}
		}
		return out
	case "desktop":
		check(slices.Equal(rest, []string{"--prepare"}), "仅支持旧队列预留")
		return s.offer(t, packet())
	case "arrive", "rollover":
		return s.rotation(t, op, rest)
	case "sync":
		s.manager()
		o := parse(rest, "desktop scope")
		check(len(o.flags["scope"]) > 0, "缺少范围")
		validScope(o.flags["scope"])
		st := s.desktopPreflight(t)
		check(st.idle, "桌面状态不明或会话占用")
		if o.has("desktop") {
			check(observation(packet(), t) == "idle", "桌面未空闲")
		}
		out := s.sync(t, o.flags["scope"], st.turn)
		checked(s.tx.Commit())
		return out
	case "claim", "review", "checkpoint", "done", "cancel", "withdraw":
		allowed := map[string]string{"checkpoint": "recoverable request-id", "done": "exempt request-id", "review": "request-id", "blocked": "request-id", "resume": "request-id", "claim": "request-id", "cancel": "request-id", "withdraw": "request-id"}[op]
		o := parse(rest, allowed)
		check(op != "claim" || len(rest) == 0 || (len(rest) == 2 && rest[0] == "--request-id"), "认领参数无效")
		return s.transition(op, t, o)
	case "prompt":
		s.manager()
		if t.str("state") == "planned" {
			check(t.str("route") == "new", "使用已预留的接续流程")
			return s.planned(t)
		}
		check(t.str("state") == "running" && t.str("delivery") == "pending", "已派发或状态不明")
		st := s.desktopPreflight(t)
		check(st.idle && (t.str("routed_turn") == "" || st.turn == t.str("routed_turn")), "桌面未确认空闲")
		s.verifyStart(t)
		prompt := s.prompt(t)
		t.put("delivery", "prepared")
		s.save(t)
		return prompt
	case "resolve-fork":
		return s.resolveFork(t, rest)
	case "retry-fork":
		s.manager()
		check(len(rest) == 2 && t.str("route") == "fork" && t.str("state") == "planned" && t.str("ticket") == rest[0] && strings.TrimSpace(rest[1]) != "", "仅可确认失败后恢复原分叉")
		n := countWorker(s.by[t.str("related")])
		check(n >= 0, "压缩次数未知")
		if n >= 2 {
			s.rotate(t, s.by[t.str("related")], n, "")
		} else {
			t.put("ticket", uuid.NewString())
			t.put("issued", int64(now()))
			t.put("existing_trees", p.trees())
			t.put("retry", rest[1])
		}
		s.save(t)
		return s.planned(t)
	case "plan", "activate", "bind":
		s.manager()
		flags := map[string]string{"plan": "risk goal accept scope readonly after dependency follow reuse reason base send desktop request-id", "activate": "base reason send desktop request-id", "bind": "ticket send desktop request-id"}[op]
		o := parse(rest, flags)
		var observed event
		if o.has("desktop") {
			observed = packet()
		}
		s.observed = observed
		if prior := s.startOperation(key, op, o); prior != nil {
			return prior
		}
		var out event
		if op == "bind" {
			check(len(o.pos) == 2, "缺少线程和工作树")
			if t.str("route") == "fork" {
				owner := s.by[t.str("related")]
				n := countWorker(owner)
				check(n >= 0 && t.str("ticket") == o.get("ticket") && t.str("state") == "planned", "分叉凭据无效或压缩未知")
				if n >= 2 {
					s.rotate(t, owner, n, "")
					s.save(t)
					return s.planned(t)
				}
			}
			s.bind(t, o.pos[0], o.pos[1], o.get("ticket"))
			s.save(t)
			out = t
		} else {
			out = s.plan(op, key, o)
		}
		if o.has("send") && out.str("state") == "running" {
			if observed != nil && op != "bind" && out.str("route") != "reuse" {
				check(false, "需重新观察目标")
			}
			result := p.sendBound(key, observed, "", out.str("dispatch_id"))
			for _, k := range []string{"route", "thread", "base"} {
				result[k] = out[k]
			}
			return result
		}
		return out
	}
	panic("未知命令 " + op)
}

// Both CLIs serialize initialization and explicit switches on the common
// directory. Publish the coordinator before the flag, with a restart record.
func (p repository) switchLock() *os.File {
	f := must(os.Open(p.common))
	checked(syscall.Flock(int(f.Fd()), syscall.LOCK_EX))
	return f
}
func available(path string) bool {
	_, err := os.Lstat(path)
	if os.IsNotExist(err) {
		return true
	}
	check(err == nil && regular(path), "初始化路径异常")
	return false
}
func prepareBoard(path, flag string) {
	if available(path) {
		checked(must(os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_RDWR, 0600)).Close())
	}
	db := must(writer(path))
	defer db.Close()
	tx := must(db.Begin())
	defer tx.Rollback()
	_, e := tx.Exec("create table if not exists notes(id text primary key,data text not null);" + schema + ";insert or ignore into kb_meta values(1,0,'go')")
	checked(e)
	checked(rebuild(tx))
	checked(tx.Commit())
	checked(os.WriteFile(flag, []byte("1"), 0600))
}
func stageLedger(path, token string) {
	checked(must(os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_RDWR, 0600)).Close())
	db := must(writer(path))
	defer db.Close()
	tx := must(db.Begin())
	defer tx.Rollback()
	_, e := tx.Exec("create table events(id text,data text,at text default current_timestamp);create index events_by_task on events(id);create index by_thread on events(json_extract(data,'$.thread'));create table coordinator(id integer primary key,data text)")
	checked(e)
	state := object("current", actor(), "retired", []string{}, "pending", nil)
	_, e = tx.Exec("insert into coordinator values(1,?)", string(must(json.Marshal(state))))
	checked(e)
	if token != "" {
		_, e = tx.Exec("create table init_pending(token text)")
		checked(e)
		_, e = tx.Exec("insert into init_pending values(?)", token)
		checked(e)
	}
	checked(tx.Commit())
}
func (p repository) initialize() {
	check(p.prefix == "agent" && strings.TrimSpace(actor()) != "" && actor() == strings.TrimSpace(actor()) && must(os.Getwd()) == p.root, "请在主目录由当前总指挥设置 CODEX_THREAD_ID")
	lock := p.switchLock()
	defer lock.Close()
	base := filepath.Join(p.common, p.prefix)
	ledger, board, flag := base+"-dispatch.sqlite3", base+"-board.sqlite3", base+"-board.enabled"
	if available(ledger) {
		check(available(base+"-ledger.bound"), "已有台账记录，须先核实恢复")
		noBoard, noFlag := available(board), available(flag)
		token := strings.ReplaceAll(uuid.NewString(), "-", "")
		dir := filepath.Join(p.common, ".init-"+token)
		checked(os.Mkdir(dir, 0700))
		if noBoard && noFlag {
			prepareBoard(filepath.Join(dir, "board"), filepath.Join(dir, "flag"))
		} else {
			token = ""
		}
		src := filepath.Join(dir, "ledger")
		stageLedger(src, token)
		checked(os.Link(src, ledger))
		if token == "" {
			checked(os.Remove(src))
			checked(os.Remove(dir))
		}
	}
	db := must(writer(ledger))
	defer db.Close()
	tx := must(db.Begin())
	defer tx.Rollback()
	state := must(control(tx))
	check(state.Current == actor() && state.Pending == nil, "已有总指挥或交接中")
	var raw string
	checked(tx.QueryRow("select data from coordinator where id=1").Scan(&raw))
	var pending int
	checked(tx.QueryRow("select count(*) from sqlite_master where type='table' and name='init_pending'").Scan(&pending))
	if pending == 1 {
		var token string
		checked(tx.QueryRow("select token from init_pending").Scan(&token))
		check(regexp.MustCompile("^[0-9a-f]{32}$").MatchString(token), "初始化记录无效")
		dir := filepath.Join(p.common, ".init-"+token)
		check(resolved(dir) == dir, "暂存路径异常")
		src := filepath.Join(dir, "ledger")
		b, f := filepath.Join(dir, "board"), filepath.Join(dir, "flag")
		check(regular(src) && regular(b) && regular(f) && os.SameFile(must(os.Stat(src)), must(os.Stat(ledger))), "初始化来源异常")
		if available(board) {
			checked(os.Link(b, board))
		} else {
			check(os.SameFile(must(os.Stat(board)), must(os.Stat(b))), "已有其他黑板")
		}
		if available(flag) {
			checked(os.Link(f, flag))
		}
		_, e := tx.Exec("drop table init_pending")
		checked(e)
		checked(tx.Commit())
		for _, path := range []string{src, b, f, dir} {
			checked(os.Remove(path))
		}
	}
	checked(must(os.OpenFile(base+"-ledger.bound", os.O_CREATE|os.O_WRONLY|syscall.O_NOFOLLOW, 0600)).Close())
	output(json.RawMessage(raw))
}
