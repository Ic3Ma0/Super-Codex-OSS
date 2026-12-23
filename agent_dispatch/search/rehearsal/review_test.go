package rehearsal

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestBlindReviewAcrossThreeCommits(t *testing.T) {
	now := time.Unix(100, 0)
	g := Grant{"author", "reader", "demo", "1", now.Add(time.Hour), false}
	dir := t.TempDir()
	git := func(args ...string) string {
		cmd := exec.Command("git", args...)
		cmd.Dir = dir
		cmd.Env = append(os.Environ(), "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_NOSYSTEM=1")
		out, err := cmd.CombinedOutput()
		if err != nil {
			t.Fatal(string(out), err)
		}
		return strings.TrimSpace(string(out))
	}
	git("init", "-q")
	commit := func(file, text string) {
		if err := os.WriteFile(filepath.Join(dir, file), []byte(text+"\n"), 0600); err != nil {
			t.Fatal(err)
		}
		git("add", file)
		git("-c", "user.name=demo", "-c", "user.email=test@invalid", "commit", "-qm", "AUTHOR_EXPLANATION")
	}
	commit("resume.dart", "return sameDay;")
	base := git("rev-parse", "HEAD")
	commit("resume.dart", "return true; // PATCH_ONLY")
	commit("notice.swift", "preview")
	commit("ui.kt", "preview")
	b := Brief{"do not reopen yesterday's ended session", "preserve ongoing reading session", base}
	if _, err := Open(g, b, g.Owner, now); err == nil {
		t.Fatal("self review")
	}
	r, err := Open(g, b, g.Reviewer, now)
	if err != nil {
		t.Fatal(err)
	}
	raw, _ := json.Marshal(r.Brief())
	if strings.Contains(string(raw), "PATCH_ONLY") || strings.Contains(string(raw), "AUTHOR_EXPLANATION") {
		t.Fatal("leak")
	}
	e := Evidence{git("rev-parse", "HEAD"), "dependency", "tree", []byte(git("diff", base, "HEAD"))}
	if _, err = r.Reveal(g, g.Reviewer, now, e); err == nil {
		t.Fatal("early reveal")
	}
	if err = r.Lock(g, g.Reviewer, now, Counterexample{"leave then return tomorrow", "history only", "stale reading session"}); err != nil {
		t.Fatal(err)
	}
	data, err := r.Reveal(g, g.Reviewer, now, e)
	if err != nil || !strings.Contains(string(data), "PATCH_ONLY") || strings.Contains(git("diff", "HEAD~1", "HEAD"), "PATCH_ONLY") {
		t.Fatal("first commit omitted")
	}
	v := Verdict{"violation", "verified", "unknown"}
	if r.Check(g, g.Reviewer, now, b, e, v) != "repair" {
		t.Fatal("missed violation")
	}
	v = Verdict{"verified", "verified", "verified"}
	if r.Check(g, g.Reviewer, now, b, e, v) != "project_acceptance" {
		t.Fatal("invalid escalation")
	}
	for _, change := range []string{"actor", "expiry", "rotation", "revoke", "dependency", "content"} {
		grant, when, actor, work := g, now, g.Reviewer, e
		switch change {
		case "actor":
			actor = "fake"
		case "expiry":
			when = g.Until
		case "rotation":
			grant.Round = "2"
		case "revoke":
			grant.Revoked = true
		case "dependency":
			work.Dependencies = "new"
		case "content":
			work.NetDiff = []byte("changed")
		}
		if r.Check(grant, actor, when, b, work, v) != "pending" {
			t.Fatal(change)
		}
	}
}
func TestBoundedRisk(t *testing.T) {
	if (Risk{}).Next() != "project_acceptance" || (Risk{Data: true}).Next() != "independent_review" || (Risk{FailedRounds: 2}).Next() != "investigate" || (Risk{ProductChoice: true}).Next() != "decision" {
		t.Fatal("routing")
	}
}
