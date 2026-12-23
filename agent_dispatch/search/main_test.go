package main

import (
	"context"
	"database/sql"
	"os"
	"path/filepath"
	"sync"
	"testing"
)

func TestReadOnly(t *testing.T) {
	path := filepath.Join(t.TempDir(), "board #试点.db")
	req := []byte(`{"terms":{"标记":3},"tasks":["a"],"parents":[],"recent":false}`)
	if _, err := search(context.Background(), path, req); err == nil {
		t.Fatal("created missing database")
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatal(err)
	}
	db, err := sql.Open("sqlite", path)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	_, err = db.Exec("CREATE TABLE notes(id TEXT PRIMARY KEY,data TEXT);" + schema +
		`INSERT INTO kb_meta VALUES(1,4,'python');
 INSERT INTO kb_term VALUES('标记',1,'hand');
 INSERT INTO kb_edge VALUES('prior','depends','a');`)
	if err != nil {
		t.Fatal(err)
	}
	var fts int
	if err = db.QueryRow("SELECT sqlite_compileoption_used('ENABLE_FTS5')").Scan(&fts); err != nil {
		t.Fatal(err)
	}
	t.Log("FTS5", fts)
	var wg sync.WaitGroup
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			r, e := search(context.Background(), path, req)
			if e != nil || r.Revision != 4 || len(r.IDs) != 2 || r.IDs[0] != "hand" || r.IDs[1] != "prior" {
				t.Errorf("%+v %v", r, e)
			}
		}()
	}
	wg.Wait()
	if _, err = db.Exec("INSERT INTO notes VALUES('old','{}')"); err != nil {
		t.Fatal(err)
	}
	if _, err = search(context.Background(), path, req); err == nil {
		t.Fatal("stale index")
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err = search(ctx, path, req); err == nil {
		t.Fatal("deadline ignored")
	}
}
