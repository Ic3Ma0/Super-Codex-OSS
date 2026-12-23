package main

import (
	"bytes"
	"crypto/sha256"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
)

// Keep every occurrence for evidence. Duplicate keys veto acceptance even when
// the last value alone would look valid.
type envelope map[string][]any

func (v envelope) one(k string) any {
	if len(v[k]) != 1 {
		return nil
	}
	return v[k][0]
}
func decodeNode(d *json.Decoder, depth int, dup *bool) (any, error) {
	if depth > 256 {
		return nil, errors.New("JSON 过深")
	}
	token, e := d.Token()
	if e != nil {
		return nil, e
	}
	switch token {
	case json.Delim('{'):
		o := envelope{}
		for d.More() {
			k, e := d.Token()
			if e != nil {
				return nil, e
			}
			name, ok := k.(string)
			if !ok {
				return nil, errors.New("无效字段")
			}
			value, e := decodeNode(d, depth+1, dup)
			if e != nil {
				return nil, e
			}
			if len(o[name]) > 0 {
				*dup = true
			}
			o[name] = append(o[name], value)
		}
		_, e = d.Token()
		return o, e
	case json.Delim('['):
		var a []any
		for d.More() {
			v, e := decodeNode(d, depth+1, dup)
			if e != nil {
				return nil, e
			}
			a = append(a, v)
		}
		_, e = d.Token()
		return a, e
	}
	return token, nil
}
func parseObject(data []byte) (envelope, bool) {
	d := json.NewDecoder(bytes.NewReader(data))
	d.UseNumber()
	duplicate := false
	v, e := decodeNode(d, 0, &duplicate)
	if e != nil {
		return nil, false
	}
	if _, e = d.Token(); e != io.EOF {
		return nil, false
	}
	o, ok := v.(envelope)
	return o, ok && !duplicate
}

var turnRE = regexp.MustCompile("^[a-zA-Z0-9_-]{1,128}$")

func fingerprint(turn string) string { return fmt.Sprintf("%x", sha256.Sum256([]byte(turn))) }

type verdict struct {
	result, turn string
	seen         words
}

func outcome(raw []byte, thread, previous string) verdict {
	root, ok := parseObject(raw)
	v := verdict{"unknown", "", words{}}
	if root == nil || strings.TrimSpace(thread) == "" {
		return v
	}
	valid := ok && turnRE.MatchString(previous)
	yes, no, denied := false, false, false
	turns := words{}
	missing := false
	// Binding 0 is unspecified, -1 contradictory, 1 established.
	inspect := func(obj envelope, role string, parent int) int {
		if obj == nil || parent < 0 {
			valid = false
			return -1
		}
		bound := parent
		for _, x := range obj["threadId"] {
			if x != thread {
				valid = false
				return -1
			}
			bound = 1
		}
		for _, x := range obj["hostId"] {
			if x != "local" {
				valid = false
				return -1
			}
		}
		for _, x := range obj["turnId"] {
			if t, ok := x.(string); bound == 1 && ok && turnRE.MatchString(t) {
				v.seen[fingerprint(t)] = true
			}
		}
		if role == "block" {
			for k := range obj {
				if !slices.Contains([]string{"text", "type", "annotations", "_meta"}, k) {
					valid = false
				}
			}
			if obj["text"] == nil {
				valid = false
			}
			return bound
		}
		if role == "payload" {
			if obj["content"] != nil || obj["structuredContent"] != nil {
				valid = false
			}
			if obj["turnId"] == nil {
				missing = true
			}
		}
		if (role == "payload" || obj["turnId"] != nil) && obj.one("threadId") != thread {
			valid = false
		}
		for _, k := range []string{"isError", "error"} {
			if obj[k] != nil && obj.one(k) != false {
				valid = false
			}
		}
		if obj["status"] != nil {
			s, _ := obj.one("status").(string)
			if !slices.Contains([]string{"accepted", "sent", "success", "completed", "inProgress"}, s) {
				valid = false
			}
			yes = true
		}
		for _, k := range []string{"success", "submitted"} {
			if obj[k] != nil {
				flag, good := obj.one(k).(bool)
				if !good {
					valid = false
				}
				if flag {
					yes = true
				} else {
					no = true
					if k == "submitted" {
						denied = true
					}
				}
			}
		}
		if obj["turnId"] != nil {
			t, _ := obj.one("turnId").(string)
			if !turnRE.MatchString(t) || t == previous {
				valid = false
			}
			turns[t] = true
			yes = true
		}
		return bound
	}
	role := "payload"
	if root["structuredContent"] != nil || root["content"] != nil {
		role = "outer"
	}
	owner := inspect(root, role, 0)
	for _, x := range root["structuredContent"] {
		o, _ := x.(envelope)
		inspect(o, "payload", owner)
	}
	for _, x := range root["content"] {
		blocks, _ := x.([]any)
		if len(blocks) != 1 {
			valid = false
		}
		for _, b := range blocks {
			block, _ := b.(envelope)
			if block == nil || block["type"] == nil {
				valid = false
				continue
			}
			isText := true
			for _, typ := range block["type"] {
				if typ != "text" {
					isText = false
				}
			}
			if !isText {
				valid = false
				continue
			}
			bound := inspect(block, "block", owner)
			for _, x := range block["text"] {
				text, _ := x.(string)
				body, ok := parseObject([]byte(text))
				if !ok {
					valid = false
				}
				inspect(body, "payload", bound)
			}
		}
	}
	if valid && no && !yes && denied {
		v.result = "failed"
	}
	if valid && yes && !no && !missing && len(turns) == 1 {
		for t := range turns {
			v.result = "accepted"
			v.turn = t
		}
	}
	return v
}
func (t event) list(key string) []string {
	var out []string
	_ = json.Unmarshal(t[key], &out)
	return out
}
func (t event) flag(key string) bool { return string(t[key]) == "true" }
func (t event) obj(key string) event { var o event; _ = json.Unmarshal(t[key], &o); return o }
func saveEvent(tx *sql.Tx, t event) error {
	raw, e := json.Marshal(t)
	if e != nil {
		return e
	}
	_, e = tx.Exec("insert into events(id,data) values(?,?)", t.str("id"), string(raw))
	return e
}
func replay(tx *sql.Tx, t event, turn string) (bool, error) {
	rows, e := tx.Query("select data from events where json_extract(data,'$.thread')=? order by rowid", t.str("thread"))
	if e != nil {
		return true, e
	}
	defer rows.Close()
	reserved := false
	for rows.Next() {
		var raw string
		var o event
		if e = rows.Scan(&raw); e != nil {
			return true, e
		}
		if e = json.Unmarshal([]byte(raw), &o); e != nil {
			return true, e
		}
		if !reserved && (o.str("idle_turn") == turn || o.str("routed_turn") == turn) {
			return true, nil
		}
		same := o.str("id") == t.str("id")
		if !same || !reserved {
			r := o.obj("rescue")
			if slices.Contains(o.list("native_seen"), fingerprint(turn)) || slices.Contains([]string{o.str("native_turn"), o.str("turn_id"), r.str("failed"), r.str("turn_id")}, turn) {
				return true, nil
			}
		}
		if same && (t.str("native_token") != "" && o.str("native_token") == t.str("native_token") ||
			t.str("delivery") == "sending" && o.str("delivery") == "sending" && o.str("dispatch_id") == t.str("dispatch_id")) {
			reserved = true
		}
	}
	return !reserved, rows.Err()
}
func applyReceipt(tx *sql.Tx, t event, token string, raw []byte) (bool, error) {
	if token == "" || token != t.str("dispatch_id") || token != t.str("native_token") {
		return false, errors.New("原生回执不匹配")
	}
	v := outcome(raw, t.str("thread"), t.str("idle_turn"))
	if v.turn != "" && v.turn != t.str("native_turn") {
		known, e := replay(tx, t, v.turn)
		if e != nil {
			return false, e
		}
		if known {
			v.turn = ""
			v.result = "unknown"
		}
	}
	prior := t.str("native_result")
	frozen := t.str("state") == "blocked" && t.str("delivery") == "prepared"
	changed := prior == "" && (frozen || len(t.list("native_seen")) > 0) && !t.flag("paused_receipt")
	if changed {
		t.put("paused_receipt", true)
	}
	if t.flag("paused_receipt") {
		v.turn = ""
		v.result = "unknown"
	}
	claimed := t.str("delivery") == "claimed"
	open := prior == "" && t.str("state") != "cancel" && (claimed || t.str("state") == "running" && t.str("delivery") == "prepared")
	confirmed := t.str("native_turn")
	if open {
		confirmed = v.turn
	}
	delete(v.seen, fingerprint(confirmed))
	seen := t.list("native_seen")
	for k := range v.seen {
		if !slices.Contains(seen, k) {
			seen = append(seen, k)
			changed = true
		}
	}
	if len(seen) > 0 {
		slices.Sort(seen)
		t.put("native_seen", seen)
	}
	if prior != "" {
		if prior != v.result || t.str("native_turn") != v.turn {
			return changed, errors.New("回执已登记，禁止改写")
		}
		return changed, nil
	}
	if !open {
		return changed, errors.New("任务不在执行中，投递已失效")
	}
	t.put("native_result", v.result)
	if v.turn != "" {
		t.put("native_turn", v.turn)
	}
	if !claimed {
		t.put("delivery", map[string]string{"accepted": "sent", "unknown": "uncertain", "failed": "failed"}[v.result])
		t.put("reason", map[string]string{"accepted": "原生工具确认接收，等待认领", "unknown": "结果不明，核对原线程，禁止重发", "failed": "原生明确失败，核实后撤回"}[v.result])
	}
	return true, nil
}
func dispatchReceipt(common, prefix string, args []string) error {
	cwd, _ := os.Getwd()
	if cwd != filepath.Dir(common) || len(args) != 2 {
		return errors.New("请在主目录提交回执")
	}
	raw, e := io.ReadAll(io.LimitReader(os.Stdin, 8<<20))
	if e != nil || len(raw) == 8<<20 {
		return errors.New("回执读取失败，禁止重发")
	}
	db, e := writer(filepath.Join(common, prefix+"-dispatch.sqlite3"))
	if e != nil {
		return e
	}
	defer db.Close()
	tx, e := db.Begin()
	if e != nil {
		return e
	}
	defer tx.Rollback()
	a, e := control(tx)
	if e != nil || a.Current == "" || a.Current != os.Getenv("CODEX_THREAD_ID") {
		return errors.New("当前会话不是主目录总指挥")
	}
	if a.Pending != nil {
		return errors.New("交接中，暂停派单，勿重复创建")
	}
	items, e := latest(tx)
	if e != nil {
		return e
	}
	for _, t := range items {
		if t.str("id") == args[0] {
			changed, rejected := applyReceipt(tx, t, args[1], raw)
			if changed {
				if e = saveEvent(tx, t); e != nil {
					return e
				}
				if e = tx.Commit(); e != nil {
					return e
				}
			}
			if rejected != nil {
				return rejected
			}
			return json.NewEncoder(os.Stdout).Encode(map[string]string{"id": args[0], "delivery": t.str("delivery"), "result": t.str("native_result")})
		}
	}
	return errors.New("原生回执不匹配")
}
