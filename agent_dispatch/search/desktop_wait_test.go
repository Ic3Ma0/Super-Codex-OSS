package main

import (
	"database/sql"
	"os"
	"path/filepath"
	"testing"
)

// All observations below are local fakes. The contender uses SQLite's default
// zero busy timeout so a held writer is visible even for a very short wait.
func observeWriter(t *testing.T, p *repository, f *fakeDesktop, changeAt int) *int {
	t.Helper()
	db := must(sql.Open("sqlite", filepath.Join(p.common, "agent-dispatch.sqlite3")))
	t.Cleanup(func() { db.Close() })
	count := 0
	p.dial = func() channel {
		count++
		if _, e := db.Exec("begin immediate"); e != nil {
			t.Fatal("desktop held the writer", count, e)
		}
		if count == changeAt {
			must(db.Exec("update coordinator set data=json_set(data,'$.pending','other') where id=1"))
		}
		must(db.Exec("commit"))
		return f
	}
	return &count
}

func TestReuseAfterSyncWriter(t *testing.T) {
	for _, drift := range []bool{false, true} {
		p, f, dir := fixture(t)
		done := reservedJob(p, dir)
		done.put("state", "done")
		done.put("head", done.str("base"))
		done.put("event_id", 1)
		s := p.open()
		s.save(done)
		s.close()
		checked(os.WriteFile("a", []byte("after\n"), 0600))
		git(p.root, "add", "a")
		git(p.root, "commit", "-qm", "after")
		change := 0
		if drift {
			change = 3
		}
		calls := observeWriter(t, &p, f, change)
		attempt := func() {
			c := p.open()
			defer c.close()
			n := job(p)
			n.put("id", "next")
			n.put("reason_override", "fixture")
			c.prepare(n, c.by["job"], "")
			c.save(n)
		}
		if drift {
			stopped(t, attempt)
		} else {
			attempt()
		}
		if *calls != 3 || f.sent != 0 {
			t.Fatal("unexpected observations", *calls, f.sent)
		}
		final := p.open()
		if drift {
			if final.by["next"] != nil || final.by["job"].str("sync_head") != "" {
				t.Fatal("partial operation committed")
			}
		} else if final.by["next"].str("route") != "reuse" || final.by["job"].str("sync_head") != git(dir, "rev-parse", "HEAD") {
			t.Fatal("sync proof or binding lost")
		}
		final.close()
	}
}

func TestRotationReadyWriter(t *testing.T) {
	for _, change := range []int{0, 1} {
		p, f, dir := fixture(t)
		calls := observeWriter(t, &p, f, change)
		attempt := func() {
			s := p.open()
			defer s.close()
			v := job(p)
			v.put("route", "rollover")
			v.put("rotation", object("phase", "arrived", "thread", "worker", "directory", dir, "token", "test"))
			if s.rotation(v, "rollover", nil).str("phase") != "ready" {
				t.Fatal("missing readiness")
			}
		}
		if change == 1 {
			stopped(t, attempt)
		} else {
			attempt()
		}
		if *calls != 1 || f.sent != 0 {
			t.Fatal(*calls)
		}
	}
}

func TestLateChildWriter(t *testing.T) {
	p, f, dir := fixture(t)
	o := reservedJob(p, dir)
	calls := observeWriter(t, &p, f, 1)
	s := p.open()
	defer s.close()
	stopped(t, func() { s.verifyRotation(object("fork_failure", object("source", o.str("id"), "issued", 1))) })
	if *calls != 1 || f.sent != 0 {
		t.Fatal(*calls)
	}
}
