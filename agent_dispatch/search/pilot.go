package main

import (
	"os"
	"path/filepath"
	"slices"
)

// Only the verified launcher can associate the loaded adapter with the local
// policy snapshot. This is a drift check, not an OS security boundary.
func (p repository) pilot() event {
	path := filepath.Join(p.common, p.prefix+"-pilot.json")
	if _, err := os.Lstat(path); os.IsNotExist(err) {
		check(os.Getenv("SUPER_CODEX_PIN") == "", "项目配置已撤回")
		return nil
	}
	check(regular(path), "项目配置须核实")
	raw := must(os.ReadFile(path))
	pin := desktopObject(raw)
	release := pin.obj("release")
	check(string(pin["readonly"]) == "false" && fingerprint(string(raw)) == os.Getenv("SUPER_CODEX_PIN"), "项目配置待核，只读")
	check(release.str("prefix") == p.prefix && release.str("generation") == generation(filepath.Join(p.common, p.prefix+"-dispatch.sqlite3")) && release.str("core") == fingerprint(string(must(os.ReadFile(must(os.Executable()))))), "核心或台账已变化")
	for _, k := range []string{"routing", "review", "learning", "resources"} {
		check(slices.Contains([]string{"off", "shadow", "enforce"}, pin.str(k)), "配置不完整")
	}
	return pin
}
