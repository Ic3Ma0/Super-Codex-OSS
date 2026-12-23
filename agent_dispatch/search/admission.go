package main

import (
	"bufio"
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"time"

	"local/super-codex/boardsearch/rehearsal"
)

func observed(command string, args ...string) string {
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	c := exec.CommandContext(ctx, command, args...)
	c.Env = []string{"LC_ALL=C", "TZ=UTC"}
	return strings.TrimSpace(string(must(c.Output())))
}

func (p repository) reservation(key string, pin event) (rehearsal.Reservation, int64, bool) {
	root := p.root
	stat := must(os.Stat(root)).Sys().(*syscall.Stat_t)
	var fs syscall.Statfs_t
	checked(syscall.Statfs(root, &fs))
	free := int64(fs.Bavail) * int64(fs.Bsize)
	pid := os.Getpid()
	begun := must(time.Parse("Mon Jan _2 15:04:05 2006", observed("/bin/ps", "-p", strconv.Itoa(pid), "-o", "lstart=")))
	var boot string
	pressure := true
	if runtime.GOOS == "darwin" {
		boot = observed("/usr/sbin/sysctl", "-n", "kern.bootsessionuuid")
		pressure = observed("/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level") != "1"
	} else if runtime.GOOS == "linux" {
		boot = strings.TrimSpace(string(must(os.ReadFile("/proc/sys/kernel/random/boot_id"))))
		for _, line := range strings.Split(string(must(os.ReadFile("/proc/meminfo"))), "\n") {
			if strings.HasPrefix(line, "MemAvailable:") {
				pressure = must(strconv.ParseInt(strings.Fields(line)[1], 10, 64)) < pin.num("peak_bytes")/1024
			}
		}
	}
	holder := rehearsal.Holder{Project: generation(p.common), Task: fingerprint(key), Directory: generation(root), Boot: boot, PID: pid, Group: syscall.Getpgrp(), Started: begun.Unix()}
	return rehearsal.Reservation{Holder: holder, Bytes: pin.num("reserve_bytes"), Device: fingerprint(pin.str("device")), Volume: fmt.Sprint(stat.Dev), Until: time.Now().Add(time.Hour)}, free, pressure
}

// This guard only controls admission. It never signals a process or expires a
// previous holder automatically. The caller acquires the delivery lock next.
func (p repository) admit(key string) func() {
	pin := p.pilot()
	if pin.str("resources") != "enforce" {
		return func() {}
	}
	check(pin.str("device") != "" || p.prefix != "mobile", "缺少设备组")
	check(actor() != "" && key != "", "缺少任务身份")
	ledgerPath := filepath.Join(p.common, p.prefix+"-dispatch.sqlite3")
	db := must(ro(ledgerPath))
	defer db.Close()
	var raw string
	checked(db.QueryRow("select data from events where id=? order by rowid desc limit 1", key).Scan(&raw))
	t := desktopObject([]byte(raw))
	auth := must(control(db))
	check(actor() == t.str("thread") && auth.Current != actor() && auth.Pending == nil && t.str("id") == key, "资源归属待核")
	r, free, pressure := p.reservation(key, pin)
	if pin.str("device") == "" {
		r.Device = ""
	}
	path := privateStore("reservations", true)
	store := must(writer(path))
	defer store.Close()
	pool := rehearsal.Ledger{DB: store}
	token, status, err := pool.Admit(r, free, pin.num("peak_bytes"), pressure, time.Now())
	checked(err)
	check(status == "reserved", "资源等待 "+status)
	return func() {
		defer func() {
			if recover() != nil {
				fmt.Fprintln(os.Stderr, "预留归还待核，不重做交付")
			}
		}()
		db := must(writer(privateStore("reservations", false)))
		defer db.Close()
		checked((rehearsal.Ledger{DB: db}).Finish(token, r.Holder))
	}
}

func (p repository) hold(key string) {
	check(p.pilot().str("resources") == "enforce", "未启用资源预留")
	finish := p.admit(key)
	fmt.Println("reserved")
	// On an interrupted adapter pipe, retain the lease for reconciliation.
	line, err := bufio.NewReaderSize(os.Stdin, 32).ReadString('\n')
	check(err == nil && line == "finished\n", "持有者失联，保留预留待核")
	finish()
}

// Running the comparison must not initialize a registry, acquire the delivery
// lock or suppress an existing operation. Missing history stays unknown.
func (p repository) shadowAdmission(key string) (out event) {
	pin := p.pilot()
	check(pin.str("resources") == "shadow" || pin.str("resources") == "enforce", "资源预演未配置")
	check(key != "" && actor() != "", "缺少任务身份")
	db := must(ro(filepath.Join(p.common, p.prefix+"-dispatch.sqlite3")))
	defer db.Close()
	var raw string
	checked(db.QueryRow("select data from events where id=? order by rowid desc limit 1", key).Scan(&raw))
	t := desktopObject([]byte(raw))
	auth := must(control(db))
	check(t.str("id") == key && auth.Pending == nil && (actor() == auth.Current || actor() == t.str("thread")), "资源归属待核")
	out = object("task", key, "mode", "shadow", "decision", "verify", "reserved", false)
	defer func() {
		if recover() != nil {
			out.put("decision", "verify")
		}
	}()
	if pin.str("device") == "" && p.prefix == "mobile" {
		return out
	}
	r, free, pressure := p.reservation(key, pin)
	if pin.str("device") == "" {
		r.Device = ""
	}
	out.put("free_bytes", free)
	out.put("memory_pressure", pressure)
	out.put("requested_bytes", r.Bytes)
	local := must(ro(privateStore("reservations", false)))
	defer local.Close()
	status := must((rehearsal.Ledger{DB: local}).Preview(r, free, pin.num("peak_bytes"), pressure, time.Now()))
	if status == "reserved" {
		status = "would_reserve"
	}
	out.put("decision", status)
	return out
}
