package main

import (
	"bytes"
	"context"
	"crypto/sha1"
	"crypto/sha256"
	"database/sql"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"
)

//go:embed schema.sql
var schema string

type role struct {
	Current string
	Pending any
	Retired []string
}
type input struct {
	Kind, Scope, Topic, Text, Why, File, Task, Clause, Replaces string
	Dep                                                         []string
}
type record map[string]any

var secret = regexp.MustCompile(`(?i)://|/Users/|@|-----BEGIN|bearer|password|secret|api[_-]?key|token\s*[:=]|凭据|密码|密钥|[A-Za-z0-9_+/=-]{32,}`)

func safe(s string, limit int) bool {
	if strings.TrimSpace(s) == "" || !utf8.ValidString(s) || utf8.RuneCountInString(s) > limit || secret.MatchString(s) {
		return false
	}
	for _, r := range s {
		if !unicode.IsPrint(r) {
			return false
		}
	}
	return true
}
func clean(s string) string { return strings.Join(strings.Fields(s), " ") }
func pathOK(s string) bool {
	return s != "." && filepath.IsLocal(s) && filepath.Clean(s) == s && safe(strings.ReplaceAll(s, "/", " "), 160) && !slices.Contains(strings.Split(s, "/"), ".git") && !strings.HasPrefix(filepath.Base(s), ".env")
}
func stamp(root, name string) ([]string, error) {
	path := filepath.Join(root, name)
	real, e := filepath.EvalSymlinks(path)
	if !pathOK(name) || e != nil || real != path {
		return nil, errors.New("无效项目路径")
	}
	info, e := os.Stat(path)
	if e != nil || !info.Mode().IsRegular() || info.Size() > 4000000 {
		return nil, errors.New("无法核实来源文件")
	}
	data, e := os.ReadFile(path)
	if e != nil {
		return nil, e
	}
	mode := "100644"
	if info.Mode()&0100 != 0 {
		mode = "100755"
	}
	return []string{mode, fmt.Sprintf("%x", sha1.Sum(append([]byte(fmt.Sprintf("blob %d\x00", len(data))), data...)))}, nil
}
func accepted(root string, t Task, name string) ([]string, error) {
	if t.State != "done" || !slices.Contains(t.Paths, name) || !regexp.MustCompile("^[a-f0-9]{40}$").MatchString(t.Head) {
		return nil, errors.New("文件尚未验收")
	}
	st, e := stamp(root, name)
	if e != nil {
		return nil, e
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "git", "--literal-pathspecs", "ls-tree", "-z", t.Head, "--", name)
	cmd.Dir = root
	out, e := cmd.Output()
	if e != nil || string(out) != st[0]+" blob "+st[1]+"\t"+name+"\x00" {
		return nil, errors.New("验收文件已变化")
	}
	return st, nil
}

// Legacy IDs hash sorted JSON with spaces after delimiters, excluding attribution.
func canonical(v any) string {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	_ = enc.Encode(v)
	var out strings.Builder
	quoted, esc := false, false
	for _, r := range strings.TrimSuffix(buf.String(), "\n") {
		out.WriteRune(r)
		if esc {
			esc = false
			continue
		}
		if r == '\\' {
			esc = true
		} else if r == '"' {
			quoted = !quoted
		} else if !quoted && (r == ',' || r == ':') {
			out.WriteByte(' ')
		}
	}
	return out.String()
}
func storeNote(tx *sql.Tx, n record) (string, error) {
	raw := canonical(n)
	delete(n, "source")
	key := fmt.Sprintf("%x", sha256.Sum256([]byte(canonical(n))))[:16]
	_, e := tx.Exec("insert into notes(id,data) values(?,?) on conflict(id) do nothing", key, raw)
	return key, e
}
func control(q interface{ QueryRow(string, ...any) *sql.Row }) (role, error) {
	var a role
	var s string
	e := q.QueryRow("select data from coordinator where id=1").Scan(&s)
	if e != nil {
		return a, e
	}
	return a, json.Unmarshal([]byte(s), &a)
}
func directive(k string) bool { return k == "rule" || k == "decision" || k == "reject" }
func inScope(t Task, path string) bool {
	for _, s := range t.Scope {
		if under(path, s) {
			return true
		}
	}
	return false
}
func noteFor(tx *sql.Tx, root, op string, a input, ts map[string]Task, auth role) (record, error) {
	who := os.Getenv("CODEX_THREAD_ID")
	cwd, _ := os.Getwd()
	t := ts[a.Task]
	if t.After == nil {
		t.After = []string{}
	}
	if op == "delivery" {
		if t.State != "done" || t.Head == "" || len(t.Paths) == 0 || !pathOK(t.Paths[0]) || t.Event <= 0 || who == "" || who != t.Thread || cwd != root {
			return nil, errors.New("仅原执行会话可记录已交付任务")
		}
		return record{"kind": "delivery", "task": t.ID, "head": t.Head, "scope": t.Paths[0], "topic": t.ID, "text": fmt.Sprintf("验收 %d 个文件", len(t.Paths)), "why": "历史交付，使用前核对现状", "deps": t.After, "event": t.Event}, nil
	}
	if !safe(a.Topic, 40) {
		return nil, errors.New("仅限非敏感单行短摘要")
	}
	if op == "import" {
		if who != "" {
			for _, item := range ts {
				if item.Thread == who {
					return nil, errors.New("执行端不能批量导入")
				}
			}
		}
		if a.Task != "" {
			st, e := accepted(root, t, a.File)
			if e != nil {
				return nil, e
			}
			return record{"kind": "component", "source": "验收文件", "task": t.ID, "head": t.Head, "event": t.Event, "scope": a.File, "file": a.File, "stamp": st, "topic": clean(a.Topic), "text": a.File, "why": "验收提交与主目录文件一致", "deps": t.After}, nil
		}
		if a.Scope == "" {
			a.Scope = "*"
		}
		if a.File != "CLAUDE.md" && a.File != "AGENTS.md" || !safe(a.Clause, 100) || a.Scope != "*" && !pathOK(a.Scope) {
			return nil, errors.New("无效规范")
		}
		st, e := stamp(root, a.File)
		if e != nil {
			return nil, e
		}
		n := Note{Kind: "rule", File: a.File, Stamp: st, Text: clean(a.Clause)}
		if !n.validFile(root) {
			return nil, errors.New("只导入项目规范中完整的短行")
		}
		return record{"kind": "rule", "file": a.File, "stamp": st, "topic": clean(a.Topic), "scope": a.Scope, "text": n.Text, "why": "项目明文规范", "deps": []string{}}, nil
	}
	if !safe(a.Text, 100) || !safe(a.Why, 100) {
		return nil, errors.New("仅限非敏感单行短摘要")
	}
	if a.Scope != "*" && !pathOK(a.Scope) {
		return nil, errors.New("无效项目路径")
	}
	slices.Sort(a.Dep)
	deps := slices.Compact(append([]string{}, a.Dep...))
	for _, id := range deps {
		if _, ok := ts[id]; !ok {
			return nil, errors.New("未知依赖")
		}
	}
	n := record{"kind": a.Kind, "scope": a.Scope, "topic": clean(a.Topic), "text": clean(a.Text), "why": clean(a.Why), "deps": deps}
	switch a.Kind {
	case "decision", "reject", "hint":
		if who == "" || who != auth.Current || auth.Pending != nil || cwd != root || a.Task != "" {
			return nil, errors.New("仅当前总指挥维护决定")
		}
		n["source"] = "总指挥登记"
	case "contract", "intent", "fact", "component", "lesson", "choice":
		if who == "" || t.Thread != who || who == auth.Current || slices.Contains(auth.Retired, who) || !slices.Contains([]string{"running", "blocked", "review", "done"}, t.State) || t.Delivery != "" && t.Delivery != "claimed" || cwd != root && cwd != t.Directory {
			return nil, errors.New("仅已认领的原执行会话可补充本任务")
		}
		if a.Scope == "*" || !inScope(t, a.Scope) || a.File != "" && !inScope(t, a.File) {
			return nil, errors.New("超出任务范围")
		}
		if (a.Kind == "contract" || a.Kind == "intent") && t.State == "done" {
			return nil, errors.New("任务已结束")
		}
		head := t.Head
		if head == "" {
			head = t.Base
		}
		n["source"] = "执行端备注"
		n["task"] = t.ID
		n["head"] = head
		if a.Kind == "component" || a.Kind == "fact" {
			if a.File != a.Scope {
				return nil, errors.New("事实必须限定到验收文件")
			}
			st, e := accepted(root, t, a.File)
			if e != nil {
				return nil, e
			}
			n["stamp"] = st
			n["event"] = t.Event
		}
	default:
		return nil, errors.New("未知记录类别")
	}
	if a.File != "" {
		n["file"] = a.File
		if n["stamp"] == nil {
			st, e := stamp(root, a.File)
			if e != nil {
				return nil, e
			}
			n["stamp"] = st
		}
	}
	if a.Replaces != "" {
		var old Note
		var raw string
		if !directive(a.Kind) || tx.QueryRow("select data from notes where id=?", a.Replaces).Scan(&raw) != nil || json.Unmarshal([]byte(raw), &old) != nil || !directive(old.Kind) || old.Topic != n["topic"] || !under(a.Scope, old.Scope) {
			return nil, errors.New("只能局部替代同主题约定")
		}
		n["replaces"] = a.Replaces
	}
	return n, nil
}

func checkProjection(tx *sql.Tx) error {
	var dirty int
	if e := tx.QueryRow("select count(*) from kb_dirty").Scan(&dirty); e != nil || dirty != 0 {
		return errors.New("索引待刷新")
	}
	if _, e := tx.Exec("savepoint inspect_projection"); e != nil {
		return e
	}
	tables := []string{"kb_item", "kb_term", "kb_edge"}
	for _, k := range tables {
		if _, e := tx.Exec("create temp table saved_" + k + " as select * from " + k); e != nil {
			return e
		}
	}
	if e := rebuild(tx); e != nil {
		return e
	}
	for _, k := range tables {
		var diff bool
		if e := tx.QueryRow("select exists(select * from " + k + " except select * from saved_" + k + ") or exists(select * from saved_" + k + " except select * from " + k + ")").Scan(&diff); e != nil {
			return e
		}
		if diff {
			return errors.New("索引不一致")
		}
	}
	_, e := tx.Exec("rollback to inspect_projection; release inspect_projection")
	return e
}
func writer(path string) (*sql.DB, error) {
	u := url.URL{Scheme: "file", Path: path, RawQuery: "mode=rw&_pragma=busy_timeout(300)&_txlock=immediate"}
	return sql.Open("sqlite", u.String())
}
func boardWrite(common, prefix, op string) error {
	cwd, _ := os.Getwd()
	root := filepath.Dir(common)
	if cwd != root && op != "add" && op != "receipt" {
		return errors.New("请在项目主目录管理本地试点")
	}
	base := filepath.Join(common, prefix)
	db, e := writer(base + "-board.sqlite3")
	if e != nil {
		return e
	}
	defer db.Close()
	req := os.Getenv("BOARD_REQUEST_ID")
	if req != "" && !regexp.MustCompile("^[a-zA-Z0-9_-]{8,80}$").MatchString(req) {
		return errors.New("无效请求编号")
	}
	if op == "receipt" {
		var s string
		if e = db.QueryRow("select result from kb_receipt where request=?", req).Scan(&s); e != nil {
			return e
		}
		fmt.Println(s)
		return nil
	}
	var inputs []input
	if op == "add" || op == "import" || op == "delivery" {
		raw, e := io.ReadAll(io.LimitReader(os.Stdin, 16385))
		if e != nil || len(raw) > 16384 || !utf8.Valid(raw) {
			return errors.New("仅接受 16 KiB 内 UTF-8")
		}
		if op == "import" {
			e = json.Unmarshal(raw, &inputs)
		} else {
			inputs = make([]input, 1)
			e = json.Unmarshal(raw, &inputs[0])
		}
		if e != nil || len(inputs) < 1 || len(inputs) > 20 {
			return errors.New("每批限 1–20 条 JSON")
		}
	}
	tx, e := db.Begin()
	if e != nil {
		return e
	}
	defer tx.Rollback()
	if _, e = tx.Exec("create table if not exists kb_receipt(request text primary key,result text not null)"); e != nil {
		return e
	}
	if op == "build" || op == "rebuild" {
		if _, e = tx.Exec(schema + ";insert or ignore into kb_meta values(1,0,'go')"); e != nil {
			return e
		}
		if e = rebuild(tx); e != nil {
			return e
		}
	}
	var result string
	if len(inputs) > 0 {
		ledgerPath := base + "-dispatch.sqlite3"
		ts := map[string]Task{}
		var auth role
		if _, err := os.Stat(ledgerPath); op != "import" || !os.IsNotExist(err) {
			l, err := ro(ledgerPath)
			if err != nil {
				return err
			}
			defer l.Close()
			view, err := l.Begin()
			if err != nil {
				return err
			}
			defer view.Rollback()
			ts, err = taskSnapshot(context.Background(), view)
			if err != nil {
				return err
			}
			if op == "add" {
				auth, err = control(view)
				if err != nil || auth.Current == "" {
					return errors.New("无法核实总指挥，检查 coordinator")
				}
			}
		}
		keys := []string{}
		for _, a := range inputs {
			n, e := noteFor(tx, root, op, a, ts, auth)
			if e != nil {
				return e
			}
			k, e := storeNote(tx, n)
			if e != nil {
				return e
			}
			keys = append(keys, k)
		}
		result = keys[0]
		if op == "import" {
			result = canonical(keys)
		}
		if req != "" {
			if _, e = tx.Exec("create table if not exists kb_receipt(request text primary key,result text not null)"); e != nil {
				return e
			}
			if _, e = tx.Exec("insert into kb_receipt values(?,?) on conflict(request) do nothing", req, result); e != nil {
				return e
			}
			var old string
			if e = tx.QueryRow("select result from kb_receipt where request=?", req).Scan(&old); e != nil || old != result {
				return errors.New("请求编号已用，核对原回执")
			}
		}
	}
	if op == "refresh" || len(inputs) > 0 {
		if e = project(tx, false); e != nil {
			return e
		}
	}
	if op == "engine" {
		if len(os.Args) != 5 || !slices.Contains([]string{"go", "indexed", "python"}, os.Args[4]) {
			return errors.New("engine go|indexed|python")
		}
		result = os.Args[4]
		if result == "go" {
			if e = checkProjection(tx); e != nil {
				return e
			}
		}
		if _, e = tx.Exec("update kb_meta set engine=? where version=1", result); e != nil {
			return e
		}
	} else if len(inputs) == 0 {
		if e = checkProjection(tx); e != nil {
			return e
		}
		var count int
		if e = tx.QueryRow("select count(*) from notes").Scan(&count); e != nil {
			return e
		}
		result = fmt.Sprintf("verified %d", count)
	}
	if b, e := os.ReadFile(base + "-board.enabled"); e != nil || string(b) != "1" {
		return errors.New("off")
	}
	if op != "check" {
		if e = tx.Commit(); e != nil {
			return fmt.Errorf("提交结果待核 %s: %w", req, e)
		}
	}
	fmt.Println(result)
	return nil
}
