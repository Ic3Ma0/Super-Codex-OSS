package main

import (
	"database/sql"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func trialPolicy(t *testing.T, p repository, modes event) {
	t.Helper()
	core := fingerprint(string(must(os.ReadFile(must(os.Executable())))))
	pin := object("readonly", false, "release", object("prefix", p.prefix, "generation", generation(filepath.Join(p.common, p.prefix+"-dispatch.sqlite3")), "core", core), "routing", "enforce", "review", "enforce", "learning", "off", "resources", "off")
	for k, v := range modes {
		pin[k] = v
	}
	raw := canonical(pin)
	checked(os.WriteFile(filepath.Join(p.common, p.prefix+"-pilot.json"), []byte(raw), 0600))
	t.Setenv("SUPER_CODEX_PIN", fingerprint(raw))
}

func TestIndependentGate(t *testing.T) {
	p, _, dir := fixture(t)
	base := git(p.root, "rev-parse", "HEAD")
	for _, name := range []string{"a", "b", "c"} {
		checked(os.WriteFile(filepath.Join(dir, name), []byte(name+" PATCH_ONLY\n"), 0600))
		git(dir, "add", name)
		git(dir, "commit", "-qm", "private explanation")
	}
	task := object("id", "job", "state", "review", "base", base, "head", git(dir, "rev-parse", "HEAD"), "paths", []string{"a", "b", "c"}, "goal", "migrate storage", "accept", "preserve values\nretain new entries", "scope", []string{"a", "b", "c"}, "delivery", "claimed", "thread", "worker", "directory", dir, "dispatch_id", "one", "review", "AUTHOR_ONLY")
	task.put("local_review", binding(task))
	trialPolicy(t, p, nil)
	p.assess(task)
	if task.obj("assurance").str("next") != "independent_review" {
		t.Fatal("risk not routed")
	}
	db := must(sql.Open("sqlite", filepath.Join(p.common, "agent-dispatch.sqlite3")))
	defer db.Close()
	_, err := db.Exec("insert into events(id,data) values('job',?)", canonical(task))
	checked(err)
	act := func(step string, in event) event { return p.assurance(step, "job", in) }
	stopped(t, func() { p.integrationPrepare("job") })
	stopped(t, func() { act("grant", object("reviewer", "worker", "readonly_context", true)) })
	grant := act("grant", object("reviewer", "reviewer", "readonly_context", true))
	t.Setenv("CODEX_THREAD_ID", "reviewer")
	stopped(t, func() { act("brief", nil) })
	t.Setenv("SUPER_CODEX_REVIEW_CAPABILITY", grant.str("capability"))
	if strings.Contains(canonical(act("brief", nil)), "ONLY") {
		t.Fatal("leak")
	}
	stopped(t, func() { act("reveal", nil) })
	act("lock", object("trigger", "restart", "expected", "saved", "consequence", "loss"))
	diff := act("reveal", nil)
	if !strings.Contains(diff.str("diff"), "a PATCH_ONLY") {
		t.Fatal("omitted first commit")
	}
	claim := object("fingerprint", diff.str("fingerprint"), "requirements", "verified", "quality", "verified", "experience", "verified", "location", "a:1", "reproduce", "restart", "severity", "none", "verify", "fixture")
	t.Run("aggregate verdict misses second condition", func(t *testing.T) {
		stopped(t, func() { act("verdict", claim) })
	})
	claim.put("checks", []event{object("index", 1, "status", "verified", "evidence", "restart and verify values"), object("index", 2, "status", "verified", "evidence", "verify new entry after restart")})
	t.Run("inconsistent item proof", func(t *testing.T) {
		bad := claim.rows("checks")
		bad[1].put("status", "violation")
		claim.put("checks", bad)
		stopped(t, func() { act("verdict", claim) })
		bad[1].put("status", "verified")
		bad[1].put("index", 1)
		claim.put("checks", bad)
		stopped(t, func() { act("verdict", claim) })
		bad[1].put("index", 2)
		claim.put("checks", bad)
	})
	result := act("verdict", claim)
	if result.str("next") != "project_acceptance" {
		t.Fatal(result)
	}
	t.Setenv("CODEX_THREAD_ID", "boss")
	token := p.integrationPrepare("job").str("token")
	checked(os.WriteFile(filepath.Join(p.root, "dependency"), []byte("changed"), 0600))
	stopped(t, func() { p.integrationApply("job", token) })
	checked(os.Remove(filepath.Join(p.root, "dependency")))
	p.integrationApply("job", token)
	act("final", nil)
	act("revoke", nil)
	stopped(t, func() { act("final", nil) })
}

func TestCheckpointKeepsOnlySameReviewSubject(t *testing.T) {
	task := object("id", "job", "dispatch_id", "one", "review_revision", 7, "head", "a")
	initial := subject(task)
	task.put("review_id", 7)
	task.put("review_revision", 8)
	if subject(task) != initial {
		t.Fatal("checkpoint invalidates the underlying review")
	}
	delete(task, "review_id")
	if subject(task) == initial {
		t.Fatal("new review reused a stale receipt")
	}
}

func TestReassessAcceptAndNetBeforeDelivery(t *testing.T) {
	for _, tc := range []struct {
		label, accept, body string
		high                bool
	}{
		{"cosmetic", "check label", "title = \"Hi\"\n", false},
		{"sql", "check label", "db.execute(\"UPDATE preferences SET title = ?\")\n", true},
		{"accept", "verify database migration", "title = \"Hi\"\n", true},
		{"state", "check title", "saveUserState(value)\n", true},
		{"control", "verify", "if valid { return }\n", true},
	} {
		t.Run(tc.label, func(t *testing.T) {
			p, _, dir := fixture(t)
			base := git(p.root, "rev-parse", "HEAD")
			checked(os.WriteFile(filepath.Join(dir, "ui.py"), []byte(tc.body), 0600))
			git(dir, "add", "ui.py")
			git(dir, "commit", "-qm", "title")
			job := object("id", "job", "state", "review", "goal", "change title", "accept", tc.accept, "base", base, "head", git(dir, "rev-parse", "HEAD"), "scope", []string{"ui.py"}, "paths", []string{"ui.py"}, "directory", dir, "thread", "worker")
			trialPolicy(t, p, nil)
			p.assess(job)
			if (job.obj("assurance").str("next") == "independent_review") != tc.high {
				t.Errorf("wrong gate: %s", canonical(job.obj("assurance")))
			}
			s := p.open()
			defer s.close()
			delete(job, "assurance") // An older caller can lack the assessment snapshot.
			for _, final := range []bool{false, true} {
				if tc.high {
					stopped(t, func() { s.requireAssurance(job, final) })
				} else {
					s.requireAssurance(job, final)
				}
			}
		})
	}
}

func TestRestoredReviewRequiresClaim(t *testing.T) {
	p, _, dir := fixture(t)
	checked(os.WriteFile(filepath.Join(dir, "a"), []byte("new\n"), 0600))
	git(dir, "commit", "-qam", "edit")
	job := object("id", "job", "state", "review", "goal", "edit", "accept", "ok", "base", git(p.root, "rev-parse", "HEAD"), "head", git(dir, "rev-parse", "HEAD"), "paths", []string{"a"}, "scope", []string{"a"}, "directory", dir, "thread", "worker", "review", "checked")
	job.put("local_review", binding(job))
	s := p.open()
	defer s.close()
	s.verified(job)
	job.put("dispatch_id", "reservation")
	for _, phase := range []string{"pending", "prepared", "uncertain", "sending", "native", ""} {
		job.put("delivery", phase)
		t.Run("unclaimed_"+phase, func(t *testing.T) { stopped(t, func() { s.verified(job) }) })
	}
	job.put("delivery", "claimed")
	s.verified(job)
}
