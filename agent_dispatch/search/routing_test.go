package main

import (
	"database/sql"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"
)

type fakeDesktop struct {
	dir, status string
	sent        int
	lost        bool
	during      func()
	origin      string
	reply       event
}

func (f *fakeDesktop) close() {}
func (f *fakeDesktop) call(method string, in event) event {
	st := object("type", f.status, "activeFlags", []string{})
	switch method {
	case "thread/read":
		return object("thread", object("status", st, "id", in.str("threadId"), "cwd", f.dir, "ephemeral", false, "canAcceptDirectInput", true, "originator", "Codex Desktop", "createdAt", time.Now().Unix()+1, "forkedFromId", f.origin))
	case "thread/list":
		if in["includedThreadIds"] == nil {
			return object("data", []event{})
		}
		return object("data", []event{object("id", in.list("includedThreadIds")[0], "status", st)})
	case "thread/turns/list":
		return object("data", []event{object("id", "prior", "status", "completed")})
	case "thread/queue/list":
		return object("data", []event{})
	case "turn/start":
		f.sent++
		if f.during != nil {
			f.during()
		}
		if f.lost {
			panic("lost")
		}
		if f.reply != nil {
			return f.reply
		}
		return object("turn", object("id", "next", "status", "inProgress"))
	}
	panic(method)
}
func fixture(t *testing.T) (repository, *fakeDesktop, string) {
	base := resolved(t.TempDir())
	dir := filepath.Join(base, "worker")
	root := filepath.Join(base, "main")
	checked(os.Mkdir(root, 0700))
	t.Chdir(root)
	t.Setenv("CODEX_THREAD_ID", "boss")
	t.Setenv("CODEX_HOME", base)
	for _, k := range []string{"GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "AGENT_DELIVERY_TASK", "AGENT_DELIVERY_FD"} {
		if _, ok := os.LookupEnv(k); ok {
			t.Setenv(k, "")
			os.Unsetenv(k)
		}
	}
	git(root, "init", "-q")
	git(root, "config", "user.email", "test@invalid")
	git(root, "config", "user.name", "Test")
	checked(os.WriteFile("a", []byte("base\n"), 0600))
	git(root, "add", "a")
	git(root, "commit", "-qm", "base")
	git(root, "worktree", "add", "-q", "-b", "codex/job", dir)
	f := &fakeDesktop{dir: dir, status: "idle"}
	p := repository{root, filepath.Join(root, ".git"), "agent", func() channel { return f }}
	db := must(sql.Open("sqlite", filepath.Join(p.common, "agent-dispatch.sqlite3")))
	defer db.Close()
	_, e := db.Exec(`create table coordinator(id integer primary key,data text);insert into coordinator values(1,'{"current":"boss","retired":[],"pending":null}');create table events(id text,data text,at text default current_timestamp)`)
	checked(e)
	checked(os.Mkdir(filepath.Join(base, "sessions"), 0700))
	fakeLog("worker", dir, 0)
	return p, f, dir
}
func fakeLog(id, dir string, count int) {
	data := fmt.Sprintf(`{"type":"session_meta","payload":{"id":"%s","cwd":"%s","originator":"Codex Desktop"}}`, id, dir) + "\n"
	for i := 0; i < count; i++ {
		data += `{"type":"compacted","payload":{}}` + "\n"
	}
	checked(os.WriteFile(filepath.Join(os.Getenv("CODEX_HOME"), "sessions", "rollout-1-"+id+".jsonl"), []byte(data), 0600))
}
func job(p repository) event {
	return object("id", "job", "state", "planned", "route", "new", "scope", []string{"a"}, "base", git(p.root, "rev-parse", "HEAD"), "goal", "test", "accept", "test")
}
func reservedJob(p repository, dir string) event {
	s := p.open()
	defer s.close()
	v := job(p)
	s.bind(v, "worker", dir, "")
	s.save(v)
	return v
}
func stopped(t *testing.T, fn func()) {
	t.Helper()
	defer func() {
		if recover() == nil {
			t.Fatal("expected stop")
		}
	}()
	fn()
}
func TestSendOnce(t *testing.T) {
	p, f, dir := fixture(t)
	reservedJob(p, dir)
	stopped(t, func() { p.sendBound("job", nil, "", "stale") })
	f.lost = true
	if p.send("job", nil, "").str("delivery") != "uncertain" || !p.send("job", nil, "").flag("skipped") || f.sent != 1 {
		t.Fatal(f.sent)
	}
}
func TestClaimPrecedesReply(t *testing.T) {
	p, f, dir := fixture(t)
	reservedJob(p, dir)
	f.during = func() { s := p.open(); defer s.close(); v := s.by["job"]; v.put("delivery", "claimed"); s.save(v) }
	if p.send("job", nil, "").str("delivery") != "claimed" {
		t.Fatal("lost claim")
	}
}
func TestReservation(t *testing.T) {
	p, f, dir := fixture(t)
	reservedJob(p, dir)
	f.status = "notLoaded"
	obs := object("kind", "codex", "hostId", "local", "id", "worker", "cwd", dir, "status", "idle", "observed_at", now())
	tok := p.send("job", obs, "").str("token")
	check(tok != "", "missing")
	p.send("job", obs, tok)
	stopped(t, func() { p.send("job", obs, tok) })
	if f.sent != 0 {
		t.Fatal("duplicate sender")
	}
	s := p.open()
	defer s.close()
	v := s.by["job"]
	changed, e := applyReceipt(s.tx, v, tok, []byte(`{"threadId":"worker","turnId":"ok"}`))
	if !changed || e != nil || v.str("delivery") != "sent" {
		t.Fatal(v)
	}
}
func TestRotation(t *testing.T) {
	p, _, dir := fixture(t)
	old := reservedJob(p, dir)
	for _, n := range []int{0, 1, 2, 3} {
		fakeLog("worker", dir, n)
		if countWorker(old) != n {
			t.Fatal(n)
		}
	}
	fakeLog("worker", p.root, 0)
	if countWorker(old) != -1 {
		t.Fatal("mismatch")
	}
	fakeLog("worker", dir, 2)
	s := p.open()
	v := job(p)
	v.put("id", "next")
	v.put("reason_override", "fixture owner")
	s.prepare(v, old, "")
	s.save(v)
	s.close()
	create := func() event {
		s := p.open()
		defer s.close()
		return s.rotation(s.by["next"], "rollover", []string{"--create"})
	}
	if !create().flag("create") || create().flag("create") {
		t.Fatal("duplicate bootstrap")
	}
}
func TestHandoff(t *testing.T) {
	p, f, _ := fixture(t)
	f.dir = p.root
	run := func(args ...string) event { s := p.open(); defer s.close(); return s.handoff(args) }
	if !run("reserve").flag("create") || run("reserve").flag("create") {
		t.Fatal("duplicate")
	}
	id := "00000000-0000-0000-0000-000000000001"
	run("offer", id)
	t.Setenv("CODEX_THREAD_ID", id)
	if run("accept").str("current") != id {
		t.Fatal(id)
	}
}
func TestProof(t *testing.T) {
	p, _, dir := fixture(t)
	old := reservedJob(p, dir)
	old.put("state", "done")
	old.put("head", old.str("base"))
	old.put("event_id", 1)
	s := p.open()
	s.save(old)
	s.close()
	checked(os.WriteFile("a", []byte("after\n"), 0600))
	s = p.open()
	defer s.close()
	stopped(t, func() { s.snapshot(old) })
	git(p.root, "add", "a")
	git(p.root, "commit", "-qm", "after")
	lock := p.lock("", false)
	defer lock.Close()
	s.sync(s.by["job"], []string{"a"}, "prior")
	checked(s.tx.Commit())
	if git(dir, "show", "HEAD:a") != "after" {
		t.Fatal("sync")
	}
	var v event
	checked(json.Unmarshal(must(json.Marshal(old)), &v))
}

func TestStaleObservation(t *testing.T) {
	p, f, dir := fixture(t)
	s := p.open()
	defer s.close()
	for _, age := range []float64{-5, 31} {
		s.observed = object("kind", "codex", "hostId", "local", "id", "worker", "cwd", dir, "status", "idle", "observed_at", now()-age)
		stopped(t, func() { s.bind(job(p), "worker", dir, "") })
	}
	if f.sent != 0 {
		t.Fatal("unexpected submission")
	}
}

func TestConflictingDirectReply(t *testing.T) {
	stopped(t, func() { desktopObject([]byte(`{"result":{"turn":{"id":"first","\u0069d":"second"}}}`)) })
	for _, reply := range []event{
		object("threadId", "wrong", "turn", object("id", "new", "status", "completed")),
		object("turnId", "wrong", "turn", object("id", "new", "status", "completed")),
		object("turn", object("id", "new", "status", "completed", "error", "unknown")),
	} {
		p, f, dir := fixture(t)
		reservedJob(p, dir)
		f.reply = reply
		if p.send("job", nil, "").str("delivery") != "uncertain" || !p.send("job", nil, "").flag("skipped") || f.sent != 1 {
			t.Fatal("conflict accepted or resent")
		}
	}
}

func TestVerifiedExtra(t *testing.T) {
	p, _, dir := fixture(t)
	old := reservedJob(p, dir)
	old.put("state", "done")
	old.put("head", old.str("base"))
	old.put("event_id", 1)
	s := p.open()
	s.save(old)
	s.close()
	checked(os.WriteFile(filepath.Join(dir, "a"), []byte("later\n"), 0600))
	git(dir, "commit", "-qam", "extra")
	s = p.open()
	defer s.close()
	stopped(t, func() { s.sync(s.by["job"], []string{"a"}, "prior") })
	checked(os.WriteFile("a", []byte("later\n"), 0600))
	got := s.sync(s.by["job"], []string{"a"}, "prior")
	if got.str("base") != git(dir, "rev-parse", "HEAD") || len(got.list("paths")) != 1 {
		t.Fatal("missing proof")
	}
}

func TestForkFailure(t *testing.T) {
	p, _, dir := fixture(t)
	reservedJob(p, dir)
	s := p.open()
	v := job(p)
	v.put("id", "peer")
	v.put("parallel", true)
	v.put("route", "fork")
	v.put("parent", "worker")
	v.put("parent_directory", dir)
	v.put("issued", time.Now().Unix())
	v.put("ticket", "old")
	v.put("related", "job")
	v.put("existing_trees", p.trees())
	s.save(v)
	s.close()
	args := []string{"peer", "old", "--failed"}
	stopped(t, func() { p.action("resolve-fork", args[:2]) })
	if p.action("resolve-fork", args).(event).str("route") != "rollover" {
		t.Fatal("no fallback")
	}
	stopped(t, func() { p.action("resolve-fork", args) })
	stopped(t, func() { p.action("bind", []string{"peer", "child", dir, "--ticket", "old"}) })
	for _, first := range []bool{true, false} {
		if p.action("rollover", []string{"peer", "--create"}).(event).flag("create") != first {
			t.Fatal("duplicate permit")
		}
	}
}
