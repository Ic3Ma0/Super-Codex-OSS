package main

import (
	"local/super-codex/boardsearch/rehearsal"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestApprovalDriftAndRetry(t *testing.T) {
	p, _, dir := fixture(t)
	base := git(p.root, "rev-parse", "HEAD")
	checked(os.WriteFile(filepath.Join(dir, "a"), []byte("new\n"), 0600))
	git(dir, "commit", "-qam", "reviewed")
	task := object("id", "job", "state", "review", "base", base, "head", git(dir, "rev-parse", "HEAD"), "paths", []string{"a"}, "goal", "demo", "scope", []string{"a"}, "delivery", "claimed", "thread", "worker", "directory", dir, "dispatch_id", "one", "review", "verified", "accept", "check")
	task.put("local_review", binding(task))
	db := must(writer(filepath.Join(p.common, "agent-dispatch.sqlite3")))
	defer db.Close()
	save := func() { must(db.Exec("insert into events(id,data) values('job',?)", canonical(task))) }
	save()
	plan := p.integrationPrepare("job")
	p.integrationApply("job", plan.str("token"))
	checked(os.WriteFile("a", []byte("base\n"), 0600))
	t.Setenv("CODEX_THREAD_ID", "worker")
	t.Run("worker cannot replay consumed plan", func(t *testing.T) { stopped(t, func() { p.heal("job") }) })
	task.put("state", "blocked")
	task.put("needs_user", "approval?")
	save()
	t.Run("hold for decision", func(t *testing.T) { stopped(t, func() { p.heal("job") }) })
	task.put("state", "review")
	delete(task, "needs_user")
	trialPolicy(t, p, nil)
	p.assess(task)
	save()
	t.Setenv("CODEX_THREAD_ID", "boss")
	grant := p.assurance("grant", "job", object("reviewer", "reader", "readonly_context", true))
	t.Setenv("CODEX_THREAD_ID", "reader")
	t.Setenv("SUPER_CODEX_REVIEW_CAPABILITY", grant.str("capability"))
	must(db.Exec("insert into events(id,data) values('other',?)", canonical(object("id", "other", "thread", "reader", "state", "running"))))
	t.Run("reviewer became writer", func(t *testing.T) { stopped(t, func() { p.assurance("brief", "job", nil) }) })
}
func TestUnknownRiskAndReview(t *testing.T) {
	if assessment(object("goal", "修改会话状态机", "scope", []string{"state.go"})).Next() != "independent_review" {
		t.Error("state mutation bypassed review")
	}
	if assessment(object("goal", "modify clock label", "scope", []string{"clock.dart"})).Next() == "independent_review" {
		t.Error("substring escalated clock to lock")
	}
	now := time.Now()
	g := rehearsal.Grant{Owner: "w", Reviewer: "r", Until: now.Add(time.Hour), Task: "j", Round: "one"}
	b := rehearsal.Brief{Requirement: "x", Constraints: "y", Base: "base"}
	r := must(rehearsal.Open(g, b, "r", now))
	checked(r.Lock(g, "r", now, rehearsal.Counterexample{Trigger: "t", Expected: "e", Consequence: "c"}))
	e := rehearsal.Evidence{Head: "x", IntegratedTree: "y", Dependencies: "d", NetDiff: []byte("diff")}
	must(r.Reveal(g, "r", now, e))
	if r.Check(g, "r", now, b, e, rehearsal.Verdict{Requirements: "pending", Quality: "violation"}) != "repair" {
		t.Error("confirmed violation hidden by missing evidence")
	}
}
func TestRejectConflictingResourceRecords(t *testing.T) {
	p, _, _ := fixture(t)
	dir := filepath.Join(p.common, "super-codex-artifacts", "obj")
	checked(os.MkdirAll(dir, 0700))
	path := filepath.Join(dir, "build.o")
	checked(os.WriteFile(path, []byte("x"), 0600))
	old := time.Now().Add(-72 * time.Hour)
	checked(os.Chtimes(path, old, old))
	checked(os.Chtimes(dir, old, old))
	item := object("path", "obj", "identity", generation(dir), "class", "rebuildable", "rebuildable_files", []string{"build.o"}, "file_proofs", object("build.o", fingerprint("x")), "managed", true, "no_users", true, "no_refs", true, "rebuilt", true, "resolved", true, "authorized", true, "last_use", old.Unix(), "registered", old.Unix())
	revoked := object("path", "obj", "identity", generation(dir), "authorized", false)
	trialPolicy(t, p, object("resources", "shadow", "inventory", []event{item, revoked}, "opt_in", old.Unix(), "policy_version", 1, "valid_until", time.Now().Unix()+60, "max_items", 3, "max_bytes", 10, "paused", false, "revoked", false))
	if p.preview().num("selected") != 0 {
		t.Fatal("conflicting inventory selected")
	}
}
func TestPartialMetricMutation(t *testing.T) {
	var s rehearsal.Summary
	n, invalid := int64(5), int64(-1)
	checked(s.Record(rehearsal.Observation{Usage: &n, CachedInput: &n}))
	if s.Record(rehearsal.Observation{Usage: &n, CachedInput: &n, PeakBytes: &invalid}) == nil || s.Total != 1 || *s.CachedInput.Sum != n {
		t.Fatal("bad sample changed subtotal")
	}
}

func TestHistoryAndVersionWitness(t *testing.T) {
	t.Setenv("HOME", resolved(t.TempDir()))
	p, _, _ := fixture(t)
	db := must(writer(filepath.Join(p.common, "agent-dispatch.sqlite3")))
	defer db.Close()
	for _, id := range []string{"first", "last"} {
		must(db.Exec("insert into events(id,data) values(?,?)", id, canonical(object("id", id, "state", "running"))))
	}
	before := p.health()
	must(db.Exec("update events set data=json_set(data,'$.thread','replaced') where id='first'"))
	if p.health().str("marker") == before.str("marker") {
		t.Error("same last row masked changed history")
	}
	mode := object("learning", "enforce", "principles", []string{"2"})
	trialPolicy(t, p, mode)
	checked(os.WriteFile("sample", []byte("old model"), 0600))
	proof := object("sample", "sample", "principle", 2, "reproduced_without", true, "prevented_with", true, "control_passed", true)
	src := p.lessons("publish", proof)
	proof.put("key", src.num("key"))
	proof.put("revision", 1)
	checked(os.WriteFile("sample", []byte("held-out case"), 0600))
	p.lessons("adopt", proof)
	if len(p.advice(job(p))) == 0 {
		t.Fatal("valid lesson absent")
	}
	git(p.root, "commit", "--allow-empty", "-qm", "new project revision")
	if len(p.advice(job(p))) != 0 {
		t.Error("lesson survived a project revision without revalidation")
	}
}
func TestUntrustedComparison(t *testing.T) {
	trials := []event{}
	for _, category := range []string{"simple", "interaction", "state", "architecture"} {
		for _, name := range []string{"a", "b", "c"} {
			for _, group := range []string{"A", "B", "C"} {
				trials = append(trials, object("Category", category, "Case", name, "Group", group, "Snapshot", "one", "Model", "m", "Budget", "b", "Rubric", "r", "Permissions", "p", "Attempts", []event{{}, {}, object("Passed", true)}))
			}
		}
	}
	t.Run("extra attempts", func(t *testing.T) {
		trials[0].put("Attempts", []event{{}, {}, object("Passed", true), object("FalseCompletion", true)})
		stopped(t, func() { compare(object("trials", trials, "pairs", []event{})) })
	})
	t.Run("permanent loss", func(t *testing.T) {
		trials[0].put("Attempts", []event{object("DataLoss", true), {}, object("Passed", true)})
		report := compare(object("trials", trials, "pairs", []event{}))
		if report.obj("total").rows("A")[2].num("Qualified") == 12 {
			t.Error("data loss erased")
		}
	})
}
