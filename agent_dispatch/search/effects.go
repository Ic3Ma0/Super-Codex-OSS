package main

import (
	"database/sql"
	"fmt"
	"os"
)

// A crash after reservation leaves unknown. Never automatically retry an
// external call, even if the caller did not receive its output.
func queueEffect(tx *sql.Tx, id string, n int64, kind string) error {
	_, err := tx.Exec("create table if not exists effects(task text,version integer,kind text,status text,primary key(task,version,kind))")
	if err != nil {
		return err
	}
	_, err = tx.Exec("insert into effects values(?,?,?,'pending')", id, n, kind)
	return err
}

func consumeEffect(db *sql.DB, id string, n int64, kind string, call func() string) {
	defer func() {
		if recover() != nil {
			fmt.Fprintln(os.Stderr, "已提交，后续动作待核", kind)
		}
	}()
	r := must(db.Exec(`update effects set status='unknown' where task=? and version=? and kind=? and status='pending'
            and exists (select 1 from events origin join events current on current.id=origin.id
                where origin.id=effects.task and origin.rowid=effects.version
                and current.rowid=(select max(rowid) from events where id=effects.task)
                and (current.rowid=origin.rowid or
                    (json_extract(origin.data,'$.state')='done' and json_extract(origin.data,'$.event_id')>0
                     and json_remove(origin.data,'$.acked','$.turn_id')=json_remove(current.data,'$.acked','$.turn_id'))))`, id, n, kind))
	if must(r.RowsAffected()) != 1 {
		return
	}
	status := call()
	_, err := db.Exec("update effects set status=? where task=? and version=? and kind=? and status='unknown'", status, id, n, kind)
	checked(err)
}
