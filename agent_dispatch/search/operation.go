package main

import (
	"database/sql"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strconv"

	"github.com/google/uuid"
)

// Legacy results remain readable but cannot prove who issued the request.
type operation struct {
	id, digest, task, action string
	before                   int64
}

func version(tx *sql.Tx, id string) int64 {
	var n int64
	checked(tx.QueryRow("select coalesce(max(rowid),0) from events where id=?", id).Scan(&n))
	return n
}

func beginOperation(tx *sql.Tx, p repository, id, action, request string, args any) (operation, event, error) {
	env := os.Getenv("CODEX_REQUEST_ID")
	if request == "" {
		request = env
	}
	if env != "" && request != env {
		return operation{}, nil, errors.New("请求号冲突")
	}
	if request == "" {
		request = uuid.NewString()
	}
	expected := os.Getenv("CODEX_EXPECTED_VERSION")
	op := operation{request, fingerprint(canonical([]any{generation(filepath.Join(p.common, p.prefix+"-dispatch.sqlite3")), id, action, actor(), must(os.Getwd()), args, expected})), id, action, version(tx, id)}
	_, err := tx.Exec(`create table if not exists request_receipts(request_id text primary key,result text not null);
 create table if not exists operation_bindings(request_id text primary key,digest text not null,task text,action text,before_version integer,after_version integer);
 create table if not exists operation_proofs(request_id text primary key,proof text not null)`)
	if err != nil {
		return op, nil, err
	}
	var result, digest string
	var after int64
	err = tx.QueryRow(`select r.result,coalesce(b.digest,''),coalesce(b.after_version,0) from request_receipts r left join operation_bindings b using(request_id) where r.request_id=?`, request).Scan(&result, &digest, &after)
	if err == nil {
		var stored, proof string
		err = tx.QueryRow("select e.data,p.proof from events e join operation_proofs p on p.request_id=? where e.id=? and e.rowid=?", request, id, after).Scan(&stored, &proof)
		if err != nil || after <= 0 || digest != op.digest || after > op.before || proof != fingerprint(stored+"\x00"+result) {
			return op, nil, errors.New("请求归属不符或历史回执待核")
		}
		var prior event
		if err = json.Unmarshal([]byte(result), &prior); err != nil {
			return op, nil, err
		}
		var currentRaw string
		if err = tx.QueryRow("select data from events where rowid=? and id=?", op.before, id).Scan(&currentRaw); err != nil {
			return op, nil, err
		}
		var current event
		if err = json.Unmarshal([]byte(currentRaw), &current); err != nil {
			return op, nil, err
		}
		if prior.str("id") != id || prior.str("dispatch_id") != current.str("dispatch_id") {
			return op, nil, errors.New("任务轮次已改变")
		}
		prior.put("current_state", current.str("state"))
		prior.put("replayed", true)
		prior.put("current_version", op.before)
		prior.put("result_version", after)
		for _, key := range []string{"request", "continue", "ticket", "wake", "dispatch", "standby", "native_token", "rotation", "review_token"} {
			delete(prior, key)
		}
		return op, prior, nil
	}
	if err != sql.ErrNoRows {
		return op, nil, err
	}
	if expected != "" && expected != strconv.FormatInt(op.before, 10) {
		return op, nil, errors.New("任务版本已变化")
	}
	return op, nil, nil
}

func (op operation) record(tx *sql.Tx, out event) error {
	raw, err := json.Marshal(out)
	if err != nil {
		return err
	}
	if _, err = tx.Exec("insert into request_receipts values(?,?)", op.id, string(raw)); err != nil {
		return err
	}
	after := version(tx, op.task)
	var stored string
	if err = tx.QueryRow("select data from events where id=? and rowid=?", op.task, after).Scan(&stored); err != nil {
		return err
	}
	if _, err = tx.Exec("insert into operation_proofs values(?,?)", op.id, fingerprint(stored+"\x00"+string(raw))); err != nil {
		return err
	}
	_, err = tx.Exec("insert into operation_bindings values(?,?,?,?,?,?)", op.id, op.digest, op.task, op.action, op.before, after)
	return err
}

func (s *session) startOperation(id, action string, o options) event {
	flags := map[string][]string{}
	for k, v := range o.flags {
		if k != "request-id" {
			flags[k] = v
		}
	}
	op, prior, err := beginOperation(s.tx, s.repository, id, action, o.get("request-id"), []any{o.pos, flags, s.observed})
	checked(err)
	s.operation = &op
	return prior
}
