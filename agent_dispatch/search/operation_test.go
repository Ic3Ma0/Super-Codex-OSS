package main

import (
	"os"
	"testing"
)

func TestReceiptAndEffectCrashWindows(t *testing.T) {
	p, _, _ := fixture(t)
	s := p.open()
	defer s.close()
	tx := s.tx
	op, _, err := beginOperation(tx, p, "job", "plan", "one", nil)
	checked(err)
	checked(saveEvent(tx, job(p)))
	checked(op.record(tx, job(p)))
	checked(queueEffect(tx, "job", version(tx, "job"), "notice"))
	checked(tx.Rollback())
	var n int
	checked(s.db.QueryRow("select count(*) from events").Scan(&n))
	if n != 0 {
		t.Fatal("premature commit")
	}
	tx = must(s.db.Begin())
	defer tx.Rollback()
	op, prior, err := beginOperation(tx, p, "job", "plan", "one", nil)
	checked(err)
	if prior != nil {
		t.Fatal("phantom receipt")
	}
	checked(saveEvent(tx, job(p)))
	checked(op.record(tx, job(p)))
	v := version(tx, "job")
	checked(queueEffect(tx, "job", v, "notice"))
	checked(tx.Commit())
	calls := 0
	for i := 0; i < 2; i++ {
		consumeEffect(s.db, "job", v, "notice", func() string { calls++; panic("accepted, response lost") })
	}
	var status string
	checked(s.db.QueryRow("select status from effects").Scan(&status))
	if calls != 1 || status != "unknown" {
		t.Fatal(calls, status)
	}
}

func TestRequestRetrySuppressesCreation(t *testing.T) {
	p, _, _ := fixture(t)
	args := []string{"job", "--scope", "a", "--goal", "something", "--accept", "ok", "--request-id", "first"}
	if p.action("plan", args).(event).obj("request") == nil {
		t.Fatal("missing request")
	}
	out := p.action("plan", args).(event)
	if out.obj("request") != nil || !out.flag("replayed") {
		t.Fatal(out)
	}
	args[4] = "different"
	stopped(t, func() { p.action("plan", args) })
	t.Setenv("CODEX_THREAD_ID", "other")
	args[4] = "something"
	stopped(t, func() { p.action("plan", args) })
}

func TestDecisionIdentityAndExternalEvidence(t *testing.T) {
	root := t.TempDir()
	checked(os.WriteFile(root+"/agent-notifications.enabled", nil, 0600))
	calls := 0
	for _, k := range []string{"a", "a", "b", "b"} {
		notifyCommitted(root, "agent", object("id", "job", "state", "blocked", "needs_user", "same", "decision_id", k), func(string, string) error { calls++; return nil })
	}
	if calls != 2 {
		t.Fatal(calls)
	}
	s := session{by: map[string]event{"x": object("state", "done")}}
	for _, kind := range []string{"external", "unknown"} {
		if s.ready(object("dependencies", []event{object("kind", kind, "id", "x", "satisfied", false)})) {
			t.Fatal(kind)
		}
	}
}

func TestTypedReservationAndChangedEvidence(t *testing.T) {
	p, _, _ := fixture(t)
	a := []string{"typed", "--goal", "scope", "--accept", "verify", "--scope", "a", "--dependency", "external", "service", "--dependency", "external", "device"}
	result := p.action("plan", a).(event)
	if result.str("state") != "waiting" || len(result.rows("dependencies")) != 2 {
		t.Fatal(result)
	}
	stopped(t, func() { p.action("activate", []string{"typed", "--base", "HEAD"}) })
	t.Setenv("CODEX_EXPECTED_VERSION", "99")
	stopped(t, func() { p.action("plan", []string{"second", "--goal", "demo", "--accept", "test", "--readonly"}) })
}
