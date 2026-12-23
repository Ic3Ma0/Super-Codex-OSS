package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"
)

// Always return original JSON. Numeric timestamps and opaque nested receipts
// must survive state changes without a float64 conversion.
type event map[string]json.RawMessage

func (e event) str(k string) string { var s string; _ = json.Unmarshal(e[k], &s); return s }
func (e event) put(k string, v any) { e[k], _ = json.Marshal(v) }
func (e event) num(k string) int64  { var n int64; _ = json.Unmarshal(e[k], &n); return n }

type queryer interface {
	Query(string, ...any) (*sql.Rows, error)
}

func latest(q queryer) ([]event, error) {
	rows, err := q.Query(`select id,data from events where rowid in
 (select max(rowid) from events group by id)
 order by coalesce(json_extract(data,'$.event_id'),rowid),rowid`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := []event{}
	for rows.Next() {
		var id, raw string
		var item event
		if err = rows.Scan(&id, &raw); err != nil {
			return nil, err
		}
		if err = json.Unmarshal([]byte(raw), &item); err != nil || item.str("id") != id {
			return nil, errors.New("台账标识不符")
		}
		result = append(result, item)
	}
	return result, rows.Err()
}
func readonlyTasks(path string) ([]event, error) {
	db, e := ro(path)
	if e != nil {
		return nil, e
	}
	defer db.Close()
	return latest(db)
}
func taskView(op, common, prefix string, args []string) error {
	path := filepath.Join(common, prefix+"-dispatch.sqlite3")
	if op == "route" {
		return decide()
	}
	if op == "ack" || op == "blocked" || op == "resume" {
		return mutate(common, prefix, path, op, args)
	}
	if op == "task-status" {
		if len(args) != 1 {
			return errors.New("需要任务 ID")
		}
		db, err := ro(path)
		if err != nil {
			return err
		}
		defer db.Close()
		var raw string
		err = db.QueryRow("select data from events where id=? order by rowid desc limit 1", args[0]).Scan(&raw)
		if err == sql.ErrNoRows {
			return errors.New("未知任务")
		}
		if err != nil {
			return err
		}
		var t event
		if json.Unmarshal([]byte(raw), &t) != nil || t.str("id") != args[0] {
			return errors.New("台账标识不符")
		}
		if w := (repository{root: filepath.Dir(common)}).unbound(t); w != nil {
			t.put("observed_work", w)
		}
		encoder := json.NewEncoder(os.Stdout)
		encoder.SetEscapeHTML(false)
		return encoder.Encode(t)
	}
	items, e := readonlyTasks(path)
	if e != nil {
		return e
	}
	out := json.NewEncoder(os.Stdout)
	out.SetEscapeHTML(false)
	switch op {
	case "tasks":
		return out.Encode(items)
	case "unread":
		for _, t := range items {
			if t.num("event_id") > 0 && string(t["acked"]) != "true" {
				v := event{}
				for _, k := range []string{"event_id", "id", "head", "done"} {
					v[k] = t[k]
				}
				if e = out.Encode(v); e != nil {
					return e
				}
			}
		}
		return nil
	case "brief":
		db, e := ro(path)
		if e != nil {
			return e
		}
		defer db.Close()
		a, e := control(db)
		if e != nil {
			return e
		}
		fmt.Println("主目录交接 .scratch/handoffs/orchestrator.md", a.Current)
		if a.Pending != nil {
			fmt.Println("交接中，暂停派单，勿重复创建")
		}
		if actor() != "" && actor() == a.Current {
			n := countWorker(object("thread", actor(), "directory", filepath.Dir(common)))
			switch {
			case n < 0:
				fmt.Println("总指挥压缩次数未知")
			case n >= 2:
				fmt.Println("总指挥压缩", n, "次，安全节点优先交接")
			default:
				fmt.Println("总指挥压缩", n, "次")
			}
		}
		fmt.Println("只读快照，未核实桌面或工作树，禁止据此派发")
		for _, t := range items {
			if t.num("event_id") > 0 && string(t["acked"]) != "true" {
				fmt.Println("未读完成", t.num("event_id"), t.str("id"))
			}
			if t.str("state") == "done" || t.str("state") == "cancel" {
				continue
			}
			if w := (repository{root: filepath.Dir(common)}).unbound(t); w != nil {
				fmt.Println(t.str("id"), w.str("head"), w.str("next"))
			}
			goal := []rune(strings.Join(strings.Fields(t.str("goal")), " "))
			if len(goal) > 96 {
				goal = append(goal[:95], '…')
			}
			fmt.Println(strings.Join([]string{t.str("id"), t.str("state"), string(goal), t.str("thread"), t.str("delivery"), t.str("blocked"), t.str("hold")}, " | "))
		}
		seen := map[string]bool{}
		for i := len(items) - 1; i >= 0 && len(seen) < 3; i-- {
			t := items[i]
			if k := t.str("thread"); k != "" && t.str("state") == "done" && !seen[k] && len(t["scope"]) > 2 {
				seen[k] = true
				fmt.Println("近期验收", t.str("id"), t.str("head"))
			}
		}
		base := filepath.Join(common, prefix+"-board")
		if flag, _ := os.ReadFile(base + ".enabled"); string(flag) == "1" && regular(base+".enabled") && regular(base+".sqlite3") {
			ctx, cancel := context.WithTimeout(context.Background(), 180*time.Millisecond)
			defer cancel()
			if ns, err := read(ctx, common, prefix, Request{}); err == nil {
				fmt.Println(render(ns, 560))
			}
		}
		return nil
	case "matches":
		var r struct {
			Goal  string
			Scope []string
		}
		if err := json.NewDecoder(os.Stdin).Decode(&r); err != nil {
			return err
		}
		return candidates(items, r.Goal, r.Scope, prefix, true)
	case "candidates":
		if len(args) < 2 {
			return errors.New("goal scope...")
		}
		return candidates(items, args[0], args[1:], prefix, op == "matches")
	}
	return errors.New("未知操作")
}

// controlView is the Go read-only migration surface. It intentionally emits
// the same compact evidence shape while Python remains the compatibility
// implementation for writes and project-specific acceptance.
func controlView(op, common, prefix string, args []string) error {
	path := filepath.Join(common, prefix+"-dispatch.sqlite3")
	if op == "inspection" {
		return inspection(path, args)
	}
	items, err := readonlyTasks(path)
	if err != nil {
		return err
	}
	if op == "dependency-graph" || op == "integration-queue" {
		if len(args) != 0 {
			return errors.New("参数无效")
		}
		g := graph(items)
		if op == "dependency-graph" {
			return json.NewEncoder(os.Stdout).Encode(g)
		}
		queue := []event{}
		for _, t := range items {
			if t.str("state") != "review" {
				continue
			}
			d := (repository{root: filepath.Dir(common)}).planVersions(t)
			d["blocked_by"] = t["blocked_by"]
			if len(t.list("blocked_by")) > 0 {
				d.put("decision", "hold")
			}
			queue = append(queue, d)
		}
		slices.SortStableFunc(queue, func(a, b event) int { return len(a.list("blocked_by")) - len(b.list("blocked_by")) })
		return json.NewEncoder(os.Stdout).Encode(object("tasks", queue))
	}
	if len(args) != 1 {
		return errors.New("需要任务 ID")
	}
	by := map[string]event{}
	for _, t := range items {
		by[t.str("id")] = t
	}
	for _, t := range items {
		if t.str("id") == args[0] {
			plan := (repository{root: filepath.Dir(common)}).planVersions(t)
			missing := blockers(t, by)
			plan.put("blocked_by", missing)
			if len(missing) > 0 {
				plan.put("decision", "hold")
			}
			return json.NewEncoder(os.Stdout).Encode(plan)
		}
	}
	return errors.New("未知任务")
}
func regular(path string) bool { st, e := os.Lstat(path); return e == nil && st.Mode().IsRegular() }
func mutate(common, prefix, path, op string, args []string) error {
	return changeState(common, prefix, path, op, args, os.Stdin)
}
func stateLock(p repository, key string) (lock *os.File, err error) {
	defer func() {
		if e := recover(); e != nil {
			err = fmt.Errorf("交付锁不可用 %v", e)
		}
	}()
	return p.lock(key, true), nil
}
func changeState(common, prefix, path, op string, args []string, input io.Reader) error {
	kind, question := "", ""
	if op == "blocked" {
		for i := 1; i+1 < len(args); i += 2 {
			if args[i] == "--needs-user" {
				question = strings.TrimSpace(args[i+1])
				if question == "" || len([]rune(question)) > 100 {
					return errors.New("需要用户决定的具体问题须为 1–100 字")
				}
				args = append(args[:i], args[i+2:]...)
				break
			}
		}
	}
	if op == "blocked" && len(args) == 3 && args[1] == "--kind" {
		kind = args[2]
		if !slices.Contains(issueKinds, kind) || (question != "" && kind == "acceptance_deferred") {
			return errors.New("无效阻塞类型")
		}
		args = args[:1]
	}
	cwd, _ := os.Getwd()
	who := os.Getenv("CODEX_THREAD_ID")
	if who == "" || cwd != filepath.Dir(common) || !regular(path) || len(args) != 1 {
		return errors.New("仅限主目录绑定会话")
	}
	if op != "ack" {
		lock, err := stateLock(repository{common: common, prefix: prefix}, args[0])
		if err != nil {
			return err
		}
		defer lock.Close()
	}
	db, err := writer(path)
	if err != nil {
		return err
	}
	defer db.Close()
	tx, err := db.Begin()
	if err != nil && strings.Contains(err.Error(), "SQLITE_BUSY") {
		return errors.New("资源等待，台账写锁忙，未执行")
	}
	if err != nil {
		return err
	}
	defer tx.Rollback()
	auth, err := control(tx)
	if err != nil || auth.Current == "" {
		return errors.New("无法核实总指挥")
	}
	items, err := latest(tx)
	if err != nil {
		return err
	}
	var t event
	var req operation
	var prior event
	repo := repository{common: common, prefix: prefix}
	if op == "ack" {
		if who != auth.Current || auth.Pending != nil {
			return errors.New("当前会话不是主目录总指挥或交接中")
		}
		id, err := strconv.ParseInt(args[0], 10, 64)
		if err != nil || id <= 0 {
			return errors.New("未知完成事件")
		}
		for _, v := range items {
			if v.num("event_id") == id {
				if t != nil {
					return errors.New("完成事件归属不唯一")
				}
				t = v
			}
		}
		if t.str("state") != "done" {
			return errors.New("未知完成事件")
		}
		req, prior, err = beginOperation(tx, repo, t.str("id"), op, "", id)
		if err != nil {
			return err
		}
		if prior != nil {
			return json.NewEncoder(os.Stdout).Encode(prior)
		}
		if string(t["acked"]) == "true" {
			if err = req.record(tx, t); err != nil {
				return err
			}
			if err = tx.Commit(); err != nil {
				return err
			}
			return json.NewEncoder(os.Stdout).Encode(t)
		}
		t.put("acked", true)
	} else {
		for _, v := range items {
			if v.str("id") == args[0] {
				t = v
				break
			}
		}
		if t == nil {
			return errors.New("未知任务")
		}
		if who != t.str("thread") || strings.EqualFold(auth.Current, who) || slices.Contains(auth.Retired, strings.ToLower(who)) {
			return errors.New("仅限绑定的执行会话")
		}
		raw, e := io.ReadAll(io.LimitReader(input, 1<<20))
		if e != nil || len(raw) >= 1<<20 || strings.TrimSpace(string(raw)) == "" {
			return errors.New("状态不符或缺少证据")
		}
		req, prior, err = beginOperation(tx, repo, t.str("id"), op, "", []string{kind, question, string(raw)})
		if err != nil {
			return err
		}
		if prior != nil {
			return json.NewEncoder(os.Stdout).Encode(prior)
		}
		// A bound recipient can pause before claim. A pause never grants claim.
		if stage := t.str("delivery"); stage != "" && stage != "claimed" {
			token := t.str("native_token")
			if t.str("directory") == "" || t.str("dispatch_id") == "" || token != "" && token != t.str("dispatch_id") {
				return errors.New("投递绑定不完整")
			}
		}
		if op == "resume" {
			by := map[string]event{}
			for _, v := range items {
				by[v.str("id")] = v
			}
			if len(blockers(t, by)) > 0 {
				return errors.New("依赖未满足")
			}
		}
		state := t.str("state")
		if state != "review" && !(op == "blocked" && state == "running") && !(op == "resume" && state == "blocked") {
			return errors.New("状态不符或缺少证据")
		}
		delete(t, "issue_class")
		delete(t, "deferred_kind")
		delete(t, "failure_record")
		delete(t, "needs_user")
		delete(t, "decision_id")
		if question != "" {
			t.put("needs_user", question)
			t.put("decision_id", fingerprint(req.id))
		}
		t.put(op, string(raw))
		if op == "blocked" {
			if kind != "" {
				t.put("issue_class", kind)
			}
			t.put("state", "blocked")
			if kind == "test_blocked" {
				t.put("failed_rounds", t.num("failed_rounds")+1)
			}
		} else {
			t.put("state", "running")
			for _, k := range strings.Fields("blocked rescue checkpoint review_id review_revision review local_review head paths") {
				delete(t, k)
			}
			if prefix == "mobile" {
				delete(t, "simulators")
			}
		}
	}
	repo.assess(t)
	data, err := json.Marshal(t)
	if err != nil {
		return err
	}
	if _, err = tx.Exec("insert into events(id,data) values(?,?)", t.str("id"), string(data)); err != nil {
		return err
	}
	n := version(tx, t.str("id"))
	if question != "" {
		if err = queueEffect(tx, t.str("id"), n, "notice"); err != nil {
			return err
		}
	}
	if err = req.record(tx, t); err != nil {
		return err
	}
	if err = tx.Commit(); err != nil {
		return fmt.Errorf("提交结果待核，先查 task-status: %w", err)
	}
	if question != "" {
		consumeEffect(db, t.str("id"), n, "notice", func() string { return notifyCommitted(common, prefix, t, postNotice) })
	}
	return json.NewEncoder(os.Stdout).Encode(t)
}

type routeInput struct {
	Count       *int
	Status      string
	Risk, Drift bool
}

func (r routeInput) choice() string {
	if r.Count == nil || *r.Count < 0 || r.Risk {
		return "人工核对"
	}
	if *r.Count >= 2 {
		return "换班新建"
	}
	switch r.Status {
	case "busy":
		return "分叉并行"
	case "idle":
		if r.Drift {
			return "同步后复用"
		}
		return "优先复用"
	default:
		return "人工核对"
	}
}
func decide() error {
	var r routeInput
	if e := json.NewDecoder(os.Stdin).Decode(&r); e != nil {
		return e
	}
	fmt.Println(r.choice())
	return nil
}
