package main

import (
	"crypto/sha256"
	"database/sql"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"syscall"
)

func generation(path string) string {
	stat := must(os.Stat(path)).Sys().(*syscall.Stat_t)
	return fingerprint(fmt.Sprint(path, "/", stat.Dev, "/", stat.Ino))
}

func marker(tx *sql.Tx, path string, n int64) string {
	h := sha256.New()
	fmt.Fprintf(h, "%s/%d/", generation(path), n)
	rows := must(tx.Query("select rowid,id,data from events where rowid<=? order by rowid", n))
	defer rows.Close()
	var last int64
	for rows.Next() {
		var id, data string
		checked(rows.Scan(&last, &id, &data))
		fmt.Fprintf(h, "%d/%d/%s%d/%s", last, len(id), id, len(data), data)
	}
	checked(rows.Err())
	if last != n {
		return ""
	}
	return fmt.Sprintf("%x", h.Sum(nil))
}

func (p repository) health() event {
	path := filepath.Join(p.common, p.prefix+"-dispatch.sqlite3")
	check(regular(path), "台账缺失，禁止初始化替代")
	db := must(ro(path))
	defer db.Close()
	tx := must(db.Begin())
	defer tx.Rollback()
	var integrity string
	checked(tx.QueryRow("pragma quick_check").Scan(&integrity))
	check(integrity == "ok", "台账损坏，仅可从已验证备份恢复")
	var cursor int64
	checked(tx.QueryRow("select coalesce(max(rowid),0) from events").Scan(&cursor))
	items := must(latest(tx))
	counts := map[string]int{}
	states := map[string]int{}
	shadow := map[string]int{}
	active := []event{}
	resources := []event{}
	var confirmed sql.NullString
	var hasAt bool
	checked(tx.QueryRow("select exists(select 1 from pragma_table_info('events') where name='at')").Scan(&hasAt))
	if hasAt {
		checked(tx.QueryRow("select max(at) from events").Scan(&confirmed))
	}
	volumes := map[string]int64{}
	for _, kind := range []string{"dispatch", "board"} {
		file := filepath.Join(p.common, p.prefix+"-"+kind+".sqlite3")
		if regular(file) {
			volumes[kind] = must(os.Stat(file)).Size()
		}
	}
	by := map[string]event{}
	for _, t := range items {
		by[t.str("id")] = t
	}
	for _, t := range items {
		phase := lifecycle(t)
		counts[phase]++
		states[t.str("state")]++
		if t.str("directory") != "" {
			resources = append(resources, object("task", t.str("id"), "class", "worktree", "protection", "ownership_unconfirmed", "bytes", nil, "active", phase != "done" && phase != "cancelled"))
		}
		if phase == "done" || phase == "cancelled" {
			continue
		}
		shadow[routeDecision(t)]++
		blocked := blockers(t, by)
		reason := issueKind(t)
		if t.str("needs_user") != "" && phase == "blocked" {
			reason = "decision"
		}
		if len(blocked) > 0 && reason == "none" {
			reason = "waiting"
		}
		a := t.obj("assurance")
		if reason == "none" && a.str("next") != "" && a.str("next") != "project_acceptance" {
			reason = a.str("next")
		}
		if reason == "none" && (phase == "review" || phase == "acceptance") {
			reason = "project_acceptance"
		}
		if reason != "none" || t.str("delivery") == "uncertain" {
			active = append(active, object("id", t.str("id"), "phase", phase, "reason", reason, "blocked_by", blocked, "needs_user", t.str("needs_user"), "delivery", t.str("delivery"), "head", t.str("head"), "review_revision", t["review_revision"], "local_review", t.obj("local_review") != nil, "evidence_valid", nil, "owner", t.str("thread")))
		}
	}
	has := func(name string) bool {
		var b bool
		checked(tx.QueryRow("select exists(select 1 from sqlite_master where name=?)", name).Scan(&b))
		return b
	}
	effects := []event{}
	if has("effects") {
		rows := must(tx.Query("select task,version,kind,status from effects where status in ('pending','unknown') order by version,kind"))
		defer rows.Close()
		for rows.Next() {
			var id, k, status string
			var n int64
			checked(rows.Scan(&id, &n, &k, &status))
			effects = append(effects, object("id", id, "version", n, "kind", k, "status", status))
		}
		checked(rows.Err())
	}
	plans := []string{}
	if has("integration_plans") {
		rows := must(tx.Query("select id from integration_plans where coalesce(json_extract(data,'$.status'),'unknown')!='applied' order by id"))
		defer rows.Close()
		for rows.Next() {
			var id string
			checked(rows.Scan(&id))
			plans = append(plans, id)
		}
		checked(rows.Err())
	}
	reviews := []event{}
	if has("independent_reviews") {
		rows := must(tx.Query("select task,data from independent_reviews where rowid in (select max(rowid) from independent_reviews group by task) order by task"))
		defer rows.Close()
		for rows.Next() {
			var key, raw string
			checked(rows.Scan(&key, &raw))
			var r reviewRecord
			checked(json.Unmarshal([]byte(raw), &r))
			reviews = append(reviews, object("id", key, "phase", r.Phase, "attempt", r.Attempt, "verdict", r.Verdict, "until", r.Grant.Until, "recheck_required", true))
		}
		checked(rows.Err())
	}
	return object("mode", "readonly", "state_counts", states, "routing_shadow", shadow, "independent_reviews", reviews, "last_event_at", confirmed.String, "database_bytes", volumes, "actual_reclaimed_bytes", nil, "cursor", cursor, "marker", marker(tx, path, cursor), "generation", generation(path), "lifecycle_counts", counts, "attention", active, "pending_or_unknown", effects, "unconsumed_plans", plans, "resource_ownership", resources, "events_index", has("events_by_task"))
}

func blockers(t event, by map[string]event) []string {
	missing := explicitBlockers(t, by)
	for _, id := range t.list("after") {
		if by[id].str("state") != "done" {
			missing = append(missing, id)
		}
	}
	for _, id := range t.list("behind") {
		state := by[id].str("state")
		if state != "done" && state != "cancel" {
			missing = append(missing, id)
		}
	}
	return missing
}

func graph(items []event) event {
	by := map[string]event{}
	for _, t := range items {
		by[t.str("id")] = t
	}
	edges := []event{}
	for _, t := range items {
		t.put("blocked_by", blockers(t, by))
		for _, f := range []string{"after", "behind"} {
			for _, id := range t.list(f) {
				edges = append(edges, object("from", t.str("id"), "to", id, "kind", f))
			}
		}
		var raw []json.RawMessage
		if t["dependencies"] != nil {
			checked(json.Unmarshal(t["dependencies"], &raw))
		}
		for _, r := range raw {
			var d event
			if json.Unmarshal(r, &d) != nil {
				var id string
				checked(json.Unmarshal(r, &id))
				d = object("kind", "code", "id", id)
			}
			edges = append(edges, object("from", t.str("id"), "to", d.str("id"), "kind", d.str("kind")))
		}
	}
	return object("nodes", items, "edges", edges)
}

func (p repository) panelHealth() (result string) {
	result = "null"
	defer func() { _ = recover() }()
	snapshot := p.health()
	// No paths, tokens, private explanations or worker prompts in the snapshot.
	rows := snapshot.rows("attention")
	for _, row := range rows {
		delete(row, "owner")
	}
	snapshot.put("attention", rows)
	return string(must(json.Marshal(snapshot)))
}
