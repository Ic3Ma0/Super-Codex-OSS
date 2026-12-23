package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestRecoveryAfterAppliedPrefix(t *testing.T) {
	p, _, dir := fixture(t)
	reservedJob(p, dir)
	t.Setenv("CODEX_THREAD_ID", "worker")
	s := p.open()
	task := s.by["job"]
	task.put("delivery", "claimed")
	s.save(task)
	s.close()
	review := func(value string) {
		checked(os.WriteFile(filepath.Join(dir, "a"), []byte(value), 0600))
		git(dir, "commit", "-qam", "revision")
		p.action("review", []string{"job", "tested"})
	}
	review("one\n")
	p.heal("job")
	s = p.open()
	task = s.by["job"]
	task.put("state", "running")
	s.save(task)
	s.close()
	review("two\n")
	s = p.open()
	d, b := p.delta(s.by["job"])
	s.close()
	check(d.Status == "partial" && d.Prefix != d.Base, "wrong prefix")
	lock := p.lock("", false)
	stopped(t, func() { p.heal("job") })
	lock.Close()
	t.Setenv("CODEX_THREAD_ID", "boss")
	stopped(t, func() { p.heal("job") })
	t.Setenv("CODEX_THREAD_ID", "worker")
	// A crash after the worktree write but before the proof transaction.
	checked(command(p.root, "", b, "apply", "-").Run())
	p.heal("job")
	count := func() int64 { s := p.open(); defer s.close(); return s.nextEvent() }
	before := count()
	p.heal("job")
	if before != count() || string(must(os.ReadFile("a"))) != "two\n" {
		t.Fatal("replayed delivery")
	}
	checked(os.Chmod("a", 0755))
	stopped(t, func() { p.action("done", []string{"job", "verified"}) })
}

func TestUnappliedReviewIsNotAPrefix(t *testing.T) {
	p, _, dir := fixture(t)
	reservedJob(p, dir)
	t.Setenv("CODEX_THREAD_ID", "worker")
	for _, value := range []string{"rejected", "corrected"} {
		s := p.open()
		task := s.by["job"]
		task.put("delivery", "claimed")
		task.put("state", "running")
		s.save(task)
		s.close()
		checked(os.WriteFile(filepath.Join(dir, "a"), []byte(value), 0600))
		git(dir, "commit", "-qam", value)
		p.action("review", []string{"job", "tested"})
	}
	s := p.open()
	defer s.close()
	d, _ := p.delta(s.by["job"])
	if d.Status != "pending" || d.Prefix != d.Base || d.Sources["a"] != d.Base {
		t.Fatal(d)
	}
	checked(os.WriteFile(filepath.Join(p.root, "a"), []byte("unrelated edit"), 0600))
	conflict, _ := p.delta(s.by["job"])
	if conflict.Status != "inspect" {
		t.Fatal("overlapping work", conflict)
	}
}
