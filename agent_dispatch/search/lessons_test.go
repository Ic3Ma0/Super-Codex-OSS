package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestThreeProjectWithdrawal(t *testing.T) {
	home := resolved(t.TempDir())
	t.Setenv("HOME", home)
	mode := object("learning", "enforce", "principles", []string{"2"})
	inputs := object("sample", "sample", "principle", 2, "reproduced_without", true, "prevented_with", true, "control_passed", true)
	prepare := func(value string) repository {
		p, _, _ := fixture(t)
		trialPolicy(t, p, mode)
		checked(os.WriteFile("sample", []byte(value), 0600))
		return p
	}
	a := prepare("source")
	original := a.lessons("publish", inputs)
	inputs.put("key", original.num("key"))
	inputs.put("revision", 1)
	b := prepare("source")
	stopped(t, func() { b.lessons("adopt", inputs) })
	checked(os.WriteFile("sample", []byte("separate control"), 0600))
	b.lessons("adopt", inputs)
	derived := b.lessons("derive", inputs)
	c := prepare("unseen")
	inputs.put("key", derived.num("key"))
	c.lessons("adopt", inputs)
	if len(c.advice(job(c))) != 1 {
		t.Fatal("missing")
	}
	for _, state := range []string{"false_positive", "shown", "adopted", "corrected"} {
		c.lessons("feedback", object("key", derived.num("key"), "revision", 1, "outcome", state))
		if len(c.advice(job(c))) != 0 {
			t.Fatal("false positive reactivated by", state)
		}
	}
	stopped(t, func() { c.lessons("derive", inputs) })
	stopped(t, func() { c.lessons("adopt", inputs) })
	stopped(t, func() { c.lessons("feedback", object("key", original.num("key"), "revision", 1, "outcome", "shown")) })
	checked(os.WriteFile("sample", []byte("unseen and reverified"), 0600))
	c.lessons("adopt", inputs)
	if len(c.advice(job(c))) != 1 {
		t.Fatal("new local validation not applied")
	}
	checked(os.WriteFile("sample", []byte("changed"), 0600))
	if len(c.advice(job(c))) != 0 {
		t.Fatal("stale local evidence")
	}
	checked(os.WriteFile("sample", []byte("unseen and reverified"), 0600))
	t.Chdir(a.root)
	trialPolicy(t, a, mode)
	stopped(t, func() { a.lessons("withdraw", original) })
	t.Setenv("SUPER_CODEX_LESSON_CAPABILITY", original.str("withdraw_capability"))
	a.lessons("withdraw", original)
	t.Chdir(c.root)
	trialPolicy(t, c, mode)
	if len(c.advice(job(c))) != 0 {
		t.Fatal("withdrawn parent")
	}
	checked(os.Rename(privateStore("principles", false), filepath.Join(home, "offline")))
	if len(c.advice(job(c))) != 0 {
		t.Fatal("offline")
	}
	stopped(t, func() { privateStore("principles", true) })
}
