package main

import (
	"database/sql"
	"os"
	"path/filepath"
	"testing"
	"time"
)

// A second connection must be able to take the SQLite writer while a local
// desktop observation is in progress. A changed snapshot cancels the operation.
func TestUnlockedHandoff(t *testing.T) {
	for _, change := range []bool{false, true} {
		p, f, _ := fixture(t)
		f.dir = p.root
		p.action("handoff", []string{"reserve"})
		path := filepath.Join(p.common, "agent-dispatch.sqlite3")
		db := must(sql.Open("sqlite", path))
		defer db.Close()
		var call bool
		p.dial = func() channel {
			call = true
			if _, e := db.Exec("begin immediate"); e != nil {
				t.Fatal("desktop held the writer", e)
			}
			if change {
				must(db.Exec("update coordinator set data=json_set(data,'$.pending','other') where id=1"))
			}
			must(db.Exec("commit"))
			return f
		}
		offer := func() { p.action("handoff", []string{"offer", "00000000-0000-0000-0000-000000000001"}) }
		if change {
			stopped(t, offer)
		} else {
			offer()
		}
		if !call {
			t.Fatal("did not check desktop")
		}
	}
}

func TestUnlockedBinding(t *testing.T) {
	p, f, dir := fixture(t)
	s := p.open()
	s.save(job(p))
	s.close()
	path := filepath.Join(p.common, "agent-dispatch.sqlite3")
	db := must(sql.Open("sqlite", path))
	defer db.Close()
	p.dial = func() channel {
		if _, e := db.Exec("begin immediate"); e != nil {
			t.Fatal("bind held the writer", e)
		}
		must(db.Exec("rollback"))
		return f
	}
	p.action("bind", []string{"job", "worker", dir, "--request-id", "request-bind"})
	if !p.action("bind", []string{"job", "worker", dir, "--request-id", "request-bind"}).(event).flag("replayed") {
		t.Fatal("replayed bind lost")
	}
}

func TestResourceChangesAfterRegistration(t *testing.T) {
	p, _, _ := fixture(t)
	dir := filepath.Join(p.common, "super-codex-artifacts", "obj")
	checked(os.MkdirAll(dir, 0700))
	name := filepath.Join(dir, "a.o")
	checked(os.WriteFile(name, []byte("private"), 0600))
	old := time.Now().Add(-80 * time.Hour)
	checked(os.Chtimes(name, old, old))
	checked(os.Chtimes(dir, old, old))
	item := object("path", "obj", "identity", generation(dir), "class", "rebuildable", "rebuildable_files", []string{"a.o"}, "managed", true, "authorized", true, "no_users", true, "no_refs", true, "resolved", true, "rebuilt", true, "registered", old.Unix(), "last_use", old.Unix(), "file_proofs", map[string]string{"a.o": fingerprint("earlier build")})
	trialPolicy(t, p, object("resources", "shadow", "inventory", []event{item}, "policy_version", 1, "opt_in", old.Unix(), "valid_until", time.Now().Unix()+100, "max_items", 3, "max_bytes", 1000, "paused", false, "revoked", false))
	if p.preview().num("selected") != 0 {
		t.Error("replaced artifact selected despite mismatched proof")
	}
}

func TestReusedRejectedSample(t *testing.T) {
	t.Setenv("HOME", resolved(t.TempDir()))
	p, _, _ := fixture(t)
	trialPolicy(t, p, object("learning", "enforce", "principles", []string{"2"}))
	input := object("sample", "example", "principle", 2, "reproduced_without", true, "prevented_with", true, "control_passed", true)
	write := func(data string) { checked(os.WriteFile("example", []byte(data), 0600)) }
	write("source")
	src := p.lessons("publish", input)
	input.put("key", src.num("key"))
	input.put("revision", 1)
	for _, sample := range []string{"case1", "case2"} {
		write(sample)
		p.lessons("adopt", input)
		p.lessons("feedback", object("key", src.num("key"), "revision", 1, "outcome", "false_positive"))
	}
	write("case1")
	stopped(t, func() { p.lessons("adopt", input) })
}
