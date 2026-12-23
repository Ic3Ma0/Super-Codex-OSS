package main

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestCommandSelection(t *testing.T) {
	for _, name := range []string{"plan", "activate", "bind", "prompt"} {
		if !routed([]string{name, "x"}) || !routed([]string{name, "--goal", "not --send"}) ||
			!routed([]string{name, "x", "--send"}) {
			t.Fatalf("incorrect --send selection for %s", name)
		}
	}
	for _, name := range []string{"send", "handoff", "route-status", "route-resume", "route-revoke", "route-check",
		"v2-status", "deliver", "done", "checkpoint", "blocked", "resume", "review", "claim", "cancel", "ack", "integration-apply", "rollover", "board"} {
		if !routed([]string{name}) || !routed([]string{"--prefix", "mobile", name}) {
			t.Fatalf("did not select %s", name)
		}
	}
	for _, name := range []string{"--help", "tasks", "list", "probe"} {
		if routed([]string{name, "plan", "--send"}) {
			t.Fatalf("unexpected selection for %s", name)
		}
	}
}

func TestExecAndRollback(t *testing.T) {
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	write := func(path, body string) string {
		t.Helper()
		if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(body), 0700); err != nil {
			t.Fatal(err)
		}
		return fmt.Sprintf("%x", sha256.Sum256([]byte(body)))
	}
	project := filepath.Join(root, "本地 app")
	native := filepath.Join(root, "legacy", "super-codex")
	entry := filepath.Join(root, "super-codex")
	hash := write(native, "#!/bin/sh\nprintf '%s\\n' native \"$MARK\" \"$@\"\nexit 17\n")
	flags := fmt.Sprintf("-X 'main.home=%s' -X 'main.original=%s' -X main.sha=%s", project, native, hash)
	build := exec.Command("go", "build", "-buildvcs=false", "-ldflags", flags, "-o", entry, "main.go")
	if out, err := build.CombinedOutput(); err != nil {
		t.Fatalf("build: %v %s", err, out)
	}
	check := func(code int, args ...string) {
		t.Helper()
		cmd := exec.Command(entry, args...)
		cmd.Dir = root
		cmd.Env = []string{"HOME=" + root, "MARK=original env", "PATH=/usr/bin:/bin"}
		out, err := cmd.CombinedOutput()
		if err == nil || cmd.ProcessState == nil || cmd.ProcessState.ExitCode() != code {
			t.Fatalf("%v got %v %s, want exit %d", args, err, out, code)
		}
		if code == 1 {
			if !strings.HasPrefix(string(out), "super-codex:") {
				t.Fatalf("unexpected refusal %s", out)
			}
			return
		}
		target := "native"
		if code == 19 {
			target = "python"
			if args[0] == "core" {
				args = args[1:]
			}
		}
		if want := target + "\noriginal env\n" + strings.Join(args, "\n") + "\n"; string(out) != want {
			t.Fatalf("got %q want %q", out, want)
		}
	}
	cmd := []string{"core", "--prefix", "mobile", "plan", "t", "--goal", "保留 空格", "--send"}
	check(17, cmd...)
	sources := map[string]string{}
	script := "import os,sys\nassert sys.dont_write_bytecode\nprint('python',os.environ['MARK'],*sys.argv[1:],sep='\\n')\nsys.exit(19)\n"
	for name, body := range map[string]string{
		"dispatch.py": script, "agent_dispatch/cli.py": "# fixture",
		"agent_dispatch/__init__.py": "", "agent_dispatch/route_store.py": "# store",
	} {
		sources[name] = write(filepath.Join(project, name), body)
	}
	activate := func() string {
		t.Helper()
		raw, err := json.Marshal(map[string]any{"sources": sources, "version": 1})
		if err != nil {
			t.Fatal(err)
		}
		return string(raw)
	}
	active := filepath.Join(project, ".git", "smart-routing", "active.json")
	valid := activate()
	write(active, valid)
	check(19, cmd...)
	check(19, "send", "t")
	check(19, "route-status", "t")
	check(19, "review", "t", "proof")
	check(19, "core", "--prefix", "mobile", "claim", "t")
	check(19, "plan", "t")
	check(17, "core", "--prefix", "agent", "tasks")
	for _, invalid := range []string{"{", "{}", valid + "{}", "{\"sources\":{}," + valid[1:]} {
		write(active, invalid)
		check(1, "send", "t")
		check(17, "tasks")
	}
	sources["../outside"] = write(filepath.Join(root, "outside"), "outside")
	write(active, activate())
	check(1, "send", "t")
	delete(sources, "../outside")
	delete(sources, "agent_dispatch/route_store.py")
	write(active, activate())
	check(1, "send", "t")
	write(active, valid)
	write(filepath.Join(project, "agent_dispatch", "route_store.py"), "# changed")
	check(1, "send", "t")
	if err := os.Rename(active, active+".saved"); err != nil {
		t.Fatal(err)
	}
	check(17, cmd...)
	if err := os.Symlink(active+".missing", active); err != nil {
		t.Fatal(err)
	}
	check(1, "route-check")
	// An enrolled writer remains bound to one verified source even when
	// smart routing is withdrawn, independent of the legacy fallback.
	if err := os.Rename(active, active+".broken"); err != nil {
		t.Fatal(err)
	}
	write(filepath.Join(project, "agent_dispatch", "route_store.py"), "# store")
	manifest := filepath.Join(project, ".git", "writer-releases", "manifest.json")
	pinned := write(manifest, valid)
	build = exec.Command("go", "build", "-buildvcs=false", "-ldflags", flags+" -X main.writer="+pinned, "-o", entry, "main.go")
	if out, err := build.CombinedOutput(); err != nil {
		t.Fatalf("build writer: %v %s", err, out)
	}
	check(19, "review", "t", "proof")
	check(19, "core", "--prefix", "mobile", "ack", "t")
	check(19, "tasks")
	write(manifest, valid+" ")
	check(1, "review", "t", "proof")
	if err := os.Rename(manifest, manifest+".saved"); err != nil {
		t.Fatal(err)
	}
	check(1, "claim", "t")
	write(native, "#!/bin/sh\nexit 0\n")
	check(1, "tasks")
}
