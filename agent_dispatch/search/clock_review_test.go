package main

import (
	"testing"
	"time"

	"local/super-codex/boardsearch/rehearsal"
)

func TestGrantBeforeIssue(t *testing.T) {
	task := object("id", "a")
	record := reviewRecord{
		Grant:  rehearsal.Grant{Owner: "owner", Reviewer: "reader", Round: "r1", Task: "a", Until: time.Now().Add(365*24*time.Hour + 30*time.Minute)},
		Issuer: "manager", Subject: subject(task),
		Brief: rehearsal.Brief{Requirement: "goal", Constraints: "accept", Base: "base"},
	}
	stopped(t, func() { record.replay(task, "reader", role{Current: "manager"}) })
}

func TestLongIdleAndBootChange(t *testing.T) {
	var pool rehearsal.Pool
	start := time.Unix(1750000000, 0)
	original := rehearsal.Holder{Project: "fixture", Task: "j", Boot: "one", Directory: "work", PID: 12, Group: 12, Started: start.Unix()}
	req := rehearsal.Reservation{Holder: original, Volume: "fixture", Device: "mock", Bytes: 1024, Until: start.Add(time.Hour)}
	serial, res := pool.Reserve(req, 50*rehearsal.GiB, rehearsal.GiB, false, start)
	if res != "reserved" {
		t.Fatal(res)
	}
	for _, days := range []int{2, 365, 366} {
		now := start.AddDate(0, 0, days)
		req.Until = now.Add(time.Hour)
		req.Holder.Boot = "two"
		if _, status := pool.Reserve(req, 50*rehearsal.GiB, rehearsal.GiB, false, now); status != "verify" {
			t.Fatal(status)
		}
		if pool.Release(serial, req.Holder) {
			t.Fatal("reused PID claimed an old reservation")
		}
	}
	if !pool.Release(serial, original) {
		t.Fatal("original reservation lost")
	}
	item := rehearsal.Inventory{Identity: "new", Observed: "old", Class: "worktree", SpareTrees: 3,
		RegisteredAfterOptIn: true, SelfManaged: true, Authorized: true, NoUsers: true, NoReferences: true,
		NoPrivateFiles: true, NoLinks: true, NoNestedRepo: true, Recoverable: true, NoPendingEvidence: true}
	for _, h := range []int{-8760, 0, 48, 168, 720, 8760} {
		item.Age = time.Duration(h) * time.Hour
		if item.Preview() != "protect" {
			t.Fatal("replaced directory selected")
		}
	}
}

func TestReviewTimeWindow(t *testing.T) {
	start := time.Unix(1750000000, 0)
	r := reviewRecord{Grant: rehearsal.Grant{Until: start.Add(reviewLifetime)}}
	if r.validClock(start.Add(-1)) || !r.validClock(start) || !r.validClock(r.Grant.Until.Add(-1)) || r.validClock(r.Grant.Until) {
		t.Fatal("half-open grant window violated")
	}
	r.LastConfirmed = start.Add(10 * time.Minute)
	if r.validClock(start.Add(9*time.Minute)) || !r.validClock(r.LastConfirmed) || r.validClock(start.AddDate(1, 0, 0)) {
		t.Fatal("phase rollback or long idle accepted")
	}
}
