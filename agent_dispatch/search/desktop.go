package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/gorilla/websocket"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"
)

func check(ok bool, why string) {
	if !ok {
		panic(errors.New(why))
	}
}
func must[V any](v V, e error) V {
	if e != nil {
		panic(e)
	}
	return v
}
func checked(e error) {
	if e != nil {
		panic(e)
	}
}
func object(pairs ...any) event {
	t := event{}
	for i := 0; i < len(pairs); i += 2 {
		t.put(pairs[i].(string), pairs[i+1])
	}
	return t
}
func (t event) rows(k string) []event   { var a []event; checked(json.Unmarshal(t[k], &a)); return a }
func (t event) number(k string) float64 { var x float64; checked(json.Unmarshal(t[k], &x)); return x }
func resolved(path string) string {
	check(path != "", "缺少目录")
	return must(filepath.EvalSymlinks(must(filepath.Abs(path))))
}
func actor() string { return os.Getenv("CODEX_THREAD_ID") }
func now() float64  { return float64(time.Now().UnixMilli()) / 1000 }

type channel interface {
	call(string, event) event
	close()
}
type socket struct {
	ws *websocket.Conn
	n  int
}

func (s *socket) close() { s.ws.Close() }
func (s *socket) write(v event) {
	checked(s.ws.SetWriteDeadline(time.Now().Add(4 * time.Second)))
	checked(s.ws.WriteJSON(v))
}

// Decoding straight to a map silently picks the last occurrence of a key.
func desktopObject(data []byte) event {
	_, ok := parseObject(data)
	check(ok, "桌面响应缺失或重复字段")
	var reply event
	checked(json.Unmarshal(data, &reply))
	return reply
}
func (s *socket) call(method string, params event) event {
	s.n++
	s.write(object("id", s.n, "method", method, "params", params))
	checked(s.ws.SetReadDeadline(time.Now().Add(4 * time.Second)))
	for {
		_, raw, e := s.ws.ReadMessage()
		checked(e)
		reply := desktopObject(raw)
		if reply.num("id") != int64(s.n) {
			continue
		}
		check(reply["error"] == nil && reply.obj("result") != nil, "桌面调用失败 "+method)
		return reply.obj("result")
	}
}
func connectDesktop() channel {
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	data := must(exec.CommandContext(ctx, "codex", "app-server", "daemon", "version").Output())
	v := desktopObject(data)
	path := v.str("socketPath")
	check(v.str("status") == "running" && filepath.IsAbs(path), "桌面未运行")
	d := websocket.Dialer{HandshakeTimeout: 2 * time.Second, NetDialContext: func(c context.Context, _, _ string) (net.Conn, error) {
		return (&net.Dialer{}).DialContext(c, "unix", path)
	}}
	conn, _, e := d.Dial("ws://localhost/", nil)
	checked(e)
	s := &socket{ws: conn}
	ok := false
	defer func() {
		if !ok {
			s.close()
		}
	}()
	conn.SetReadLimit(16 << 20)
	s.call("initialize", object("clientInfo", object("name", "agent_dispatch", "version", "1"), "capabilities", object("experimentalApi", true)))
	s.write(object("method", "initialized", "params", event{}))
	ok = true
	return s
}
func identityOf(c channel, key, dir string) event {
	t := c.call("thread/read", object("threadId", key, "includeTurns", false)).obj("thread")
	check(t.str("id") == key && slices.Contains([]string{"Codex Desktop", "codex_work_desktop"}, t.str("originator")) && resolved(t.str("cwd")) == dir && string(t["ephemeral"]) == "false" && !slices.Contains(strings.Split(t.str("path"), "/"), "archived_sessions"), "桌面会话与工作树不匹配")
	return t
}

type presence struct {
	turn, parent               string
	created                    int64
	busy, bindable, idle, safe bool
}

func quiet(s event) bool {
	return s["activeFlags"] == nil || strings.TrimSpace(string(s["activeFlags"])) == "[]"
}
func inspectDesktop(c channel, t event) presence {
	key := t.str("thread")
	thread := identityOf(c, key, t.str("directory"))
	check(thread.str("attachedToThreadId") == "", "非独立会话")
	rows := c.call("thread/list", object("includedThreadIds", []string{key}, "limit", 1, "archived", false, "sourceKinds", []string{"vscode"})).rows("data")
	check(len(rows) == 1 && rows[0].str("id") == key, "未找到未归档的原会话")
	turns := c.call("thread/turns/list", object("threadId", key, "limit", 1, "sortDirection", "desc", "itemsView", "notLoaded")).rows("data")
	queue := c.call("thread/queue/list", object("threadId", key, "limit", 1))
	var last event
	if len(turns) > 0 {
		last = turns[0]
	}
	a, b := thread.obj("status"), rows[0].obj("status")
	status := a.str("type")
	busy := string(queue["data"]) != "[]" || queue.str("nextCursor") != "" || !quiet(a) || !quiet(b) || status == "active" || b.str("type") == "active" || last.str("status") == "inProgress"
	clear := !busy && status == b.str("type")
	complete := last.str("status") == "completed" && last.str("id") != ""
	direct := clear && status == "idle" && thread.flag("canAcceptDirectInput")
	return presence{last.str("id"), thread.str("forkedFromId"), thread.num("createdAt"), busy, clear && (status == "idle" || status == "notLoaded") && (len(turns) == 0 || complete), direct && complete, clear && (direct || status == "notLoaded") && complete}
}
func observation(packet, t event) string {
	rows := []event{packet}
	if packet["threads"] != nil {
		rows = packet.rows("threads")
	}
	var match event
	for _, r := range rows {
		if r.str("id") == t.str("thread") {
			check(match == nil, "重复观察")
			match = r
		}
	}
	age := now() - packet.number("observed_at")
	check(match.str("kind") == "codex" && match.str("hostId") == "local" && resolved(match.str("cwd")) == t.str("directory") && age >= 0 && age <= 30, "桌面观察过期或身份、目录不匹配")
	if !quiet(match) || match.str("status") == "active" {
		return "busy"
	}
	if match.str("status") == "idle" {
		return "idle"
	}
	return "unknown"
}

var workerID = regexp.MustCompile("^[A-Za-z0-9-]+$")

func sessions() string {
	base := os.Getenv("CODEX_HOME")
	if base == "" {
		base = filepath.Join(must(os.UserHomeDir()), ".codex")
	}
	return resolved(filepath.Join(base, "sessions"))
}

// Identity, fork origin and ordinal continuity are all required. Never return
// zero on malformed input. The payload of ordinary events is not retained.
func countWorker(t event) (n int) {
	defer func() {
		if recover() != nil {
			n = -1
		}
	}()
	key := t.str("thread")
	check(workerID.MatchString(key), "无效会话")
	path := ""
	checked(filepath.WalkDir(sessions(), func(p string, d os.DirEntry, e error) error {
		if e != nil {
			return e
		}
		if ok, _ := filepath.Match("rollout-*-"+key+".jsonl", d.Name()); ok {
			check(path == "", "日志不唯一")
			path = p
		}
		return nil
	}))
	check(path != "" && regular(path) && resolved(path) == path, "缺少日志")
	f := must(os.Open(path))
	defer f.Close()
	before := must(f.Stat())
	scan := bufio.NewScanner(f)
	scan.Buffer(make([]byte, 65536), 64<<20)
	check(scan.Scan(), "空日志")
	first, ok := parseObject(scan.Bytes())
	meta, _ := first.one("payload").(envelope)
	dir, _ := meta.one("cwd").(string)
	origin, _ := meta.one("originator").(string)
	check(ok && first.one("type") == "session_meta" && meta.one("id") == key && (meta["session_id"] == nil || meta.one("session_id") == key) && slices.Contains([]string{"Codex Desktop", "codex_work_desktop"}, origin) && resolved(dir) == resolved(t.str("directory")), "不匹配")
	parent, _ := meta.one("forked_from_id").(string)
	check((t.str("parent") == "" || t.str("parent") == parent) && (parent == "" || parent != key && !slices.Contains([]string{"new", "rollover"}, t.str("route"))), "来源不符")
	ordinal := int64(0)
	numbered := first.one("ordinal") != nil
	if parent != "" {
		ordinal = must(meta.one("forked_from_ordinal_exclusive").(json.Number).Int64())
		check(numbered && ordinal >= 0, "序号无效")
	} else {
		check(meta.one("forked_from_ordinal_exclusive") == nil, "无来源")
	}
	valid := func(row envelope) bool {
		if !numbered {
			return row.one("ordinal") == nil
		}
		return must(row.one("ordinal").(json.Number).Int64()) == ordinal
	}
	check(valid(first), "序号不符")
	for scan.Scan() {
		ordinal++
		r, ok := parseObject(scan.Bytes())
		kind, isString := r.one("type").(string)
		check(ok && valid(r) && isString && kind != "session_meta" && r["payload"] != nil, "日志不连续")
		if kind == "compacted" {
			n++
		}
	}
	checked(scan.Err())
	after := must(os.Stat(path))
	check(os.SameFile(before, after) && before.Size() == after.Size() && before.ModTime() == after.ModTime(), "日志变化")
	return n
}
func guard(t event) int {
	if len(t.list("scope")) == 0 {
		return 0
	}
	n := countWorker(t)
	check(n >= 0, "执行会话压缩次数未知，禁止派发")
	if t.str("route") == "fork" {
		p := countWorker(object("thread", t.str("parent"), "directory", t.str("parent_directory")))
		check(p >= 0, "父会话压缩次数未知")
		n = max(n, p)
	}
	check(n < 2 && (t.str("route") != "rollover" || n == 0), fmt.Sprintf("压缩 %d 次，停止首次派发", n))
	return n
}
