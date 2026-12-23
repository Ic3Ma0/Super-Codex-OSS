package main

import (
	"bytes"
	"database/sql"

	"fmt"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
)

type repository struct {
	root, common, prefix string
	dial                 func() channel
}
type session struct {
	repository
	db        *sql.DB
	tx        *sql.Tx
	items     []event
	by        map[string]event
	auth      role
	observed  event
	operation *operation
}

func (p repository) env() string {
	if p.prefix == "mobile" {
		return "MOBILE"
	}
	return "AGENT"
}
func (p repository) open() *session {
	path := filepath.Join(p.common, p.prefix+"-dispatch.sqlite3")
	check(regular(path), "缺少台账")
	db := must(writer(path))
	db.SetMaxOpenConns(1)
	ok := false
	defer func() {
		if !ok {
			db.Close()
		}
	}()
	tx := must(db.Begin())
	defer func() {
		if !ok {
			tx.Rollback()
		}
	}()
	s := &session{db: db, repository: p, tx: tx, by: map[string]event{}}
	s.auth = must(control(tx))
	check(s.auth.Current != "", "未确认总指挥")
	s.items = must(latest(tx))
	for _, v := range s.items {
		s.by[v.str("id")] = v
	}
	ok = true
	return s
}
func (s *session) manager() {
	check(must(os.Getwd()) == s.root && actor() == s.auth.Current, "当前会话不是主目录总指挥")
	check(s.auth.Pending == nil, "交接中，暂停派单，勿重复创建")
}
func (s *session) target(w string) {
	check(w != "" && !strings.EqualFold(w, s.auth.Current) && !slices.Contains(s.auth.Retired, strings.ToLower(w)), "不能绑定总指挥")
}
func (s *session) owner(t event) {
	s.target(t.str("thread"))
	check(must(os.Getwd()) == s.root && actor() == t.str("thread"), "仅限绑定的执行会话")
}
func (p repository) lock(key string, nested bool) *os.File {
	path := filepath.Join(p.common, p.prefix+"-delivery.lock")
	f := must(os.OpenFile(path, os.O_CREATE|os.O_RDWR|syscall.O_NOFOLLOW, 0600))
	if nested && key != "" && os.Getenv(p.env()+"_DELIVERY_TASK") == key {
		fd := 0
		_, err := fmt.Sscan(os.Getenv(p.env()+"_DELIVERY_FD"), &fd)
		checked(err)
		held := os.NewFile(uintptr(must(syscall.Dup(fd))), path)
		check(os.SameFile(must(f.Stat()), must(held.Stat())), "交付锁不匹配")
		f.Close()
		f = held
	}
	if syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB) != nil {
		f.Close()
		check(false, "整合安装中，请等待锁释放后重新核对主目录")
	}
	return f
}
func command(dir, index string, in []byte, args ...string) *exec.Cmd {
	c := exec.Command("git", args...)
	c.Dir = dir
	c.Env = append(os.Environ(), "GIT_OPTIONAL_LOCKS=0")
	if index != "" {
		c.Env = append(c.Env, "GIT_INDEX_FILE="+index)
	}
	c.Stdin = bytes.NewReader(in)
	return c
}
func git(dir string, args ...string) string {
	return strings.TrimRight(string(must(command(dir, "", nil, args...).Output())), "\n")
}
func zlist(raw string) []string {
	if raw == "" {
		return []string{}
	}
	return strings.Split(strings.TrimSuffix(raw, "\x00"), "\x00")
}
func names(m words) []string {
	a := []string{}
	for k := range m {
		a = append(a, k)
	}
	slices.Sort(a)
	return a
}
func covered(path string, scope []string) bool {
	for _, s := range scope {
		if s == path || strings.HasPrefix(path, s+"/") {
			return true
		}
	}
	return false
}
func branch(t event) string {
	if b := t.str("branch"); b != "" {
		return b
	}
	return "codex/" + t.str("id")
}
func tip(t event) string {
	if h := t.str("sync_head"); h != "" {
		return h
	}
	return t.str("head")
}
func (p repository) trees() []string {
	roots := []string{}
	for _, s := range zlist(git(p.root, "worktree", "list", "--porcelain", "-z")) {
		if strings.HasPrefix(s, "worktree ") {
			roots = append(roots, s[9:])
		}
	}
	return roots
}
func (p repository) belongs(root string) {
	check(root != p.root && resolved(root) == root && regular(filepath.Join(root, ".git")) && slices.Contains(p.trees(), root) && git(root, "rev-parse", "--show-toplevel") == root && resolved(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")) == p.common, "工作树不属于此仓库")
}
func (p repository) inspect(t event, start bool) (string, []string) {
	root := t.str("directory")
	p.belongs(root)
	check(git(root, "status", "--porcelain", "--untracked-files=all") == "", "工作树仍有未提交改动")
	head, base := git(root, "rev-parse", "HEAD"), t.str("base")
	if len(t.list("scope")) > 0 {
		check(git(root, "branch", "--show-current") == branch(t), "分支不匹配")
		git(root, "merge-base", "--is-ancestor", base, head)
	} else {
		check(head == base, "只读基线发生变化")
	}
	if start {
		if rec := t.obj("recovered_work"); rec != nil && t.str("state") == "running" && t.str("delivery") != "claimed" {
			check(head == rec.str("head"), "已核实提交变化")
		} else {
			check(head == base, "起点与基线不一致")
		}
	}
	paths := zlist(git(root, "diff", "--no-renames", "--name-only", "-z", base, "--"))
	for _, name := range paths {
		check(covered(name, t.list("scope")), "超出任务范围 "+name)
	}
	git(root, "diff", "--check", base, "--")
	slices.Sort(paths)
	return head, paths
}
func fileAt(root, name string) string {
	path := filepath.Join(root, name)
	if _, err := os.Lstat(path); os.IsNotExist(err) {
		return ""
	}
	check(regular(path) && resolved(path) == path, "不可同步特殊文件 "+name)
	mode := "100644"
	if must(os.Stat(path)).Mode()&0100 != 0 {
		mode = "100755"
	}
	return mode + " " + git(root, "hash-object", "--no-filters", "--", name)
}
func versionAt(root, rev, name string) string {
	row := git(root, "--literal-pathspecs", "ls-tree", "-z", rev, "--", name)
	if row == "" {
		return ""
	}
	header, path, _ := strings.Cut(row, "\t")
	f := strings.Fields(header)
	check(path == name+"\x00" && len(f) == 3 && f[1] == "blob" && (f[0] == "100644" || f[0] == "100755"), "不可同步特殊文件 "+name)
	return f[0] + " " + f[2]
}
func (p repository) drift(dir string, scope []string) []string {
	different := words{}
	files := words{}
	for _, folder := range []string{dir, p.root} {
		for _, path := range zlist(git(folder, append([]string{"--literal-pathspecs", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--"}, scope...)...)) {
			files[path] = true
		}
	}
	for path := range files {
		if fileAt(dir, path) != fileAt(p.root, path) {
			different[path] = true
		}
	}
	return names(different)
}
func (p repository) stage(base string, entries map[string]string, msg string) string {
	if len(entries) == 0 {
		return base
	}
	dir := must(os.MkdirTemp("", "dispatch-index"))
	defer os.RemoveAll(dir)
	idx := filepath.Join(dir, "index")
	run := func(data []byte, args ...string) string {
		return strings.TrimSpace(string(must(command(p.root, idx, data, args...).Output())))
	}
	run(nil, "read-tree", base)
	var b bytes.Buffer
	for name, stamp := range entries {
		fmt.Fprintf(&b, "%s\t%s\x00", stamp, name)
	}
	run(b.Bytes(), "update-index", "-z", "--index-info")
	return run(nil, "commit-tree", run(nil, "write-tree"), "-p", base, "-m", msg)
}
func (s *session) inventory(t event) (string, map[string]string, int) {
	root := s.root
	main := git(root, "rev-parse", "HEAD")
	check(git(root, "ls-files", "-u") == "", "主目录存在冲突")
	dirty := words{}
	for _, name := range append(zlist(git(root, "diff", "--no-renames", "--name-only", "-z", "HEAD", "--")), zlist(git(root, "ls-files", "--others", "--exclude-standard", "-z"))...) {
		dirty[name] = true
	}
	versions := map[string]string{}
	order := map[string]int64{}
	for _, v := range s.items {
		if v.str("state") != "done" || v.num("event_id") == 0 {
			continue
		}
		for _, name := range v.list("paths") {
			if dirty[name] && 2*v.num("event_id") > order[name] {
				versions[name] = v.str("head")
				order[name] = 2 * v.num("event_id")
			}
		}
		sync := v.obj("sync_events")
		for name := range sync {
			if dirty[name] && 2*sync.num(name)+1 > order[name] {
				versions[name] = v.str("sync_head")
				order[name] = 2*sync.num(name) + 1
			}
		}
	}
	accepted := map[string]string{}
	for name := range dirty {
		if rev := versions[name]; rev != "" && regular(filepath.Join(root, name)) && resolved(filepath.Join(root, name)) == filepath.Join(root, name) {
			if value := fileAt(root, name); value == versionAt(root, rev, name) {
				accepted[name] = value
				continue
			}
		}
		check(!covered(name, t.list("scope")), "换班范围存在未核实改动 "+name)
	}
	return main, accepted, len(dirty) - len(accepted)
}
func (s *session) snapshot(t event) (string, string, int, int) {
	main, files, excluded := s.inventory(t)
	base := s.stage(main, files, "Verified worker baseline for "+t.str("id"))
	again, verified, count := s.inventory(t)
	check(main == again && maps.Equal(verified, files) && excluded == count, "主目录变化")
	return base, main, len(files), excluded
}
func (s *session) verifyRotation(t event) {
	if failure := t.obj("fork_failure"); failure != nil {
		parent := s.by[failure.str("source")].str("thread")
		check(parent != "" && len(s.inspectChildren(nil, parent, failure.num("issued"))) == 0, "原分叉出现迟到子会话，暂停")
	}
	r := t.obj("rotation")
	if r == nil {
		return
	}
	main, files, _ := s.inventory(t)
	check(main == r.str("main"), "换班后主线变化")
	diff := zlist(git(s.root, "diff", "--name-only", "--no-renames", "-z", main, t.str("base"), "--"))
	check(len(diff) == len(files), "换班内容变化")
	for _, path := range diff {
		check(files[path] != "" && versionAt(s.root, t.str("base"), path) == files[path], "换班版本变化")
	}
}
func patch(p repository, t event) []byte {
	return must(command(p.root, "", nil, "diff", "--binary", "--no-renames", t.str("base"), t.str("head"), "--").Output())
}
func (p repository) integrated(t event) string {
	if len(t.list("scope")) == 0 {
		return "readonly"
	}
	if t["integration_proof"] != nil {
		d, _ := p.delta(t)
		return d.Status
	}
	data := patch(p, t)
	if command(p.root, "", data, "apply", "--check", "--reverse", "-").Run() == nil {
		return "integrated"
	}
	if command(p.root, "", data, "apply", "--check", "-").Run() == nil {
		return "pending"
	}
	d, _ := p.delta(t)
	return d.Status
}
func (p repository) includes(dep event, base string) bool {
	if command(p.root, "", nil, "merge-base", "--is-ancestor", dep.str("head"), base).Run() == nil {
		return true
	}
	if len(dep.list("paths")) == 0 {
		return false
	}
	dir := must(os.MkdirTemp("", "dispatch-check"))
	defer os.RemoveAll(dir)
	idx := filepath.Join(dir, "index")
	checked(command(p.root, idx, nil, "read-tree", base).Run())
	return command(p.root, idx, patch(p, dep), "apply", "--cached", "--reverse", "--check", "-").Run() == nil
}
func (s *session) sync(t event, scope []string, turn string) event {
	proof := s.syncProof(t, scope, turn)
	if len(proof.list("paths")) > 0 {
		checked(saveEvent(s.tx, t))
	}
	return proof
}

// Keep the proof in memory until all desktop reads for this operation finish.
// The caller persists it in the same transaction as the binding or standalone sync.
func (s *session) syncProof(t event, scope []string, turn string) event {
	key := t.str("id")
	dir := t.str("directory")
	base := tip(t)
	check(t.str("state") == "done" && len(t.list("scope")) > 0, "需要已验收写任务")
	s.target(t.str("thread"))
	s.belongs(dir)
	var last string
	for _, o := range s.items {
		if o.str("state") == "cancel" {
			continue
		}
		if o.str("thread") == t.str("thread") || o.str("directory") == dir || s.by[o.str("reuse")].str("thread") == t.str("thread") && o.str("state") != "done" {
			check(o.str("state") == "done" && o.str("directory") == dir && o.str("thread") == t.str("thread") && branch(o) == branch(t), "工作树归属不唯一或占用")
			last = o.str("id")
		}
	}
	check(last == key, "请指定最新验收任务")
	previous := base
	extra := []string{}
	if head := git(dir, "rev-parse", "HEAD"); head != base {
		extra = s.extra(t, base, head, turn)
		scope = append(slices.Clone(scope), extra...)
		base = head
	}
	start := maps.Clone(t)
	start.put("base", base)
	s.inspect(start, true)
	main := git(s.root, "rev-parse", "HEAD")
	fork := git(s.root, "merge-base", base, main)
	changed := s.drift(dir, scope)
	if len(changed) == 0 && len(extra) == 0 {
		return object("id", key, "paths", changed, "base", base)
	}
	entries := map[string]string{}
	for _, name := range changed {
		check(git(s.root, "--literal-pathspecs", "ls-files", "-u", "--", name) == "", "主目录存在冲突")
		want := fileAt(s.root, name)
		check(want != "", "不自动删除")
		cur := versionAt(s.root, base, name)
		check(cur == fileAt(dir, name), "实物不符")
		if cur != versionAt(s.root, fork, name) || want != versionAt(s.root, main, name) {
			since := max(t.num("event_id"), t.obj("sync_events").num(name))
			for _, o := range s.items {
				if o.str("state") == "done" && o.num("event_id") > since && slices.Contains(o.list("paths"), name) {
					check(cur == versionAt(s.root, o.str("base"), name), "版本链断裂")
					cur = versionAt(s.root, o.str("head"), name)
				}
			}
			check(cur == want, "缺少验收证据")
		}
		entries[name] = want
	}
	head := base
	if len(changed) > 0 {
		head = s.stage(base, entries, "Verified scope sync for "+key)
	}
	status := s.desktopPreflight(t)
	check(status.idle && status.turn == turn && main == git(s.root, "rev-parse", "HEAD") && slices.Equal(changed, s.drift(dir, scope)), "桌面或版本变化")
	s.inspect(start, true)
	for path, value := range entries {
		check(fileAt(s.root, path) == value && versionAt(s.root, head, path) == value, "版本变化")
	}
	if head != base {
		git(s.root, "update-ref", "refs/agent-sync/"+key+"/"+base+"/"+head, head)
		git(dir, "merge", "--ff-only", "--no-overwrite-ignore", "--quiet", head)
	}
	start.put("base", head)
	s.inspect(start, true)
	check(len(s.drift(dir, scope)) == 0, "同步后变化")
	changed = append(changed, extra...)
	var through int64
	checked(s.tx.QueryRow("select max(rowid) from events").Scan(&through))
	ev := t.obj("sync_events")
	if ev == nil {
		ev = event{}
	}
	for _, path := range changed {
		ev.put(path, through)
	}
	t.put("sync_events", ev)
	t.put("sync_head", head)
	t.put("last_sync", object("previous", previous, "start", base, "main", main, "paths", changed, "through", through))
	return object("id", key, "base", head, "paths", changed)
}

// A clean linear continuation can be adopted without rewriting either tree.
// Cancelled bindings require the separate successor-chain proof.
func (s *session) extra(t event, base, head, turn string) []string {
	dir := t.str("directory")
	for _, o := range s.items {
		if o.str("state") == "cancel" && o.str("directory") == dir && o.str("base") == base {
			panic("取消历史需先核对接替版本链")
		}
	}
	names := s.linearChanges(t, base, head)
	start := maps.Clone(t)
	start.put("base", head)
	s.inspect(start, true)
	state := s.desktopPreflight(t)
	check(state.idle && state.turn == turn, "同步前会话变化")
	paths := []string{}
	for n := range names {
		want := versionAt(s.root, head, n)
		check(git(s.root, "--literal-pathspecs", "ls-files", "-u", "--", n) == "" && fileAt(dir, n) == want && fileAt(s.root, n) == want, "额外提交缺少实物证据")
		paths = append(paths, n)
	}
	slices.Sort(paths)
	s.inspect(start, true)
	for _, rev := range []string{base, head} {
		ref := "refs/agent-recovery/" + t.str("id") + "/" + rev
		if git(s.root, "for-each-ref", "--format=%(objectname)", ref) != rev {
			git(s.root, "update-ref", ref, rev, "")
		}
	}
	return paths
}

func (s *session) linearChanges(t event, base, head string) map[string]bool {
	git(s.root, "merge-base", "--is-ancestor", base, head)
	parent := base
	names := map[string]bool{}
	for _, line := range strings.Split(git(s.root, "rev-list", "--reverse", "--parents", base+".."+head), "\n") {
		parts := strings.Fields(line)
		check(len(parts) == 2 && parts[1] == parent, "工作树不是连续快进")
		paths := zlist(git(s.root, "diff", "--no-renames", "--name-only", "-z", parent, parts[0], "--"))
		check(len(paths) > 0, "空提交来源不明")
		for _, n := range paths {
			check(covered(n, t.list("scope")) && versionAt(s.root, parts[0], n) != "", "超范围或删除")
			versionAt(s.root, parent, n)
			names[n] = true
		}
		parent = parts[0]
	}
	return names
}

// pauseWriter is only for preflight reads before any row has been changed.
// The same SQLite connection observes commits by other processes through
// data_version. Never resume an operation against a different snapshot.
func (s *session) pauseWriter() func() {
	path := filepath.Join(s.common, s.prefix+"-dispatch.sqlite3")
	var changes int64
	checked(s.tx.QueryRow("select total_changes()").Scan(&changes))
	check(changes == 0, "已有未提交的状态变更，不能释放事务")
	identity := generation(path)
	pin := canonical(s.pilot())
	version := func() int64 { var n int64; checked(s.tx.QueryRow("pragma data_version").Scan(&n)); return n }
	before := version()
	// The only possible schema changes here are empty receipt tables.
	checked(s.tx.Commit())
	return func() {
		s.tx = must(s.db.Begin())
		check(version() == before && regular(path) && generation(path) == identity && canonical(s.pilot()) == pin && canonical(must(control(s.tx))) == canonical(s.auth), "等待期间台账、版本或权限已改变，请重新核对")
	}
}

func (s *session) desktopPreflight(t event) presence {
	resume := s.pauseWriter()
	defer resume()
	c := s.dial()
	defer c.close()
	return inspectDesktop(c, t)
}

func (s *session) verifySuccessor(id string) {
	resume := s.pauseWriter()
	defer resume()
	c := s.dial()
	defer c.close()
	identityOf(c, id, s.root)
}
