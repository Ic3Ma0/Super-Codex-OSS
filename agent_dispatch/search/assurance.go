package main

import (
	"database/sql"
	"encoding/json"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
	"local/super-codex/boardsearch/rehearsal"
)

// Scope is reassessed against the net change. A manager can raise the risk
// explicitly. No recommendation authorizes a write or opens a desktop session.
var lockingRisk = regexp.MustCompile(`(^|[^a-z])(lock|locks|locking|locked|flock|state|transaction|atomic)([^a-z]|$)`)

func assessment(t event) rehearsal.Risk {
	paths := append(t.list("scope"), t.list("paths")...)
	brief := t.str("goal") + " " + t.str("accept") + " " + t.str("risk")
	inputs := strings.Join(paths, " ") + " " + brief
	text := strings.ToLower(inputs)
	has := func(patterns string) bool {
		for _, k := range strings.Fields(patterns) {
			if strings.Contains(text, k) {
				return true
			}
		}
		return false
	}
	return rehearsal.Risk{
		Data:             sensitive(inputs) || has("data storage sql migration persist ledger write 数据 写入 迁移 存储"),
		Permissions:      has("permission auth credential 权限 授权"),
		Concurrency:      lockingRisk.MatchString(text) || has("concurr mutex 并发 互斥 事务 状态机 状态写"),
		Delivery:         has("dispatch delivery fork receipt workflow 投递 派单 换班 回执"),
		Recovery:         has("restore recover rollback resume backup 恢复 备份 回滚"),
		Cleanup:          has("cleanup prune delete remove 清理 删除 回收"),
		ProductChoice:    pendingChoice.MatchString(brief) || t.str("risk") == "decision" || t.str("needs_user") != "",
		OutsideScope:     t.str("risk") == "outside",
		MultipleSurfaces: len(t.list("paths")) > 1 || len(t.list("scope")) > 1 || t.str("risk") == "scenario",
		FailedRounds:     int(t.num("failed_rounds")),
	}
}

func routeDecision(t event) string {
	decision := assessment(t).Next()
	if t.str("risk") == "high" && decision != "decision" && decision != "investigate" {
		return "independent_review"
	}
	return decision
}

func (p repository) assess(t event) {
	pin := p.pilot()
	previous := t.obj("assurance")
	if previous != nil {
		check(pin != nil && canonical(previous.obj("release")) == canonical(pin.obj("release")), "在途版本不匹配，仅可只读核实")
	}
	if pin == nil || pin.str("routing") == "off" && pin.str("review") == "off" {
		return
	}
	decision := routeDecision(t)
	if decision != "decision" && decision != "investigate" && decision != "independent_review" && p.changedBehavior(t) {
		decision = "independent_review"
	}
	review, routing := pin.str("review"), pin.str("routing")
	if previous.str("review") == "enforce" {
		review = "enforce"
	}
	if previous.str("routing") == "enforce" {
		routing = "enforce"
	}
	extra := 0
	if decision == "independent_review" {
		extra = 1
	}
	t.put("assurance", object("next", decision, "owner", t.str("thread"), "max_reviewers", extra, "release", pin.obj("release"), "review", review, "routing", routing))
}

func (p repository) evidence(t event, by map[string]event) rehearsal.Evidence {
	base, head := t.str("base"), t.str("head")
	got, paths := p.inspect(t, false)
	check(got == head && len(paths) > 0 && slices.Equal(paths, t.list("paths")), "复核对象已变")
	net := must(command(p.root, "", nil, "diff", "--binary", "--no-ext-diff", "--no-textconv", "--no-renames", base, head, "--").Output())
	check(utf8.Valid(net) && len(net) > 0 && len(net) <= 8<<20, "差异为空或超限，须单独核实")
	deps := map[string]any{"explicit": t["dependencies"], "after": t["after"], "behind": t["behind"]}
	var links []json.RawMessage
	if t["dependencies"] != nil {
		checked(json.Unmarshal(t["dependencies"], &links))
	}
	ids := append(t.list("after"), t.list("behind")...)
	for _, v := range links {
		var k string
		if json.Unmarshal(v, &k) != nil {
			var edge event
			checked(json.Unmarshal(v, &edge))
			if edge.str("kind") == "external" {
				continue
			}
			k = edge.str("id")
		}
		ids = append(ids, k)
	}
	for _, k := range ids {
		check(by[k] != nil, "缺少依赖")
		deps["task/"+k] = by[k]
	}
	// Normalize the reviewed paths to the intended blobs. All other tracked
	// and untracked main-tree changes are evidence, including dirty dependencies.
	tree := map[string]string{"head": git(p.root, "rev-parse", "HEAD")}
	dirty := zlist(git(p.root, "diff", "--name-only", "--no-renames", "-z", "HEAD", "--"))
	dirty = append(dirty, zlist(git(p.root, "ls-files", "--others", "--exclude-standard", "-z"))...)
	check(git(p.root, "ls-files", "-u") == "" && len(dirty) < 2048, "主目录冲突或范围待核")
	for _, name := range dirty {
		if !slices.Contains(paths, name) {
			tree["file/"+name] = fileAt(p.root, name)
		}
	}
	for _, name := range paths {
		tree["file/"+name] = versionAt(p.root, head, name)
	}
	return rehearsal.Evidence{Head: head, NetDiff: net, Dependencies: fingerprint(canonical(deps)), IntegratedTree: fingerprint(canonical(tree))}
}

const reviewLifetime = 30 * time.Minute

type reviewRecord struct {
	LastConfirmed                              time.Time
	Checks                                     []event
	Policy                                     string
	Grant                                      rehearsal.Grant
	Brief                                      rehearsal.Brief
	Counter                                    rehearsal.Counterexample
	Verdict                                    rehearsal.Verdict
	Issuer, Capability, Subject, Digest, Phase string
	Location, Reproduce, Severity, Verify      string
	Enforced                                   bool
	Attempt                                    int
}

func subject(t event) string {
	// The checkpoint token rotates on each progress update. Only a new review
	// resets review_id, so keep the revision that actually bound the evidence.
	revision := t["review_revision"]
	if t["review_id"] != nil {
		revision = t["review_id"]
	}
	return fingerprint(canonical([]any{t.str("id"), t.str("dispatch_id"), t.str("thread"), t.str("goal"), t.str("accept"), t.str("base"), t.str("head"), t["scope"], t["paths"], revision, t["local_review"], t["risk"], t["directory"], t["branch"], t["dependencies"], t["after"], t["behind"], t["failed_rounds"]}))
}
func latestReview(tx *sql.Tx, id string) (reviewRecord, int64) {
	var rec reviewRecord
	var n int64
	var raw string
	var exists bool
	checked(tx.QueryRow("select exists(select 1 from sqlite_master where name='independent_reviews' and type='table')").Scan(&exists))
	if exists {
		err := tx.QueryRow("select rowid,data from independent_reviews where task=? order by rowid desc limit 1", id).Scan(&n, &raw)
		if err != sql.ErrNoRows {
			checked(err)
			checked(json.Unmarshal([]byte(raw), &rec))
		}
	}
	return rec, n
}

// Each grant is issued with a fixed lifetime. Replayed records lose Go's
// monotonic clock, so check both ends and the last committed phase.
func (r reviewRecord) validClock(now time.Time) bool {
	return !now.Before(r.Grant.Until.Add(-reviewLifetime)) &&
		!now.Before(r.LastConfirmed) && now.Before(r.Grant.Until)
}

func (r reviewRecord) replay(t event, who string, auth role) *rehearsal.Review {
	now := time.Now()
	check(r.validClock(now), "授权未生效、已过期或时钟回退，保留待验")
	check(auth.Pending == nil && r.Issuer == auth.Current && r.Subject == subject(t) && !slices.Contains(auth.Retired, strings.ToLower(who)), "复核授权或任务已变化")
	rev := must(rehearsal.Open(r.Grant, r.Brief, who, now))
	if r.Counter.Trigger != "" {
		checked(rev.Lock(r.Grant, who, time.Now(), r.Counter))
	}
	return rev
}

func (s *session) requireAssurance(t event, final bool) {
	check(t.str("needs_user") == "", "等待用户决定，请先核实后恢复")
	a := t.obj("assurance")
	pin := s.pilot()
	if a == nil && pin == nil {
		return
	}
	if a != nil {
		check(pin != nil && canonical(pin.obj("release")) == canonical(a.obj("release")), "在途版本不匹配，仅可只读核实")
	}
	if pin.str("review") != "enforce" && pin.str("routing") != "enforce" && a.str("review") != "enforce" && a.str("routing") != "enforce" {
		return
	}
	r := assessment(t)
	check(!r.ProductChoice && !r.OutsideScope, "需要产品决定或另行授权")
	if r.FailedRounds >= 2 {
		var n int
		err := s.tx.QueryRow("select count(*) from diagnoses where id=? and subject=? and issuer=?", t.str("id"), subject(t), s.auth.Current).Scan(&n)
		check(err == nil && n > 0 && s.auth.Pending == nil, "连续失败，须先核查根因")
		r.FailedRounds = 0
	}
	if r.Next() != "independent_review" && t.str("risk") != "high" && !s.changedBehavior(t) {
		return
	}
	check(pin.str("review") == "enforce", "高风险复核已停用，保留待验")
	rec, _ := latestReview(s.tx, t.str("id"))
	check(rec.Phase == "recorded" && rec.Enforced && rec.Policy == fingerprint(canonical(pin)), "独立复核待验")
	rec.verifyChecks()
	for _, other := range s.by {
		check(!strings.EqualFold(other.str("thread"), rec.Grant.Reviewer), "复核者角色已变化")
	}
	rev := rec.replay(t, rec.Grant.Reviewer, s.auth)
	e := s.evidence(t, s.by)
	check(rec.Digest == fingerprint(canonical(e)), "复核证据已变化")
	must(rev.Reveal(rec.Grant, rec.Grant.Reviewer, time.Now(), e))
	check(rev.Check(rec.Grant, rec.Grant.Reviewer, time.Now(), rec.Brief, e, rec.Verdict) == "project_acceptance", "反例未收敛，原作者修复并复核")
	d, _ := s.delta(t)
	check(d.Status == "integrated" || !final && d.Status == "pending", "整合现场待核")
}

// The bridge only returns material to an already authorized read-only context.
// No desktop call, polling or model execution takes place in the transaction.
func (p repository) assurance(step, key string, in event) event {
	pin := p.pilot()
	check(pin != nil, "项目未试点")
	if step == "assess" {
		p.assess(in)
		return in.obj("assurance")
	}
	path := filepath.Join(p.common, p.prefix+"-dispatch.sqlite3")
	db := must(ro(path))
	defer db.Close()
	tx := must(db.Begin())
	defer tx.Rollback()
	s := session{repository: p, tx: tx, auth: must(control(tx)), by: map[string]event{}}
	for _, t := range must(latest(tx)) {
		s.by[t.str("id")] = t
	}
	t := s.by[key]
	check(t != nil, "未知任务")
	if step == "gate" || step == "final" {
		s.requireAssurance(t, step == "final")
		return object("next", "project_acceptance")
	}
	if step == "diagnose" {
		s.manager()
		check(t.str("state") == "review" && t.num("failed_rounds") >= 2 && strings.TrimSpace(in.str("cause")) != "" && strings.TrimSpace(in.str("verification")) != "", "须核实根因及回归证据")
		before := version(tx, key)
		checked(tx.Rollback())
		w := must(writer(path))
		defer w.Close()
		save := must(w.Begin())
		defer save.Rollback()
		check(version(save, key) == before && canonical(must(control(save))) == canonical(s.auth), "任务或权限已变")
		_, err := save.Exec("create table if not exists diagnoses(id text, subject text, issuer text, evidence text); insert into diagnoses values(?,?,?,?)", key, subject(t), actor(), canonical(object("cause", in.str("cause"), "verification", in.str("verification"))))
		checked(err)
		checked(save.Commit())
		return object("diagnosed", true)
	}
	check((pin.str("review") != "off" || step == "revoke") && t.str("state") == "review" && t.str("delivery") == "claimed" && t.str("dispatch_id") != "" && t.obj("local_review") != nil, "待本地核对或独审已关闭")
	rec, n := latestReview(tx, key)
	versionBefore := version(tx, key)
	who := actor()
	out := event{}
	switch step {
	case "grant":
		s.manager()
		reviewer := in.str("reviewer")
		s.target(reviewer)
		check(!strings.EqualFold(reviewer, t.str("thread")) && in.flag("readonly_context"), "复核需要独立只读通道")
		for _, other := range s.by {
			check(!strings.EqualFold(reviewer, other.str("thread")), "写入会话不可复核")
		}
		check(n == 0 || rec.Grant.Revoked || !time.Now().Before(rec.Grant.Until) || rec.Subject != subject(t), "已有复核，禁止重复请求")
		attempts := rec.Attempt + 1
		check(attempts <= 2, "两轮未收敛，转根因调查")
		secret := uuid.NewString()
		rec = reviewRecord{Policy: fingerprint(canonical(pin)), Enforced: pin.str("review") == "enforce", Attempt: attempts, Phase: "granted", Subject: subject(t), Issuer: who, Capability: fingerprint(secret),
			Grant: rehearsal.Grant{Task: key, Owner: t.str("thread"), Reviewer: reviewer, Round: t.str("dispatch_id"), Until: time.Now().Add(reviewLifetime)},
			Brief: rehearsal.Brief{Requirement: t.str("goal"), Constraints: t.str("accept"), Base: t.str("base")}}
		must(rehearsal.Open(rec.Grant, rec.Brief, reviewer, time.Now()))
		out.put("capability", secret)
	case "revoke":
		s.manager()
		check(n > 0, "无授权")
		rec.Grant.Revoked = true
		rec.Phase = "revoked"
	default:
		check(n > 0 && rec.Policy == fingerprint(canonical(pin)) && rec.Capability == fingerprint(os.Getenv("SUPER_CODEX_REVIEW_CAPABILITY")), "复核身份待核")
		for _, other := range s.by {
			check(!strings.EqualFold(other.str("thread"), rec.Grant.Reviewer), "复核者角色已变化")
		}
		rev := rec.replay(t, who, s.auth)
		switch step {
		case "brief":
			if rec.Phase != "granted" {
				return object("brief", rev.Brief(), "criteria", criteria(rec.Brief.Constraints), "phase", rec.Phase)
			}
			rec.Phase = "briefed"
			out.put("brief", rev.Brief())
			out.put("criteria", criteria(rec.Brief.Constraints))
		case "lock":
			check(rec.Phase == "briefed", "须先读取需求，已锁定反例不可改写")
			rec.Counter = rehearsal.Counterexample{Trigger: strings.TrimSpace(in.str("trigger")), Expected: strings.TrimSpace(in.str("expected")), Consequence: strings.TrimSpace(in.str("consequence"))}
			checked(rev.Lock(rec.Grant, who, time.Now(), rec.Counter))
			rec.Phase = "locked"
		case "reveal", "verdict":
			check((rec.Phase == "locked" || rec.Phase == "revealed") && step == "reveal" || rec.Phase == "revealed" && step == "verdict", "须先锁定反例，再看完整净差异")
			e := p.evidence(t, s.by)
			diff := must(rev.Reveal(rec.Grant, who, time.Now(), e))
			signature := fingerprint(canonical(e))
			if step == "reveal" {
				if rec.Phase == "revealed" {
					check(rec.Digest == signature, "证据已变化")
					return object("diff", string(diff), "fingerprint", signature, "phase", "revealed")
				}
				rec.Phase = "revealed"
				rec.Digest = signature
				out.put("diff", string(diff))
				out.put("fingerprint", signature)
			} else {
				check(rec.Digest == signature && in.str("fingerprint") == signature, "证据已变化")
				rec.Verdict = rehearsal.Verdict{Requirements: in.str("requirements"), Quality: in.str("quality"), Experience: in.str("experience")}
				rec.Location, rec.Reproduce, rec.Severity, rec.Verify = in.str("location"), in.str("reproduce"), in.str("severity"), in.str("verify")
				for _, v := range []string{rec.Location, rec.Reproduce, rec.Severity, rec.Verify} {
					check(strings.TrimSpace(v) != "", "须提供复现与验证依据")
				}
				if in["checks"] != nil {
					rec.Checks = in.rows("checks")
				}
				rec.verifyChecks()
				rec.Phase = "recorded"
				out.put("next", rev.Check(rec.Grant, who, time.Now(), rec.Brief, e, rec.Verdict))
			}
		default:
			panic("未知复核动作")
		}
	}
	canonicalItems := canonical(must(latest(tx)))
	checked(tx.Rollback())
	w := must(writer(path))
	defer w.Close()
	save := must(w.Begin())
	defer save.Rollback()
	_, current := latestReview(save, key)
	check(current == n && version(save, key) == versionBefore && canonical(must(latest(save))) == canonicalItems && canonical(must(control(save))) == canonical(s.auth) && canonical(pin) == canonical(p.pilot()), "授权或版本已变化")
	// Revocation remains possible even if time was corrected or the grant expired.
	if step != "revoke" {
		now := time.Now()
		check(rec.validClock(now), "提交复核前授权时间已变化，保留待验")
		rec.LastConfirmed = now
	}
	_, err := save.Exec("create table if not exists independent_reviews(task text,data text); insert into independent_reviews values(?,?)", key, canonical(rec))
	checked(err)
	checked(save.Commit())
	out.put("phase", rec.Phase)
	return out
}
