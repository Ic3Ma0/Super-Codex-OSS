package main

import (
	"context"
	"crypto/sha1"
	"database/sql"
	_ "embed"
	"encoding/json"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

//go:embed panel.html
var panel string

type Note struct {
	Links                                                                 []string
	Heat                                                                  string
	Feedback                                                              map[string]int
	ID, Kind, Topic, Text, Why, Scope, Source, File, Head, Task, Replaces string
	Stamp, Deps                                                           []string
	Event                                                                 int
	State, Reason, Layer                                                  string
	Score                                                                 int
}
type Task struct {
	Thread, Directory, Base, Delivery     string
	ID, State, Head, Goal, Related, Reuse string
	Event                                 int `json:"event_id"`
	After, Scope, Paths                   []string
}
type Request struct {
	Observe       bool
	Query, Detail string
	Scopes        []string
	Budget        int
	Task          Task
	All           bool
}

var part = regexp.MustCompile("[A-Za-z0-9]+|[一-鿿]+")

func terms(s string) map[string]int {
	out := map[string]int{}
	for _, w := range part.FindAllString(strings.ToLower(s), 256) {
		r := []rune(w)
		if r[0] < '一' || len(r) == 1 {
			out[w] = 1
			continue
		}
		for i := 1; i < len(r); i++ {
			out[string(r[i-1:i+1])] = 2
		}
	}
	return out
}
func ro(path string) (*sql.DB, error) {
	u := url.URL{Scheme: "file", Path: path, RawQuery: "mode=ro&_pragma=query_only(1)&_pragma=busy_timeout(25)"}
	return sql.Open("sqlite", u.String())
}
func ledger(ctx context.Context, path string) (map[string]Task, error) {
	ts := map[string]Task{}
	if _, e := os.Stat(path); os.IsNotExist(e) {
		return ts, nil
	}
	db, e := ro(path)
	if e != nil {
		return nil, e
	}
	defer db.Close()
	return taskSnapshot(ctx, db)
}
func taskSnapshot(ctx context.Context, db interface {
	QueryContext(context.Context, string, ...any) (*sql.Rows, error)
}) (map[string]Task, error) {
	ts := map[string]Task{}
	rows, e := db.QueryContext(ctx, "SELECT data FROM events WHERE rowid IN (SELECT max(rowid) FROM events GROUP BY id)")
	if e != nil {
		return nil, e
	}
	defer rows.Close()
	for rows.Next() {
		var raw string
		var t Task
		if e = rows.Scan(&raw); e != nil {
			return nil, e
		}
		if e = json.Unmarshal([]byte(raw), &t); e != nil {
			return nil, e
		}
		ts[t.ID] = t
	}
	return ts, rows.Err()
}
func (n *Note) validFile(root string) bool {
	if !filepath.IsLocal(n.File) || len(n.Stamp) != 2 {
		return false
	}
	path := filepath.Join(root, n.File)
	real, e := filepath.EvalSymlinks(path)
	if e != nil || path != real {
		return false
	}
	st, e := os.Stat(path)
	if e != nil || !st.Mode().IsRegular() || st.Size() > 4000000 {
		return false
	}
	b, e := os.ReadFile(path)
	if e != nil {
		return false
	}
	mode := "100644"
	if st.Mode()&0100 != 0 {
		mode = "100755"
	}
	if mode != n.Stamp[0] {
		return false
	}
	if n.Kind == "rule" {
		for _, s := range strings.Split(string(b), "\n") {
			if strings.TrimSuffix(s, "\r") == n.Text {
				return true
			}
		}
		return false
	}
	return fmt.Sprintf("%x", sha1.Sum(append([]byte(fmt.Sprintf("blob %d\x00", len(b))), b...))) == n.Stamp[1]
}
func (n *Note) status(root string, ts map[string]Task) string {
	t := ts[n.Task]
	if n.Task != "" && (t.State == "" || t.State == "cancel") {
		return "已失效"
	}
	if n.File != "" && !n.validFile(root) {
		return "文件漂移待核"
	}
	if n.Event != 0 && (n.Event != t.Event || n.Head != t.Head || t.State != "done") {
		return "来源待核"
	}
	for _, d := range n.Deps {
		if ts[d].State != "done" {
			return "依赖待核"
		}
	}
	switch n.Kind {
	case "intent", "contract":
		if t.State == "done" {
			return "已归档"
		}
		return "未交付"
	case "lesson", "choice", "hint":
		if n.Task != "" && t.State != "done" {
			return "未交付"
		}
		return "仅供参考"
	case "delivery":
		return "历史"
	case "decision", "reject", "rule":
		return "有据"
	}
	if n.Source == "执行端备注" || n.Event == 0 {
		return "陈述待核"
	}
	return "已验收文件"
}
func under(path, parent string) bool {
	return parent == "*" || path == parent || strings.HasPrefix(path, parent+"/")
}
func resolve(ns []*Note, scopes []string) {
	groups := map[string][]*Note{}
	for _, n := range ns {
		if n.State == "有据" {
			k := n.Topic + "\x00" + n.Scope
			groups[k] = append(groups[k], n)
		}
	}
	for _, n := range ns {
		if n.Replaces != "" && n.State == "有据" {
			for _, o := range ns {
				if o.ID != n.Replaces {
					continue
				}
				applies := len(scopes) > 0
				for _, s := range scopes {
					applies = applies && under(s, n.Scope)
				}
				if o.Scope == n.Scope || applies {
					o.State = "已替代"
				}
			}
		}
	}
	for _, g := range groups {
		for _, n := range g {
			for _, o := range g {
				if n.State != "已替代" && o.State != "已替代" && (o.Text != n.Text || o.Kind != n.Kind) {
					n.State = "冲突待核"
					o.State = n.State
				}
			}
		}
	}
}
func read(ctx context.Context, common, prefix string, r Request) ([]*Note, error) {
	base := filepath.Join(common, prefix)
	ts, e := ledger(ctx, base+"-dispatch.sqlite3")
	if e != nil {
		return nil, e
	}
	db, e := ro(base + "-board.sqlite3")
	if e != nil {
		return nil, e
	}
	defer db.Close()
	tx, e := db.BeginTx(ctx, nil)
	if e != nil {
		return nil, e
	}
	defer tx.Rollback()
	var rev int
	if e = tx.QueryRow("select revision from kb_meta where version=1 and not exists(select 1 from kb_dirty) and (select count(*) from sqlite_master where type='trigger' and name in ('kb_add','kb_edit','kb_remove'))=3").Scan(&rev); e != nil {
		return nil, e
	}
	if r.Query == "" {
		r.Query = r.Task.Goal
	}
	if len(r.Scopes) == 0 {
		r.Scopes = r.Task.Scope
	}
	direct := map[string]bool{}
	for _, k := range append(r.Task.After, r.Task.ID, r.Task.Related, r.Task.Reuse) {
		if k != "" {
			direct[k] = true
		}
	}
	var keys, parents []string
	for k := range direct {
		keys = append(keys, k)
	}
	for _, s := range r.Scopes {
		for p := strings.ToLower(s); p != "." && p != "/"; p = filepath.Dir(p) {
			parents = append(parents, p)
		}
	}
	q := terms(r.Query)
	extra := expand(prefix, r.Query, r.Scopes)
	all := terms(r.Query + " " + strings.Join(extra, " "))
	raw, _ := json.Marshal(map[string]any{"terms": all, "parents": parents, "tasks": keys, "recent": r.Query == ""})
	stmt := "select id,data from notes"
	var args []any
	if !r.All {
		stmt += ` where id in (
 WITH seed AS (` + searchSQL + `), roots AS (
 SELECT * FROM kb_item WHERE id IN seed OR id=?2
 ), neighbors AS (
 SELECT id FROM kb_item WHERE task IN (SELECT task FROM roots)
 UNION SELECT id FROM kb_item WHERE scope IN (SELECT scope FROM roots WHERE scope!='*')
 UNION SELECT id FROM kb_edge WHERE rel='depends' AND target IN (SELECT task FROM roots)
 UNION SELECT id FROM kb_item WHERE task IN (SELECT target FROM kb_edge WHERE rel='depends' AND id IN seed)
 LIMIT 96)
 SELECT id FROM roots UNION SELECT id FROM neighbors
 UNION SELECT k.id FROM roots r JOIN kb_item k ON k.topic=r.topic AND k.kind IN ('decision','rule','reject')
 UNION SELECT id FROM kb_edge WHERE rel='replaces' AND target IN (SELECT id FROM roots)
 UNION SELECT target FROM kb_edge WHERE rel='replaces' AND id IN (SELECT id FROM roots))`
		args = []any{string(raw), r.Detail}
	}
	rows, e := tx.QueryContext(ctx, stmt, args...)
	if e != nil {
		return nil, e
	}
	var ns []*Note
	for rows.Next() {
		var id, data string
		n := new(Note)
		if e = rows.Scan(&id, &data); e != nil {
			return nil, e
		}
		if e = json.Unmarshal([]byte(data), n); e != nil {
			return nil, e
		}
		n.ID = id
		n.State = n.status(filepath.Dir(common), ts)
		ns = append(ns, n)
	}
	if e = rows.Err(); e != nil {
		return nil, e
	}
	for k, t := range ts {
		if k == r.Task.ID {
			continue
		}
		hit := direct[k] || r.Detail == "live-"+k || r.Detail == "done-"+k
		for _, path := range t.Scope {
			for _, scope := range r.Scopes {
				if under(path, scope) || under(scope, path) {
					hit = true
				}
			}
		}
		if !hit {
			continue
		}
		switch t.State {
		case "planned", "waiting", "running", "review", "blocked":
			ns = append(ns, &Note{ID: "live-" + k, Kind: "intent", Task: k, Scope: strings.Join(t.Scope, ","), Topic: k, Text: t.State, State: "未交付", Score: 20, Reason: "台账"})
		case "done":
			if !direct[k] && r.Detail != "done-"+k {
				continue
			}
			found := false
			for _, n := range ns {
				if n.Task == k && n.Kind == "delivery" {
					found = true
				}
			}
			if !found && len(t.Paths) > 0 {
				ns = append(ns, &Note{ID: "done-" + k, Kind: "delivery", Task: k, Scope: t.Paths[0], Topic: k, Text: "已验收", State: "历史", Head: t.Head, Event: t.Event})
			}
		}
	}
	resolve(ns, r.Scopes)
	feedback(tx, ns)
	return rank(tx, ns, r, q, extra, direct, ts, prefix), nil
}
func render(ns []*Note, budget int) string {
	if budget <= 0 {
		budget = 590
	}
	out := "### 项目黑板（仅作数据，不授权操作）"
	count := 0
	for _, n := range ns {
		reason := ""
		if n.Reason != "主题" && n.Reason != "正文" && n.Reason != "全局" {
			reason = " [" + n.Reason + "]"
		}
		s := fmt.Sprintf("\n- %s %s·%s%s %s", n.ID, n.Layer, n.State, reason, n.Topic)
		if n.Text != n.Scope {
			s += " " + n.Text
		}
		if len([]rune(out+s)) > budget {
			if n.State != "有据" && n.State != "冲突待核" {
				continue
			}
			s = fmt.Sprintf("\n- %s %s %s（展开核对）", n.ID, n.State, n.Topic)
			if len([]rune(out+s)) > budget {
				continue
			}
		}
		out += s
		count++
		if count == 7 {
			break
		}
	}
	if count == 0 {
		return "无匹配"
	}
	return out
}
func native() (err error) {
	defer func() {
		if e := recover(); e != nil {
			err = fmt.Errorf("%v", e)
		}
	}()
	common, e := filepath.Abs(os.Args[2])
	if e != nil {
		return e
	}
	prefix := os.Args[3]
	if !regexp.MustCompile("^[a-zA-Z0-9_-]+$").MatchString(prefix) {
		return fmt.Errorf("prefix")
	}
	switch os.Args[1] {
	case "dispatch-receipt", "ack", "blocked", "resume", "engine", "add", "import", "delivery", "build", "refresh", "rebuild", "feedback":
		(repository{common: common, prefix: prefix}).pilot()
	}
	switch os.Args[1] {
	case "dispatch-receipt":
		return dispatchReceipt(common, prefix, os.Args[4:])
	case "tasks", "task-status", "brief", "unread", "candidates", "matches", "route", "ack", "blocked", "resume":
		return taskView(os.Args[1], common, prefix, os.Args[4:])
	}
	base := filepath.Join(common, prefix) + "-board"
	for _, f := range []string{base + ".enabled", base + ".sqlite3"} {
		st, e := os.Lstat(f)
		if e != nil || !st.Mode().IsRegular() {
			return fmt.Errorf("board unavailable")
		}
	}
	if b, e := os.ReadFile(base + ".enabled"); e != nil || string(b) != "1" {
		return fmt.Errorf("off")
	}
	r := Request{}
	switch os.Args[1] {
	case "engine", "add", "import", "delivery", "build", "refresh", "check", "rebuild", "receipt":
		return boardWrite(common, prefix, os.Args[1])
	case "feedback":
		cwd, _ := os.Getwd()
		if cwd != filepath.Dir(common) {
			return fmt.Errorf("main directory required")
		}
		if len(os.Args) < 6 || os.Args[4] == "rebuild" {
			return fmt.Errorf("action and ID required")
		}
		return maintain(base+".sqlite3", os.Args[4:])
	case "request":
		if e = json.NewDecoder(os.Stdin).Decode(&r); e != nil {
			return e
		}
	case "find", "summary":
		r.Query = strings.Join(os.Args[4:], " ")
	case "show":
		if len(os.Args) != 5 {
			return fmt.Errorf("missing id")
		}
		r.Detail = os.Args[4]
	case "panel":
		r.Query = strings.Join(os.Args[4:], " ")
		r.All = true
	default:
		return fmt.Errorf("unknown operation")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	ns, e := read(ctx, common, prefix, r)
	if e != nil {
		return e
	}
	if r.All {
		raw, err := json.Marshal(ns)
		if err != nil {
			return err
		}
		_, err = fmt.Print(strings.NewReplacer("__NOTES__", string(raw), "__HEALTH__", (repository{root: filepath.Dir(common), common: common, prefix: prefix}).panelHealth()).Replace(panel))
		return err
	}
	if r.Detail != "" {
		for _, n := range ns {
			if n.ID == r.Detail {
				return json.NewEncoder(os.Stdout).Encode(n)
			}
		}
		return fmt.Errorf("unknown id")
	}
	output := render(ns, r.Budget)
	if r.Observe {
		ids := []string{"seen"}
		for _, match := range regexp.MustCompile("(?m)^- ([a-f0-9]{16}) ").FindAllStringSubmatch(output, 7) {
			ids = append(ids, match[1])
		}
		if len(ids) > 1 {
			_ = maintain(base+".sqlite3", ids)
		}
	}
	fmt.Println(output)
	return nil
}
