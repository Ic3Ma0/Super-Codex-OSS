package rehearsal

import (
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func TestCompetingReservations(t *testing.T) {
	var pool Pool
	now := time.Unix(100, 0)
	h := Holder{"fixture", "a", "boot", "dir", 42, 42, 1}
	r := Reservation{h, "v", "sim", GiB, now.Add(time.Hour)}
	var winners atomic.Int32
	var token atomic.Uint64
	var wg sync.WaitGroup
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if id, _ := pool.Reserve(r, 40*GiB, GiB, false, now); id != 0 {
				winners.Add(1)
				token.Store(id)
			}
		}()
	}
	wg.Wait()
	if winners.Load() != 1 {
		t.Fatal("device double booked")
	}
	reused := h
	reused.Started++
	if pool.Release(token.Load(), reused) {
		t.Fatal("PID reuse")
	}
	if _, status := pool.Reserve(r, 40*GiB, GiB, false, r.Until); status == "reserved" {
		t.Fatal("expired")
	}
	next := r
	next.Until = r.Until.Add(time.Hour)
	if _, status := pool.Reserve(next, 40*GiB, GiB, false, r.Until); status != "verify" {
		t.Fatal(status)
	}
	if !pool.Release(token.Load(), h) {
		t.Fatal("owner")
	}
	if id, _ := pool.Reserve(r, 15*GiB, GiB, false, now); id != 0 {
		t.Fatal("low disk")
	}
	if id, _ := pool.Reserve(r, 40*GiB, GiB, false, now); id <= token.Load() || pool.Release(token.Load(), h) {
		t.Fatal("stale release")
	}
}
func TestProtectedInventory(t *testing.T) {
	a := Inventory{"v/inode", "v/inode", "worktree", 8 * 24 * time.Hour, true, true, true, true, true, true, true, true, true, true, 3}
	if a.Preview() != "preview_archive" {
		t.Fatal("no positive")
	}
	for _, change := range []func(*Inventory){
		func(i *Inventory) { i.Observed = "replaced" }, func(i *Inventory) { i.SelfManaged = false }, func(i *Inventory) { i.Authorized = false },
		func(i *Inventory) { i.NoUsers = false }, func(i *Inventory) { i.NoPrivateFiles = false }, func(i *Inventory) { i.NoNestedRepo = false },
		func(i *Inventory) { i.NoLinks = false }, func(i *Inventory) { i.Recoverable = false }, func(i *Inventory) { i.NoPendingEvidence = false },
		func(i *Inventory) { i.NoReferences = false }, func(i *Inventory) { i.RegisteredAfterOptIn = false }, func(i *Inventory) { i.SpareTrees = 2 },
	} {
		b := a
		change(&b)
		if b.Preview() != "protect" {
			t.Fatal(b)
		}
	}
}
