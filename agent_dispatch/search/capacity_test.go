package main

import (
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"testing"
	"time"
)

// Time from BEGIN IMMEDIATE acquisition through receipt and effect COMMIT.
// Exclude the caller's queue wait and report a synthetic hot-lock sample.
func TestMeasuredStatusTransaction(t *testing.T) {
	if os.Getenv("SC_CAPACITY") != "1" {
		t.Skip("bounded load exercise")
	}
	p, _, _ := fixture(t)
	db := must(writer(filepath.Join(p.common, "agent-dispatch.sqlite3")))
	defer db.Close()
	tx := must(db.Begin())
	must(tx.Exec("create index events_by_task on events(id);create index by_thread on events(json_extract(data,'$.thread'))"))
	for i := 0; i < 10000; i++ {
		id := strconv.Itoa(i)
		state := "done"
		if i%10 == 0 {
			state = "running"
		}
		checked(saveEvent(tx, object("id", id, "state", state, "thread", "worker"+strconv.Itoa(i%80), "dispatch_id", id)))
	}
	checked(tx.Commit())
	run := func(indexed bool) {
		times := []time.Duration{}
		for i := 0; i < 100; i++ {
			tx := must(db.Begin())
			start := time.Now()
			ctrl := must(control(tx))
			check(ctrl.Current == "boss", "wrong fixture")
			items := must(latest(tx))
			key := strconv.Itoa(i * 10)
			var target event
			for _, item := range items {
				if item.str("id") == key {
					target = item
					break
				}
			}
			req, _, err := beginOperation(tx, p, key, "blocked", "", []string{"", "choose", "test"})
			checked(err)
			target.put("state", "blocked")
			checked(saveEvent(tx, target))
			checked(queueEffect(tx, key, version(tx, key), "notice"))
			checked(req.record(tx, target))
			checked(tx.Commit())
			times = append(times, time.Since(start))
		}
		slices.Sort(times)
		fmt.Printf("indexed=%v n=%d p95=%s max=%s\n", indexed, len(times), times[94], times[99])
	}
	run(true)
	must(db.Exec("drop index events_by_task;drop index by_thread"))
	run(false)
}
