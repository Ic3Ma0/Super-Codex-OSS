package main

import (
	"crypto/sha256"
	"database/sql"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"

	"github.com/google/uuid"
	"local/super-codex/boardsearch/rehearsal"
)

var principles = map[rehearsal.Principle]string{
	rehearsal.CheckReceiptOwner: "重试前核对请求、身份与轮次，交叉验证同号异任务必须拒绝。",
	rehearsal.VerifyCurrentTree: "整合前复查工作区和依赖，改变未提交输入后确认旧结论失效。",
	rehearsal.VerifyDayBoundary: "跨日恢复分别测试离开再进入与持续使用，核对日期和历史记录。",
}

func localSample(root, name string) [32]byte {
	check(filepath.IsLocal(name) && filepath.Clean(name) == name && !strings.HasPrefix(name, ".git"), "需要项目内回归样本")
	path := filepath.Join(root, name)
	check(regular(path) && resolved(path) == path && must(os.Stat(path)).Size() <= 1<<20, "复验样本不可用")
	data := must(os.ReadFile(path))
	check(len(data) > 0, "缺少样本")
	return sha256.Sum256(data)
}

func registry(tx *sql.Tx) rehearsal.Registry {
	rows := must(tx.Query("select id,data from principles"))
	defer rows.Close()
	r := rehearsal.Registry{}
	for rows.Next() {
		var key uint64
		var raw string
		var l rehearsal.Lesson
		checked(rows.Scan(&key, &raw))
		checked(json.Unmarshal([]byte(raw), &l))
		r[key] = l
	}
	checked(rows.Err())
	return r
}

func allows(pin event, k rehearsal.Principle) bool {
	return slices.Contains(pin.list("principles"), strconv.Itoa(int(k))) && principles[k] != ""
}

// Keep the target checkout and enabled release local. Version changes
// require a fresh validation even if the held-out file stayed identical.
func (p repository) lessonVersion(pin event) string {
	return fingerprint(canonical([]any{pin.obj("release"), git(p.root, "rev-parse", "HEAD")}))
}

// Only a new validation may clear an adverse report. Usage, display and
// correction events never grant permission to recommend or derive a rule.
const rejectionTable = "create table if not exists rejected_samples(id integer,revision integer,validation text,primary key(id,revision,validation))"

const usableLesson = `coalesce((select outcome from principle_feedback f
   where f.id=local_principles.id and f.revision=local_principles.revision
   and outcome in ('validated','false_positive','withdrawn','recurrence')
   order by f.rowid desc limit 1),'validated')='validated'`

func (p repository) lessons(step string, in event) event {
	pin := p.pilot()
	check(pin.str("learning") == "enforce" || step == "withdraw", "共享写入已停用")
	local := must(writer(filepath.Join(p.common, p.prefix+"-dispatch.sqlite3")))
	defer local.Close()
	auth := must(control(local))
	check(must(os.Getwd()) == p.root && auth.Current != "" && actor() == auth.Current && auth.Pending == nil, "仅限当前负责人")
	global := must(writer(privateStore("principles", step == "publish")))
	defer global.Close()
	tx := must(global.Begin())
	defer tx.Rollback()
	if step == "publish" {
		_, err := tx.Exec("create table if not exists principles(id integer primary key,data text,owner text)")
		checked(err)
	}
	r := registry(tx)
	key := uint64(in.num("key"))
	rev := uint64(in.num("revision"))
	if step != "publish" {
		check(key > 0 && rev > 0 && r[key].Revision == rev, "经验版本待核")
	}
	if step == "withdraw" {
		secret := os.Getenv("SUPER_CODEX_LESSON_CAPABILITY")
		check(secret != "", "缺少撤回凭据")
		l := r[key]
		l.Withdrawn = true
		updated := must(tx.Exec("update principles set data=? where id=? and owner=?", canonical(l), key, fingerprint(secret)))
		check(must(updated.RowsAffected()) == 1, "撤回权限不符")
		checked(tx.Commit())
		return object("withdrawn", true)
	}
	if step == "feedback" {
		status := in.str("outcome")
		check(slices.Contains(strings.Fields("shown adopted prevented false_positive corrected recurrence withdrawn"), status), "反馈类型无效")
		record := must(local.Begin())
		defer record.Rollback()
		check(canonical(must(control(record))) == canonical(auth) && canonical(pin) == canonical(p.pilot()), "权限变化")
		if status == "false_positive" || status == "withdrawn" || status == "recurrence" {
			must(record.Exec(rejectionTable))
			must(record.Exec("insert or ignore into rejected_samples select id,revision,validation from local_principles where id=? and revision=?", key, rev))
		}
		updated := must(record.Exec("insert into principle_feedback select id,revision,?,current_timestamp from local_principles where id=? and revision=?", status, key, rev))
		check(must(updated.RowsAffected()) == 1, "未在本项目采用")
		checked(record.Commit())
		return object("outcome", status)
	}
	sample := localSample(p.root, in.str("sample"))
	v := rehearsal.Validation{Sample: sample, ReproducedWithout: in.flag("reproduced_without"), PreventedWith: in.flag("prevented_with"), ControlPassed: in.flag("control_passed"), ProjectAllows: true}
	check(v.ReproducedWithout && v.PreventedWith && v.ControlPassed, "缺少对照证据")
	if step == "adopt" {
		check(allows(pin, r[key].Principle) && r.Eligible(key, rev, v), "项目规则或独立样本不符")
		record := must(local.Begin())
		defer record.Rollback()
		check(canonical(must(control(record))) == canonical(auth), "权限变化")
		_, err := record.Exec("create table if not exists principle_versions(id integer primary key,version text not null); create table if not exists local_principles(id integer primary key,revision integer,sample text,validation text); create table if not exists principle_feedback(id integer,revision integer,outcome text,at text)")
		checked(err)
		// Preserve earlier negative evidence even after a successful replacement.
		must(record.Exec(rejectionTable))
		must(record.Exec("insert or ignore into rejected_samples select id,revision,validation from local_principles where id=? and revision=? and not ("+usableLesson+")", key, rev))
		var rejected int
		checked(record.QueryRow("select count(*) from rejected_samples where id=? and revision=? and validation=?", key, rev, canonical(v)).Scan(&rejected))
		check(rejected == 0 && canonical(pin) == canonical(p.pilot()), "须更换独立回归样本并重新验证")
		_, err = record.Exec("insert into principle_feedback values(?,?,'validated',current_timestamp)", key, rev)
		checked(err)
		_, err = record.Exec("insert into local_principles values(?,?,?,?) on conflict(id) do update set revision=excluded.revision,sample=excluded.sample,validation=excluded.validation", key, rev, in.str("sample"), canonical(v))
		checked(err)
		_, err = record.Exec("insert or replace into principle_versions values(?,?)", key, p.lessonVersion(pin))
		checked(err)
		checked(record.Commit())
		return object("adopted", key)
	}
	var next uint64
	checked(tx.QueryRow("select coalesce(max(id),0)+1 from principles").Scan(&next))
	if step == "derive" {
		var proof, name, version string
		checked(local.QueryRow("select validation,sample,(select version from principle_versions where id=local_principles.id) from local_principles where id=? and revision=? and "+usableLesson, key, rev).Scan(&proof, &name, &version))
		check(name == in.str("sample") && version == p.lessonVersion(pin), "复验版本已变化")
		check(proof == canonical(v) && allows(pin, r[key].Principle), "须先完成本地复验")
		checked(r.Derive(key, rev, next, v))
	} else {
		check(step == "publish" && in.num("principle") >= 1 && in.num("principle") <= 3, "仅限登记允许的原则")
		k := rehearsal.Principle(in.num("principle"))
		check(allows(pin, k), "本项目未同意")
		r[next] = rehearsal.Lesson{Principle: k, Revision: 1, SourceSample: sample}
	}
	token := uuid.NewString()
	check(canonical(must(control(local))) == canonical(auth) && canonical(pin) == canonical(p.pilot()), "权限变化")
	_, err := tx.Exec("insert into principles values(?,?,?)", next, canonical(r[next]), fingerprint(token))
	checked(err)
	checked(tx.Commit())
	return object("key", next, "revision", 1, "withdraw_capability", token)
}

// Reopen both sources at use. Never put a recommendation into a queued task.
func (p repository) advice(t event) (result []string) {
	defer func() {
		if recover() != nil {
			result = nil
		}
	}()
	pin := p.pilot()
	if pin.str("learning") != "enforce" {
		return nil
	}
	db := must(ro(privateStore("principles", false)))
	defer db.Close()
	tx := must(db.Begin())
	defer tx.Rollback()
	r := registry(tx)
	local := must(ro(filepath.Join(p.common, p.prefix+"-dispatch.sqlite3")))
	defer local.Close()
	rows := must(local.Query("select id,revision,sample,validation from local_principles where "+usableLesson+" and id in (select id from principle_versions where version=?) order by id", p.lessonVersion(pin)))
	defer rows.Close()
	risk := assessment(t)
	for rows.Next() {
		var key, rev uint64
		var name, raw string
		var v rehearsal.Validation
		checked(rows.Scan(&key, &rev, &name, &raw))
		checked(json.Unmarshal([]byte(raw), &v))
		k := r[key].Principle
		relevant := k == rehearsal.CheckReceiptOwner && risk.Delivery || k == rehearsal.VerifyCurrentTree && len(t.list("scope")) > 0 || k == rehearsal.VerifyDayBoundary && risk.Recovery
		if relevant && allows(pin, k) && r.Eligible(key, rev, v) && localSample(p.root, name) == v.Sample && !slices.Contains(result, principles[k]) {
			result = append(result, principles[k])
		}
	}
	checked(rows.Err())
	return result
}
