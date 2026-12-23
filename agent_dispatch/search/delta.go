package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"path/filepath"
	"slices"
	"strings"
)

// A prefix is usable only if the same binding reviewed that exact ancestor.
// Compare blobs and executable bits, including paths subsequently reverted.
type deltaPlan struct {
	Status  string            `json:"status"`
	Head    string            `json:"head"`
	Base    string            `json:"base"`
	Prefix  string            `json:"prefix"`
	Missing []string          `json:"missing"`
	Digest  string            `json:"digest"`
	Sources map[string]string `json:"sources,omitempty"`
}

func (p repository) delta(t event) (deltaPlan, []byte) {
	base, head := t.str("base"), t.str("head")
	d := deltaPlan{Status: "inspect", Base: base, Head: head}
	check(base != "" && head != "" && commitAt(p.root, base) == base && commitAt(p.root, head) == head, "验收提交无效")
	git(p.root, "merge-base", "--is-ancestor", base, head)
	paths := zlist(git(p.root, "diff", "--name-only", "--no-renames", "-z", base, head, "--"))
	check(len(paths) > 0 && slices.Equal(paths, t.list("paths")), "验收路径变化")
	db := must(ro(filepath.Join(p.common, p.prefix+"-dispatch.sqlite3")))
	defer db.Close()
	rows := must(db.Query("select data from events where id=? order by rowid desc", t.str("id")))
	defer rows.Close()
	prefix := base
	revisions := []string{}
	for rows.Next() {
		var raw string
		checked(rows.Scan(&raw))
		var old event
		checked(json.Unmarshal([]byte(raw), &old))
		rev := old.str("head")
		if !claimedReview(old) || old.str("state") != "review" || rev == "" || rev == head || old.str("base") != base || old.str("thread") != t.str("thread") || old.str("directory") != t.str("directory") || branch(old) != branch(t) || old.str("dispatch_id") != t.str("dispatch_id") || old.str("id") != t.str("id") || canonical(old.obj("local_review")) != canonical(binding(old)) || strings.TrimSpace(old.str("review")) == "" {
			continue
		}
		if command(p.root, "", nil, "merge-base", "--is-ancestor", rev, head).Run() != nil {
			continue
		}
		git(p.root, "merge-base", "--is-ancestor", base, rev)
		prior := zlist(git(p.root, "diff", "--name-only", "--no-renames", "-z", base, rev, "--"))
		check(slices.Equal(prior, old.list("paths")), "历史核对范围不符")
		paths = append(paths, prior...)
		revisions = append(revisions, rev)
		if prefix == base {
			prefix = rev
		}
	}
	checked(rows.Err())
	slices.Sort(paths)
	paths = slices.Compact(paths)
	d.Prefix = prefix
	d.Sources = map[string]string{}
	var data bytes.Buffer
	// An earlier review need not have reached the main tree. Check the
	// actual blobs and executable modes, including any reverted path.
	untouched := true
	for _, name := range paths {
		check(covered(name, t.list("scope")) && filepath.IsLocal(name) && git(p.root, "--literal-pathspecs", "ls-files", "-u", "--", name) == "", "范围或冲突异常 "+name)
		cur := fileAt(p.root, name)
		want := versionAt(p.root, head, name)
		atBase := cur == versionAt(p.root, base, name)
		untouched = untouched && atBase
		if cur == want {
			continue
		}
		start := base
		if !atBase {
			for _, rev := range revisions {
				if cur == versionAt(p.root, rev, name) {
					start = rev
					break
				}
			}
			if start == base {
				return d, nil
			}
		}
		d.Sources[name] = start
		d.Missing = append(d.Missing, name)
		data.Write(must(command(p.root, "", nil, "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv", "--binary", "--no-renames", start, head, "--", name).Output()))
	}
	d.Digest = fmt.Sprintf("%x", sha256.Sum256(data.Bytes()))
	if data.Len() == 0 {
		d.Status = "integrated"
	} else if command(p.root, "", data.Bytes(), "apply", "--check", "-").Run() == nil {
		d.Status = "partial"
		if untouched && len(d.Missing) == len(t.list("paths")) && (prefix == base || t["integration_proof"] == nil) {
			d.Prefix = base
			d.Status = "pending"
		}
	}
	return d, data.Bytes()
}
func (p repository) heal(key string) event {
	lock := p.lock(key, false)
	defer lock.Close()
	s := p.open()
	defer s.close()
	t := s.by[key]
	s.owner(t)
	check(t.str("delivery") == "" || t.str("delivery") == "claimed", "尚未认领")
	wasReview := t.str("state") == "review"
	if t.str("state") == "blocked" {
		t.put("state", "review")
	}
	s.verified(t)
	s.dependencies(t)
	s.checkDeliveryPlan(t)
	s.requireAssurance(t, false)
	d, patch := p.delta(t)
	if d.Status == "inspect" && wasReview && t["reconciliation"] == nil {
		info := p.mergeReviewed(s, key)
		panic("reconcile " + info.str("merge") + " " + info.str("next"))
	}
	check(d.Status != "inspect", "补丁冲突，原执行 Agent 运行 reconcile "+key+" 后合并、复测并重新 review")
	if d.Status != "integrated" {
		again, _ := p.delta(t)
		check(again.Status == d.Status && again.Digest == d.Digest, "主目录变化")
		s.verified(t)
		s.requireAssurance(t, false)
		checked(command(p.root, "", patch, "apply", "-").Run())
		after, _ := p.delta(t)
		check(after.Status == "integrated", "整合后变化，请核实")
	}
	if t["integration_proof"] == nil || t.obj("integration_proof").str("head") != d.Head || t["blocked"] != nil {
		t.put("integration_proof", d)
		delete(t, "blocked")
		delete(t, "issue_class")
		s.save(t)
	}
	return object("integration", "integrated", "proof", d, "next", "核对剩余验收证据后 done")
}
