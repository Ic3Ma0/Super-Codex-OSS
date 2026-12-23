package main

import (
	"os"
	"path/filepath"
	"testing"
	"time"

	"local/super-codex/boardsearch/rehearsal"
)

func TestProtectedObjectsAndAdmission(t *testing.T) {
	t.Setenv("HOME", resolved(t.TempDir()))
	p, _, dir := fixture(t)
	reservedJob(p, dir)
	t.Setenv("CODEX_THREAD_ID", "worker")
	now := time.Now()
	old := now.Add(-72 * time.Hour)
	cache := filepath.Join(p.common, "super-codex-artifacts", "sample")
	checked(os.MkdirAll(cache, 0700))
	checked(os.WriteFile(filepath.Join(cache, "build.o"), []byte("a"), 0600))
	checked(os.Chtimes(filepath.Join(cache, "build.o"), old, old))
	checked(os.Chtimes(cache, old, old))
	item := object("path", "sample", "identity", generation(cache), "class", "rebuildable", "rebuildable_files", []string{"build.o"}, "file_proofs", object("build.o", fingerprint("a")), "managed", true, "no_users", true, "no_refs", true, "rebuilt", true, "resolved", true, "authorized", true, "last_use", old.Unix(), "registered", old.Unix())
	policy := object("resources", "enforce", "device", "test", "reserve_bytes", 1, "peak_bytes", 1, "inventory", []event{item}, "opt_in", old.Unix(), "policy_version", 1, "valid_until", now.Unix()+300, "max_items", 1, "max_bytes", 10, "paused", false, "revoked", false)
	trialPolicy(t, p, policy)
	if p.preview().num("selected") != 1 {
		t.Fatal("missed cache")
	}
	for _, key := range []string{"paused", "revoked"} {
		for _, flag := range []any{nil, true, "false"} {
			policy.put(key, flag)
			trialPolicy(t, p, policy)
			if p.preview().num("selected") != 0 {
				t.Fatal("missing or unsafe flag", key, flag)
			}
		}
		policy.put(key, false)
	}
	trialPolicy(t, p, policy)
	for _, name := range []string{"private.apk", "secret.keystore", ".git"} {
		path := filepath.Join(cache, name)
		checked(os.WriteFile(path, []byte("protect"), 0600))
		if p.preview().num("selected") != 0 {
			t.Fatal(name)
		}
		checked(os.Remove(path))
	}
	checked(os.Rename(cache, cache+"-old"))
	checked(os.Symlink(cache+"-old", cache))
	if p.preview().num("selected") != 0 {
		t.Fatal("path substitution")
	}
	checked(os.Remove(cache))
	if p.preview().num("released_bytes") != 0 {
		t.Fatal("missing directory")
	}
	if p.shadowAdmission("job").str("decision") != "verify" {
		t.Fatal("missing ledger")
	}
	r, free, pressure := p.reservation("job", policy)
	if r.Holder.PID != os.Getpid() || r.Holder.Started <= 0 || r.Holder.Group <= 0 {
		t.Fatal("process metadata")
	}
	if !pressure && free > 16*rehearsal.GiB {
		release := p.admit("job")
		if p.shadowAdmission("job").str("decision") != "wait" {
			t.Fatal("missed live lease")
		}
		stopped(t, func() { p.admit("job") })
		release()
		if p.shadowAdmission("job").str("decision") != "would_reserve" {
			t.Fatal("shadow changed registry")
		}
		p.admit("job")()
	}
}

func TestRegistryIdentity(t *testing.T) {
	home := resolved(t.TempDir())
	t.Setenv("HOME", home)
	path := privateStore("reservations", true)
	checked(os.Rename(path, filepath.Join(home, "previous")))
	stopped(t, func() { privateStore("reservations", true) })
	if !available(path) {
		t.Fatal("replaced lost history")
	}
	checked(os.WriteFile(path, nil, 0600))
	stopped(t, func() { privateStore("reservations", true) })
}
