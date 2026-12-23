package main

import (
	"encoding/json"
	"errors"
	"os"
	"slices"
	"strconv"
	"strings"
)

var issueKinds = []string{"code_blocked", "integration_blocked", "test_blocked", "acceptance_deferred", "external_deferred", "unknown_manual"}

func lifecycle(t event) string {
	switch t.str("state") {
	case "done", "blocked":
		return t.str("state")
	case "cancel":
		return "cancelled"
	case "planned":
		if phase := t.obj("rotation").str("phase"); phase == "reserved" || phase == "creating" {
			return phase
		}
	case "waiting":
		if t.str("hold") != "" {
			return "deferred"
		}
	case "review":
		if t.obj("integration_proof") != nil {
			if t.obj("local_review") != nil {
				return "acceptance"
			}
			return "integrated"
		}
		return "review"
	case "running":
		switch t.str("delivery") {
		case "claimed":
			if t.str("head") != "" || len(t.list("paths")) > 0 || t["reconciliation"] != nil {
				return "developing"
			}
			return "claimed"
		case "sending", "sent", "prepared", "native", "uncertain", "continue":
			return "creating"
		}
		return "reserved"
	default:
		return "unrecognized"
	}
	return "planning"
}

// Historical free text is a display hint only, never authority to merge or resume.
func issueKind(t event) string {
	state := t.str("state")
	if state == "cancel" || state == "done" {
		return "none"
	}
	if state == "blocked" {
		if len(t.obj("failure_record").list("cases")) > 0 {
			return "test_blocked"
		}
		for _, k := range []string{"issue_class", "deferred_kind"} {
			if v := t.str(k); slices.Contains(issueKinds, v) {
				return v
			}
		}
	}
	var deps []event
	_ = json.Unmarshal(t["dependencies"], &deps)
	for _, d := range deps {
		if d.str("kind") == "external" && !d.flag("satisfied") {
			return "external_deferred"
		}
	}
	if lifecycle(t) == "unrecognized" {
		return "unknown_manual"
	}
	text := t.str("blocked")
	if state != "blocked" {
		if state != "waiting" || t.str("hold") == "" {
			return "none"
		}
		text = t.str("hold")
	}
	text = strings.ToLower(strings.TrimSpace(text))
	has := func(ws ...string) bool {
		for _, w := range ws {
			if strings.Contains(text, w) {
				return true
			}
		}
		return false
	}
	switch {
	case strings.HasPrefix(text, "tests:") || has("测试失败", "断言", "仍要求旧", "复跑仍缺", "test failure", "failed tests"):
		return "test_blocked"
	case has("冲突", "未整合", "无法安全", "deliver hold", "replan hold", "merge conflict"):
		return "integration_blocked"
	case has("等待公钥", "缺少公钥", "未找到已授权", "缺国内真机", "外部依赖", "external dependency"):
		return "external_deferred"
	case strings.HasPrefix(text, "验收延后") && t.obj("integration_proof") != nil || has("剩余仅验收") || has("截图", "三端", "simulator", "视觉") && has("defer", "延期", "等待"):
		return "acceptance_deferred"
	case has("编译失败", "代码错误", "build failed", "compile error"):
		return "code_blocked"
	}
	return "unknown_manual"
}

func inspection(path string, args []string) error {
	var since int64
	var witness string
	all := false
	for len(args) > 0 {
		switch {
		case args[0] == "--marker" && len(args) > 1:
			witness = args[1]
			if witness == "" {
				return errors.New("游标凭据为空")
			}
			args = args[1:]
		case args[0] == "--all":
			all = true
		case args[0] == "--since" && len(args) > 1:
			n, err := strconv.ParseInt(args[1], 10, 64)
			if err != nil {
				return err
			}
			since = n
			args = args[1:]
		default:
			return errors.New("inspection [--all] [--since ROWID]")
		}
		args = args[1:]
	}
	db, err := ro(path)
	if err != nil {
		return err
	}
	defer db.Close()
	tx, err := db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	var cursor int64
	if err = tx.QueryRow("SELECT coalesce(max(rowid),0) FROM events").Scan(&cursor); err != nil {
		return err
	}
	invalid := since < 0 || since > cursor || witness != "" && marker(tx, path, since) != witness
	if invalid {
		since = cursor
	}
	resumed := map[string]bool{}
	if since > 0 && since < cursor {
		events, e := tx.Query("select distinct id from events where rowid>? and json_extract(data,'$.state')='running'", since)
		if e != nil {
			return e
		}
		defer events.Close()
		for events.Next() {
			var id string
			if e = events.Scan(&id); e != nil {
				return e
			}
			resumed[id] = true
		}
		if e = events.Err(); e != nil {
			return e
		}
	}
	rows, err := tx.Query(`SELECT e.rowid,e.data,coalesce(old.data,'{}') FROM events e
        LEFT JOIN events old ON old.rowid=(SELECT max(rowid) FROM events WHERE id=e.id AND rowid<=?)
        WHERE e.rowid IN (SELECT max(rowid) FROM events GROUP BY id) ORDER BY e.rowid`, since)
	if err != nil {
		return err
	}
	defer rows.Close()
	states, phases := map[string]int{}, map[string]int{}
	kinds := map[string]int{"none": 0}
	for _, k := range issueKinds {
		kinds[k] = 0
	}
	changes := map[string]int{"new": 0, "known": 0, "resolved": 0}
	items := []event{}
	required := 0
	for rows.Next() {
		var n int64
		var data, prior []byte
		if err = rows.Scan(&n, &data, &prior); err != nil {
			return err
		}
		var t, old event
		if err = json.Unmarshal(data, &t); err != nil {
			return err
		}
		if err = json.Unmarshal(prior, &old); err != nil {
			return err
		}
		state, phase, kind := t.str("state"), lifecycle(t), issueKind(t)
		change := "known"
		if state == "done" && old.str("state") == "blocked" {
			change = "resolved"
		} else if len(old) == 0 || state == "blocked" && (resumed[t.str("id")] || old.str("state") != "blocked" || old.str("decision_id") != t.str("decision_id") || old.str("blocked") != t.str("blocked") || old.str("issue_class") != t.str("issue_class") || !slices.Equal(old.obj("failure_record").list("cases"), t.obj("failure_record").list("cases"))) {
			change = "new"
		}
		states[state]++
		phases[phase]++
		kinds[kind]++
		changes[change]++
		action := kind != "none" && kind != "acceptance_deferred"
		if action {
			required++
		}
		if all || action || change == "resolved" {
			items = append(items, object("id", t.str("id"), "event", n, "needs_user", t.str("needs_user"), "decision_id", t.str("decision_id"), "state", state, "lifecycle", phase, "issue_class", kind, "action_required", action, "change", change, "classification", change))
		}
	}
	if err = rows.Err(); err != nil {
		return err
	}
	return json.NewEncoder(os.Stdout).Encode(object("mode", "go-readonly", "cursor", cursor, "cursor_invalid", invalid, "marker", marker(tx, path, cursor), "full_review", invalid, "tasks", items, "state_counts", states, "lifecycle_counts", phases, "issue_counts", kinds, "counts", changes, "change_counts", changes, "action_required_count", required))
}
