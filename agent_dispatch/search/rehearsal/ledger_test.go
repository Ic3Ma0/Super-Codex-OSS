package rehearsal

import (
	"database/sql"
	_ "modernc.org/sqlite"
	"path/filepath"
	"testing"
	"time"
)

func TestRestartAndUnconfirmedOwner(t *testing.T) {
	path := filepath.Join(t.TempDir(), "isolated.db")
	open := func() Ledger {
		db, err := sql.Open("sqlite", path)
		if err != nil {
			t.Fatal(err)
		}
		return Ledger{db}
	}
	l := open()
	now := time.Unix(100, 0)
	h := Holder{"a", "job", "boot", "dir", 42, 42, 11}
	r := Reservation{h, "disk", "sim", 5 * GiB, now.Add(time.Hour)}
	id, status, err := l.Admit(r, 25*GiB, GiB, false, now)
	if err != nil || status != "reserved" {
		t.Fatal(status, err)
	}
	if err = l.DB.Close(); err != nil {
		t.Fatal(err)
	}
	l = open()
	defer l.DB.Close()
	r.Holder.Project = "b"
	r.Device = "second"
	if result, readErr := l.Preview(r, 24*GiB, GiB, false, now); readErr != nil || result != "wait" {
		t.Fatal("ignored live holder", result, readErr)
	}
	if result, readErr := l.Preview(r, 40*GiB, GiB, false, now); readErr != nil || result != "reserved" {
		t.Fatal(result, readErr)
	}
	var serial uint64
	if err = l.DB.QueryRow("select serial from preview_pool").Scan(&serial); err != nil || serial != id {
		t.Fatal("preview consumed a serial", err)
	}
	if _, status, err = l.Admit(r, 24*GiB, GiB, false, now); err != nil || status != "wait" {
		t.Fatal("lost reservation", status, err)
	}
	r.Holder.Boot = "new"
	if _, status, err = l.Admit(r, 40*GiB, GiB, false, now); err != nil || status != "verify" {
		t.Fatal("reboot", status, err)
	}
	if l.Finish(id, r.Holder) == nil {
		t.Fatal("wrong owner")
	}
	if err = l.Finish(id, h); err != nil {
		t.Fatal(err)
	}
	token, status, err := l.Admit(r, 40*GiB, GiB, false, now)
	if err != nil || status != "reserved" || token <= id || l.Finish(id, h) == nil {
		t.Fatal("stale token", status, err)
	}
	if _, err = l.DB.Exec("update preview_pool set holders='null'"); err != nil {
		t.Fatal(err)
	}
	if token, status, err = l.Admit(r, 40*GiB, GiB, false, now); err == nil || status != "verify" || token != 0 {
		t.Fatal("corruption ignored")
	}
}
