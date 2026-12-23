package main

import (
	"crypto/sha256"
	"database/sql"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

const events = `CREATE TABLE IF NOT EXISTS kb_feedback(id TEXT,action TEXT,count INTEGER NOT NULL, touched INTEGER,PRIMARY KEY(id,action)) WITHOUT ROWID`

func maintain(path string, args []string) error {
	db, e := writer(path)
	if e != nil {
		return e
	}
	defer db.Close()
	tx, e := db.Begin()
	if e != nil {
		return e
	}
	defer tx.Rollback()
	if args[0] == "rebuild" {
		if e = rebuild(tx); e != nil {
			return e
		}
	} else {
		if len(args) < 2 || !regexp.MustCompile("^(seen|adopt|correct|verify|reuse)$").MatchString(args[0]) {
			return fmt.Errorf("invalid feedback")
		}
		if req := os.Getenv("BOARD_REQUEST_ID"); req != "" && args[0] != "seen" {
			if !regexp.MustCompile("^[a-zA-Z0-9_-]{8,80}$").MatchString(req) {
				return fmt.Errorf("无效请求编号")
			}
			if _, e = tx.Exec("create table if not exists kb_receipt(request text primary key,result text not null)"); e != nil {
				return e
			}
			res, e := tx.Exec("insert into kb_receipt values(?,?) on conflict(request) do nothing", req, canonical(args))
			if e != nil {
				return e
			}
			if count, _ := res.RowsAffected(); count == 0 {
				var old string
				if e = tx.QueryRow("select result from kb_receipt where request=?", req).Scan(&old); e != nil || old != canonical(args) {
					return fmt.Errorf("请求编号已用")
				}
				return nil
			}
		}
		if _, e = tx.Exec(events); e != nil {
			return e
		}
		for _, id := range args[1:] {
			res, e := tx.Exec(`INSERT INTO kb_feedback SELECT id,?,1,unixepoch() FROM notes WHERE id=? ON CONFLICT(id,action) DO UPDATE SET count=count+1,touched=unixepoch()`, args[0], id)
			if e != nil {
				return e
			}
			if k, _ := res.RowsAffected(); k != 1 {
				return fmt.Errorf("missing note")
			}
		}
	}
	return tx.Commit()
}
func feedback(tx *sql.Tx, ns []*Note) {
	by := map[string]*Note{}
	for _, n := range ns {
		n.Feedback = map[string]int{}
		by[n.ID] = n
	}
	rows, e := tx.Query("select id,action,count from kb_feedback")
	if e != nil {
		return
	}
	defer rows.Close()
	for rows.Next() {
		var id, a string
		var count int
		if rows.Scan(&id, &a, &count) == nil && by[id] != nil {
			by[id].Feedback[a] = count
		}
	}
}

var camel = regexp.MustCompile("([a-z])([A-Z])")
var han = regexp.MustCompile("[一-鿿]")

func postings(n Note) map[string]int {
	s := strings.Join([]string{n.Topic, n.Text, n.Why, n.Scope, n.File}, " ")
	m := terms(s)
	for w := range terms(camel.ReplaceAllString(s, "$1 $2")) {
		m[w] = 1
	}
	for _, w := range han.FindAllString(s, -1) {
		m[w] = 1
	}
	for _, w := range strings.Fields("lib test dart js md assets 用户 实现 调整 功能 项目 优化 修改 开发") {
		delete(m, w)
	}
	for p := strings.ToLower(n.Scope); p != "." && p != "/"; p = filepath.Dir(p) {
		m["@"+p] = 1
	}
	return m
}

// Rebuild only the disposable v1 projections, atomically, from original JSON bytes.
func rebuild(tx *sql.Tx) error { return project(tx, true) }
func project(tx *sql.Tx, full bool) error {
	var version int
	if e := tx.QueryRow("select version from kb_meta where version=1 and (select count(*) from sqlite_master where type='trigger' and name in ('kb_add','kb_edit','kb_remove'))=3").Scan(&version); e != nil {
		return e
	}
	filter := ""
	if !full {
		filter = " where id in (select id from kb_dirty)"
	}
	for _, table := range []string{"kb_item", "kb_term", "kb_edge"} {
		if _, e := tx.Exec("delete from " + table + filter); e != nil {
			return e
		}
	}
	rows, e := tx.Query("select id,rowid,data from notes" + filter)
	if e != nil {
		return e
	}
	defer rows.Close()
	put, e := tx.Prepare("insert into kb_term values(?,?,?)")
	if e != nil {
		return e
	}
	defer put.Close()
	for rows.Next() {
		var id, raw string
		var seq int
		var n Note
		if e = rows.Scan(&id, &seq, &raw); e != nil {
			return e
		}
		if e = json.Unmarshal([]byte(raw), &n); e != nil {
			return e
		}
		state := "reported"
		switch n.Kind {
		case "rule", "decision", "reject":
			state = "policy"
		case "intent", "contract":
			state = "pending"
		case "delivery":
			state = "history"
		default:
			if n.Event != 0 && n.Source != "执行端备注" {
				state = "accepted"
			}
		}
		_, e = tx.Exec(`insert into kb_item select ?,?,?,?,lower(?),j->>'task',j->>'event',j->>'head',j->>'file',j->>'$.stamp[0]',j->>'$.stamp[1]',?,? from (select ? j)`, id, seq, n.Kind, n.Topic, strings.ToLower(n.Scope), state, fmt.Sprintf("%x", sha256.Sum256([]byte(raw))), raw)
		if e != nil {
			return e
		}
		edges := map[string][]string{"depends": n.Deps}
		if n.Replaces != "" {
			edges["replaces"] = []string{n.Replaces}
		}
		if n.Kind == "delivery" {
			edges["summary"] = []string{n.Task}
		}
		for rel, keys := range edges {
			for _, k := range keys {
				if _, e = tx.Exec("insert or ignore into kb_edge values(?,?,?)", id, rel, k); e != nil {
					return e
				}
			}
		}
		for w := range postings(n) {
			if _, e = put.Exec(w, seq, id); e != nil {
				return e
			}
		}
	}
	if e = rows.Err(); e != nil {
		return e
	}
	_, e = tx.Exec("delete from kb_dirty")
	if e == nil && full {
		_, e = tx.Exec("update kb_meta set revision=revision+1")
	}
	return e
}
