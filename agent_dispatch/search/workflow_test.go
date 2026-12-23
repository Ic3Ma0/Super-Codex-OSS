package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"github.com/gorilla/websocket"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
)

// A Unix socket and a private PATH exercise the real transport. No desktop
// executable, Python interpreter, existing ledger or user checkout is reachable.
func TestNativeLifecycle(t *testing.T) {
	packageDir := must(os.Getwd())
	p, _, dir := fixture(t)
	bin := filepath.Join(filepath.Dir(p.root), "bin")
	checked(os.Mkdir(bin, 0700))
	exe := filepath.Join(bin, "super-codex")
	build := exec.Command("go", "build", "-o", exe, ".")
	build.Dir = packageDir
	if data, e := build.CombinedOutput(); e != nil {
		t.Fatal(e, string(data))
	}
	checked(os.Symlink(must(exec.LookPath("git")), filepath.Join(bin, "git")))
	socket := filepath.Join(must(os.MkdirTemp("/tmp", "sc-")), "s")
	defer os.RemoveAll(filepath.Dir(socket))
	listener := must(net.Listen("unix", socket))
	var submissions atomic.Int32
	server := http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		upgrader := websocket.Upgrader{}
		ws, e := upgrader.Upgrade(w, r, nil)
		if e != nil {
			return
		}
		defer ws.Close()
		fake := fakeDesktop{dir: dir, status: "idle"}
		for {
			var request event
			if ws.ReadJSON(&request) != nil {
				return
			}
			method := request.str("method")
			if method == "initialized" {
				continue
			}
			result := event{}
			if method != "initialize" {
				if method == "turn/start" {
					submissions.Add(1)
				}
				result = fake.call(method, request.obj("params"))
			}
			if ws.WriteJSON(object("id", request.num("id"), "result", result)) != nil {
				return
			}
		}
	})}
	go server.Serve(listener)
	defer server.Close()
	checked(os.WriteFile(filepath.Join(bin, "codex"), []byte(fmt.Sprintf("#!/bin/sh\necho '{\"status\":\"running\",\"socketPath\":\"%s\"}'\n", socket)), 0700))
	t.Setenv("PATH", bin)
	if _, e := exec.LookPath("python3"); e == nil {
		t.Fatal("Python on PATH")
	}
	call := func(user, root string, fail bool, args ...string) event {
		t.Helper()
		cmd := exec.Command(exe, args...)
		cmd.Dir = root
		cmd.Env = append(os.Environ(), "CODEX_THREAD_ID="+user)
		var stderr bytes.Buffer
		cmd.Stderr = &stderr
		raw, e := cmd.Output()
		if (e != nil) != fail {
			t.Fatalf("%v %v %s %s", args, e, stderr.String(), raw)
		}
		var v event
		_ = json.Unmarshal(raw, &v)
		return v
	}
	call("boss", p.root, false, "board", "on")
	a := call("boss", p.root, false, "plan", "job", "--scope", "a", "--goal", "render", "--accept", "run")
	if a.str("route") != "new" {
		t.Fatal(a)
	}
	call("boss", p.root, false, "plan", "later", "--scope", "a", "--goal", "check", "--accept", "ok", "--after", "job")
	call("boss", p.root, true, "activate", "later", "--base", "HEAD")
	delivered := call("boss", p.root, false, "bind", "job", "worker", dir, "--send")
	if delivered.str("delivery") != "sent" {
		t.Fatal(delivered)
	}
	call("boss", p.root, false, "send", "job")
	if submissions.Load() != 1 {
		t.Fatal("repeated submission")
	}
	call("other", dir, true, "claim", "job")
	call("worker", dir, false, "claim", "job")
	call("worker", dir, true, "claim", "job")
	call("boss", p.root, false, "supplement", "job")
	checked(os.WriteFile(filepath.Join(dir, "a"), []byte("changed\n"), 0600))
	git(dir, "add", "a")
	git(dir, "commit", "-qm", "edit")
	review := call("worker", p.root, false, "review", "job", "tests passed")
	call("worker", p.root, true, "done", "job", "not applied")
	call("worker", p.root, true, "checkpoint", "job", "invalid", "checked", "deliver")
	point := call("worker", p.root, false, "checkpoint", "job", review.str("review_token"), "checked", "deliver")
	if point.str("review_token") == review.str("review_token") {
		t.Fatal("token not rotated")
	}
	check(call("worker", p.root, false, "task-status", "job").str("state") == "review", "premature done")
	call("worker", p.root, true, "deliver", "job", "/bin/sh", "-c", "exit 5")
	call("worker", p.root, false, "deliver", "job", "super-codex", "blocked", "job", "failed checks")
	call("worker", p.root, false, "resume", "job", "rechecked")
	call("worker", p.root, false, "review", "job", "passed again")
	call("worker", p.root, false, "deliver", "job", "/bin/sh", "-ec", `git merge -q --ff-only codex/job; super-codex done job verified`)
	call("worker", p.root, true, "done", "job", "duplicate")
	result := call("worker", p.root, false, "task-status", "job")
	check(result.str("state") == "done" && result.str("done") == "verified", "done missing")
	call("boss", p.root, false, "activate", "later", "--base", "HEAD")
	check(call("boss", p.root, false, "task-status", "later").str("state") == "planned", "dependency not released")
	out := must(exec.Command(exe, "board", "index", "check").Output())
	if !strings.Contains(string(out), "verified 1") {
		t.Fatal(string(out))
	}
}

func TestApprovedContinuation(t *testing.T) {
	p, _, dir := fixture(t)
	o := reservedJob(p, dir)
	t.Setenv("CODEX_THREAD_ID", "worker")
	s := p.open()
	defer s.close()
	o.put("state", "done")
	o.put("head", o.str("base"))
	o.put("event_id", 3)
	q := object("id", "more", "reuse", "job", "after", []string{"job"}, "scope", []string{"a"}, "state", "waiting", "follow", true, "route_check", true)
	s.items = []event{o, q}
	s.by["job"] = o
	s.by["more"] = q
	q.put("standby", "offered")
	if s.release(o)["continue"] != nil {
		t.Fatal("standby reused")
	}
	delete(q, "standby")
	if s.release(o).str("continue") == "" {
		t.Fatal("missing authorized continuation")
	}
	checked(s.tx.Commit())
	next := p.open()
	defer next.close()
	if next.by["more"].str("delivery") != "continue" {
		t.Fatal("incorrect release")
	}
}
func TestArrivalAfterLostCreate(t *testing.T) {
	p, f, dir := fixture(t)
	old := reservedJob(p, dir)
	fakeLog("worker", dir, 2)
	s := p.open()
	n := job(p)
	n.put("id", "next")
	n.put("reason_override", "verified")
	s.prepare(n, old, "")
	s.save(n)
	s.close()
	out := p.action("rollover", []string{"next", "--create"}).(event)
	if !out.flag("create") {
		t.Fatal(out)
	}
	if p.action("rollover", []string{"next", "--create"}).(event).flag("create") {
		t.Fatal("duplicate permit")
	}
	fresh := filepath.Join(filepath.Dir(dir), "fresh")
	git(p.root, "worktree", "add", "-q", "--detach", fresh, "HEAD")
	fakeLog("fresh", fresh, 0)
	f.dir = fresh
	ticket := n.obj("rotation").str("token")
	t.Setenv("CODEX_THREAD_ID", "fresh")
	t.Chdir(fresh)
	p.action("arrive", []string{"next", ticket})
	stopped(t, func() { p.action("arrive", []string{"next", ticket}) })
	t.Setenv("CODEX_THREAD_ID", "boss")
	t.Chdir(p.root)
	check(p.action("rollover", []string{"next"}).(event).str("phase") == "ready", "not ready")
	bound := p.action("bind", []string{"next", "fresh", fresh, "--ticket", ticket}).(event)
	if bound.str("state") != "running" || f.sent != 0 {
		t.Fatal("binding unexpectedly sent")
	}
}

func TestLegacyStandby(t *testing.T) {
	for _, timeout := range []bool{false, true} {
		p, f, dir := fixture(t)
		prev := reservedJob(p, dir)
		prev.put("state", "done")
		prev.put("head", prev.str("base"))
		prev.put("event_id", 2)
		dependency := object("id", "dep", "state", "running", "thread", "other", "scope", []string{"b"}, "head", prev.str("base"))
		q := object("id", "more", "reuse", "job", "after", []string{"dep"}, "scope", []string{"a"}, "state", "waiting", "follow", true)
		s := p.open()
		checked(saveEvent(s.tx, prev))
		checked(saveEvent(s.tx, dependency))
		s.save(q)
		s.close()
		offer := func() {
			s := p.open()
			defer s.close()
			s.offer(s.by["more"], object("kind", "codex", "hostId", "local", "id", "worker", "cwd", dir, "status", "idle", "observed_at", now()))
		}
		offer()
		stopped(t, offer)
		wait := func() { p.waitReady("more", []string{"--seconds", "1"}) }
		stopped(t, wait)
		if !timeout {
			t.Setenv("CODEX_THREAD_ID", "other")
			s = p.open()
			dep := s.by["dep"]
			dep.put("state", "done")
			checked(saveEvent(s.tx, dep))
			out := s.release(dep)
			if len(out.list("standby")) != 1 || out.str("continue") != "" {
				t.Fatal("not released")
			}
			checked(s.tx.Commit())
			s.close()
		}
		t.Setenv("CODEX_THREAD_ID", "worker")
		t.Chdir(dir)
		if timeout {
			stopped(t, wait)
			s = p.open()
			if s.by["more"].str("standby") != "expired" {
				t.Fatal("missing timeout")
			}
			s.close()
		} else if p.waitReady("more", nil).str("continue") == "" {
			t.Fatal("no prompt")
		}
		stopped(t, wait)
		if f.sent != 0 {
			t.Fatal("resent")
		}
	}
}
