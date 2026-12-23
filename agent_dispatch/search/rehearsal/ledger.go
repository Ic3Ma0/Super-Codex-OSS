package rehearsal

import (
	"database/sql"
	"encoding/json"
	"errors"
	"time"
)

// Ledger updates only the supplied database. It cannot signal processes or
// perform filesystem cleanup. All holders survive reopen.
type Ledger struct{ DB *sql.DB }

func (l Ledger) change(update func(*Pool) error) error {
	tx, err := l.DB.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	var created bool
	if err = tx.QueryRow("select exists(select 1 from sqlite_master where type='table' and name='preview_pool')").Scan(&created); err != nil {
		return err
	}
	if !created {
		var schema int
		if err = tx.QueryRow("pragma schema_version").Scan(&schema); err != nil || schema != 0 {
			return errors.New("missing lease history")
		}
		_, err = tx.Exec("create table preview_pool(id integer primary key check(id=1), serial integer not null, holders text not null); insert into preview_pool values(1,0,'{}')")
		if err != nil {
			return err
		}
	}
	_, err = tx.Exec("update preview_pool set serial=serial where id=1")
	if err != nil {
		return err
	}
	var p Pool
	if err = loadPool(tx, &p); err != nil {
		return err
	}
	if err = update(&p); err != nil {
		return err
	}
	data, err := json.Marshal(p.leases)
	if err != nil {
		return err
	}
	if _, err = tx.Exec("update preview_pool set serial=?, holders=? where id=1", p.serial, string(data)); err != nil {
		return err
	}
	return tx.Commit()
}

func (l Ledger) Admit(r Reservation, free, peak int64, pressure bool, now time.Time) (id uint64, status string, err error) {
	err = l.change(func(p *Pool) error {
		id, status = p.Reserve(r, free, peak, pressure, now)
		return nil
	})
	if err != nil {
		return 0, "verify", err
	}
	return
}

func (l Ledger) Finish(id uint64, owner Holder) error {
	return l.change(func(p *Pool) error {
		if !p.Release(id, owner) {
			return errors.New("unverified holder")
		}
		return nil
	})
}

// Preview reads a consistent snapshot without creating, refreshing or releasing
// any lease. The in-memory copy is discarded even when admission would pass.
func (l Ledger) Preview(r Reservation, free, peak int64, pressure bool, now time.Time) (string, error) {
	tx, err := l.DB.Begin()
	if err != nil {
		return "verify", err
	}
	defer tx.Rollback()
	var p Pool
	if err = loadPool(tx, &p); err != nil {
		return "verify", err
	}
	_, status := p.Reserve(r, free, peak, pressure, now)
	return status, nil
}

func loadPool(tx *sql.Tx, p *Pool) error {
	var err error
	var raw string
	if err = tx.QueryRow("select serial,holders from preview_pool where id=1").Scan(&p.serial, &raw); err != nil {
		return err
	}
	if err = json.Unmarshal([]byte(raw), &p.leases); err != nil || p.leases == nil {
		return errors.New("invalid lease snapshot")
	}
	for id, r := range p.leases {
		if id == 0 || id > p.serial || r.Volume == "" || r.Bytes <= 0 || r.Holder.Project == "" || r.Holder.Boot == "" || r.Holder.Directory == "" || r.Holder.PID <= 0 || r.Holder.Group <= 0 || r.Holder.Started <= 0 || r.Holder.Task == "" || r.Until.IsZero() {
			return errors.New("invalid lease")
		}
	}
	return nil
}
