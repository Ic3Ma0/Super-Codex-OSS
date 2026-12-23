package main

import (
	"database/sql"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

func TestIntegrationPrepareAndApplyIsIdempotent(t *testing.T) {
	p, _, dir := fixture(t)
	base := git(p.root, "rev-parse", "HEAD")
	if err := os.WriteFile(filepath.Join(dir, "a"), []byte("integrated\n"), 0600); err != nil {
		t.Fatal(err)
	}
	git(dir, "add", "a")
	git(dir, "commit", "-qm", "worker change")
	head := git(dir, "rev-parse", "HEAD")
	db := must(sql.Open("sqlite", filepath.Join(p.common, "agent-dispatch.sqlite3")))
	defer db.Close()
	task := object("id", "job", "state", "review", "base", base, "head", head, "paths", []string{"a"}, "goal", "test", "scope", []string{"a"}, "delivery", "claimed", "thread", "worker", "directory", dir, "dispatch_id", "round", "review", "checked")
	task.put("local_review", binding(task))
	data, _ := json.Marshal(task)
	if _, err := db.Exec("insert into events(id,data) values(?,?)", "job", string(data)); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PWD", p.root)
	got := p.integrationPrepare("job")
	if got.str("status") != "prepared" || got.str("token") == "" {
		t.Fatal(got)
	}
	t.Setenv("CODEX_THREAD_ID", "intruder")
	stopped(t, func() { p.integrationApply("job", got.str("token")) })
	t.Setenv("CODEX_THREAD_ID", "boss")
	if out := p.integrationApply("job", got.str("token")); out.str("status") != "applied" || out.flag("idempotent") {
		t.Fatal(out)
	}
	if out := p.integrationApply("job", got.str("token")); !out.flag("idempotent") {
		t.Fatal(out)
	}
	content, err := os.ReadFile(filepath.Join(p.root, "a"))
	if err != nil {
		t.Fatal(err)
	}
	if string(content) != "integrated\n" {
		t.Fatalf("main content = %q", content)
	}
	checked(os.WriteFile("a", []byte("base\n"), 0600))
	stopped(t, func() { p.integrationApply("job", got.str("token")) })
	if string(must(os.ReadFile("a"))) != "base\n" {
		t.Fatal("consumed token rewrote file")
	}
}

func TestPrepareInvalidationAndInterruptedApply(t *testing.T) {
	for _, cause := range []string{"rotation", "withdrawn", "review", "external", "owner", "worker", "uncommitted", "applied-before-commit"} {
		t.Run(cause, func(t *testing.T) {
			p, _, dir := fixture(t)
			base := git(p.root, "rev-parse", "HEAD")
			checked(os.WriteFile(filepath.Join(dir, "a"), []byte("new\n"), 0600))
			git(dir, "commit", "-qam", "reviewed change")
			task := object("id", "job", "state", "review", "base", base, "head", git(dir, "rev-parse", "HEAD"), "paths", []string{"a"}, "goal", "demo", "scope", []string{"a"}, "delivery", "claimed", "thread", "worker", "directory", dir, "dispatch_id", "one", "review", "verified")
			task.put("local_review", binding(task))
			db := must(sql.Open("sqlite", filepath.Join(p.common, "agent-dispatch.sqlite3")))
			defer db.Close()
			appendEvent := func() {
				_, err := db.Exec("insert into events(id,data) values('job',?)", string(must(json.Marshal(task))))
				checked(err)
			}
			appendEvent()
			token := p.integrationPrepare("job").str("token")
			switch cause {
			case "rotation":
				task.put("dispatch_id", "two")
				appendEvent()
			case "withdrawn":
				task.put("state", "cancel")
				appendEvent()
			case "review":
				task.put("review", "changed")
				appendEvent()
			case "external":
				task.put("dependencies", []event{object("kind", "external", "id", "device", "satisfied", false)})
				appendEvent()
			case "owner":
				_, err := db.Exec("update coordinator set data=json_set(data,'$.current','new-manager')")
				checked(err)
			case "worker":
				checked(os.WriteFile(filepath.Join(dir, "a"), []byte("unreviewed\n"), 0600))
			case "uncommitted":
				checked(os.WriteFile("a", []byte("user\n"), 0600))
			case "applied-before-commit":
				checked(os.WriteFile("a", []byte("new\n"), 0600))
			}
			before := string(must(os.ReadFile("a")))
			stopped(t, func() { p.integrationApply("job", token) })
			if string(must(os.ReadFile("a"))) != before {
				t.Fatal("overwritten")
			}
			var status string
			checked(db.QueryRow("select json_extract(data,'$.status') from integration_plans where id='job'").Scan(&status))
			if status != "prepared" {
				t.Fatal("false completion")
			}
		})
	}
}

func TestInterruptedApplyCanOnlyConfirmObservedTree(t *testing.T) {
	p, _, dir := fixture(t)
	base := git(p.root, "rev-parse", "HEAD")
	checked(os.WriteFile(filepath.Join(dir, "a"), []byte("updated\n"), 0600))
	git(dir, "commit", "-qam", "updated")
	task := object("id", "job", "state", "review", "base", base, "head", git(dir, "rev-parse", "HEAD"), "paths", []string{"a"}, "scope", []string{"a"}, "thread", "worker", "delivery", "claimed", "dispatch_id", "round", "directory", dir, "review", "verified")
	task.put("local_review", binding(task))
	db := must(writer(filepath.Join(p.common, "agent-dispatch.sqlite3")))
	defer db.Close()
	must(db.Exec("insert into events(id,data) values('job',?)", canonical(task)))
	token := p.integrationPrepare("job").str("token")
	must(db.Exec("update integration_plans set data=json_set(data,'$.status','applying')"))
	stopped(t, func() { p.integrationApply("job", token) })
	stopped(t, func() { p.integration("job", token, true) })
	checked(os.WriteFile("a", []byte("updated\n"), 0600))
	if !p.integration("job", token, true).flag("recovered") {
		t.Fatal("no confirmation")
	}
	stopped(t, func() { p.integration("job", token, true) })
}
