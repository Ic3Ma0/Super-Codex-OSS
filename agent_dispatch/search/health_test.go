package main

import (
	"path/filepath"
	"testing"
)

func TestReadOnlyHealthAndReusedCursor(t *testing.T) {
	p, _, dir := fixture(t)
	reservedJob(p, dir)
	original := p.health()
	db := must(writer(filepath.Join(p.common, "agent-dispatch.sqlite3")))
	defer db.Close()
	_, err := db.Exec("create index events_by_task on events(id)")
	checked(err)
	indexed := p.health()
	if original.str("marker") != indexed.str("marker") || !indexed.flag("events_index") {
		t.Fatal(indexed)
	}
	_, err = db.Exec("update events set data=json_set(data,'$.goal','restored')")
	checked(err)
	if original.str("marker") == p.health().str("marker") {
		t.Fatal("reused cursor")
	}
}
