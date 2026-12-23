package main

import (
	"database/sql"
	"os"
	"path/filepath"
	"testing"
)

func TestEvidence(t *testing.T) {
	dir, _ := filepath.EvalSymlinks(t.TempDir())
	n := Note{Kind: "rule", Text: "must", File: "CLAUDE.md", Stamp: []string{"100644", "old"}}
	for s, want := range map[string]string{"other\nmust\n": "有据", "must change": "文件漂移待核"} {
		if e := os.WriteFile(filepath.Join(dir, n.File), []byte(s), 0600); e != nil {
			t.Fatal(e)
		}
		if got := n.status(dir, nil); got != want {
			t.Fatal(got)
		}
	}
	a := &Note{ID: "a", Scope: "lib", Text: "x", State: "有据"}
	b := &Note{ID: "b", Scope: "lib", Text: "y", Replaces: "a", State: "有据"}
	resolve([]*Note{a, b}, nil)
	if a.State != "已替代" || b.State != "有据" {
		t.Fatal(a, b)
	}
	c := &Note{ID: "c", Scope: "lib", Text: "z", State: "有据"}
	resolve([]*Note{a, b, c}, nil)
	if b.State != "冲突待核" || c.State != b.State {
		t.Fatal(b, c)
	}
}

func TestMaintenance(t *testing.T) {
	path := filepath.Join(t.TempDir(), "board.db")
	db, e := sql.Open("sqlite", path)
	if e != nil {
		t.Fatal(e)
	}
	defer db.Close()
	_, e = db.Exec(`CREATE TABLE notes(id TEXT PRIMARY KEY,data TEXT);` + schema + `
 INSERT INTO kb_meta VALUES(1,0,'go');
 INSERT INTO notes VALUES('k','{"kind":"lesson","topic":"页码","scope":"lib/wrist","text":"几何","deps":["source"]}')`)
	if e != nil {
		t.Fatal(e)
	}
	for _, a := range [][]string{{"rebuild"}, {"rebuild"}, {"seen", "k"}, {"reuse", "k"}} {
		if e = maintain(path, a); e != nil {
			t.Fatal(e)
		}
	}
	if maintain(path, []string{"seen", "k", "missing"}) == nil {
		t.Fatal("partial write")
	}
	for _, q := range []string{"select count(*) from kb_term where term='页码'", "select count(*) from kb_edge where target='source'", "select count from kb_feedback where action='seen'"} {
		var count int
		if e = db.QueryRow(q).Scan(&count); e != nil || count != 1 {
			t.Fatal(q, count, e)
		}
	}
}

func TestRoleAndScope(t *testing.T) {
	for query, want := range map[string]string{"接班": "admin", "书签": "lesson", "新页面": "theme"} {
		ns := []*Note{{Kind: "decision", ID: "admin", Topic: "总指挥换班", Scope: "*", State: "有据"},
			{Kind: "decision", ID: "theme", Topic: "全局外观", Scope: "*", State: "有据"},
			{Kind: "lesson", ID: "lesson", Topic: "书签", Scope: "design", State: "仅供参考"}}
		got := rank(nil, ns, Request{Query: query}, terms(query), expand("mobile", query, nil), nil, nil, "mobile")
		if len(got) != 1 || got[0].ID != want {
			t.Fatal(query, got)
		}
	}
}

func TestDirectoryDoesNotOverrideIntent(t *testing.T) {
	r := Request{Query: "页码", Scopes: []string{"assets/figure"}}
	ns := []*Note{{Kind: "lesson", Topic: "翻页", Scope: "assets/figure", State: "仅供参考"},
		{Kind: "lesson", Topic: "页码", Scope: "tools/figure", State: "仅供参考"}}
	got := rank(nil, ns, r, terms(r.Query), nil, nil, nil, "mobile")
	if len(got) != 1 || got[0].Topic != "页码" {
		t.Fatal(got)
	}
}

func TestAdministrativeDocumentation(t *testing.T) {
	r := Request{Query: "总指挥交接", Scopes: []string{"docs/agents"}}
	ns := []*Note{{Kind: "decision", Topic: "总指挥换班", Scope: "*", State: "有据"}, {Kind: "rule", Topic: "产品验收", Scope: "*", State: "有据"}}
	got := rank(nil, ns, r, terms(r.Query), expand("mobile", r.Query, r.Scopes), nil, nil, "mobile")
	if len(got) != 1 || got[0].Topic != "总指挥换班" {
		t.Fatal(got)
	}
}
