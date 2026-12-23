package main

import (
	"os"
	"path/filepath"
)

// A missing or replaced local database must not silently reset the holder
// serial or map a previously adopted rule to a different catalogue.
func privateStore(name string, create bool) string {
	dir := filepath.Join(must(os.UserHomeDir()), ".local", "share", "super-codex")
	if create {
		checked(os.MkdirAll(dir, 0700))
	}
	check(resolved(dir) == dir && must(os.Stat(dir)).Mode().Perm()&0077 == 0, "本机登记区需私有目录")
	path := filepath.Join(dir, name+".sqlite3")
	stamp := path + ".identity"
	if create && available(path) {
		check(available(stamp), "登记区曾存在，禁止创建空库替代")
		checked(must(os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_RDWR, 0600)).Close())
		f := must(os.OpenFile(stamp, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600))
		defer f.Close()
		must(f.WriteString(generation(path)))
		checked(f.Sync())
	}
	check(regular(path) && must(os.Stat(path)).Mode().Perm()&0077 == 0, "登记区失联")
	check(regular(stamp) && string(must(os.ReadFile(stamp))) == generation(path), "登记区已移动或被替换，须核实恢复点")
	return path
}
