// boardsearch reads the local index only. The caller verifies evidence and permissions.
package main

import (
	"context"
	"crypto/sha256"
	"database/sql"
	_ "embed"
	"encoding/json"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"time"

	_ "modernc.org/sqlite"
)

//go:embed query.sql
var searchSQL string

type Result struct {
	Plan     string   `json:"plan"`
	Revision int64    `json:"revision"`
	IDs      []string `json:"ids"`
}

func search(ctx context.Context, path string, request []byte) (Result, error) {
	result := Result{IDs: []string{}, Plan: fmt.Sprintf("%x", sha256.Sum256([]byte(searchSQL)))}
	if !json.Valid(request) {
		return result, fmt.Errorf("invalid query")
	}
	abs, err := filepath.Abs(path)
	if err != nil {
		return result, err
	}
	u := url.URL{Scheme: "file", Path: abs, RawQuery: "mode=ro&_pragma=query_only(1)&_pragma=busy_timeout(20)"}
	db, err := sql.Open("sqlite", u.String())
	if err != nil {
		return result, err
	}
	defer db.Close()
	tx, err := db.BeginTx(ctx, &sql.TxOptions{ReadOnly: true})
	if err != nil {
		return result, err
	}
	defer tx.Rollback()
	err = tx.QueryRowContext(ctx, `SELECT revision FROM kb_meta WHERE version=1 AND NOT EXISTS(SELECT 1 FROM kb_dirty)
 AND (SELECT count(*) FROM sqlite_master WHERE type='trigger' AND name IN ('kb_add','kb_edit','kb_remove'))=3`).Scan(&result.Revision)
	if err != nil {
		return result, err
	}
	rows, err := tx.QueryContext(ctx, searchSQL, string(request))
	if err != nil {
		return result, err
	}
	defer rows.Close()
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			return result, err
		}
		result.IDs = append(result.IDs, id)
	}
	return result, rows.Err()
}
func main() {
	if len(os.Args) > 1 && os.Args[1] == "core" {
		os.Exit(cli(os.Args[2:]))
	}
	if filepath.Base(os.Args[0]) == "super-codex" {
		os.Exit(cli(os.Args[1:]))
	}
	if len(os.Args) >= 4 {
		if err := native(); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		return
	}
	if len(os.Args) != 2 {
		fmt.Fprintln(os.Stderr, "boardsearch DB < request.json")
		os.Exit(2)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 150*time.Millisecond)
	defer cancel()
	data, err := io.ReadAll(io.LimitReader(os.Stdin, 65537))
	if err != nil || len(data) > 65536 {
		os.Exit(2)
	}
	result, err := search(ctx, os.Args[1], data)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	if json.NewEncoder(os.Stdout).Encode(result) != nil {
		os.Exit(1)
	}
}
