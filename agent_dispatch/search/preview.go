package main

import (
	"crypto/sha256"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"syscall"
	"time"

	"local/super-codex/boardsearch/rehearsal"
)

// Only explicitly listed future per-project artifacts can be estimated.
// This command has no execution mode. An affirmative match is not authority.
func (p repository) preview() event {
	pin := p.pilot()
	check(pin.str("resources") != "off" && pin != nil, "资源预演未配置")
	now := time.Now()
	limit, bytes := pin.num("max_items"), pin.num("max_bytes")
	enabled := pin.num("policy_version") > 0 && pin.num("valid_until") > now.Unix() && string(pin["paused"]) == "false" && string(pin["revoked"]) == "false" && limit > 0 && bytes > 0
	items := []event{}
	identities, paths := map[string]int{}, map[string]int{}
	for _, r := range pin.rows("inventory") {
		identities[r.str("identity")]++
		paths[r.str("path")]++
	}
	var selected, estimate int64
	for _, r := range pin.rows("inventory") {
		id := r.str("identity")
		row := object("identity", id, "decision", "protect", "reason", "unknown", "bytes", nil, "released_bytes", 0)
		items = append(items, row)
		if !enabled {
			row.put("reason", "paused_or_expired")
			continue
		}
		name := r.str("path")
		if !filepath.IsLocal(name) || filepath.Clean(name) != name || !turnRE.MatchString(name) || id == "" || identities[id] != 1 || paths[name] != 1 {
			continue
		}
		root := filepath.Join(p.common, "super-codex-artifacts", name)
		st, err := os.Lstat(root)
		if os.IsNotExist(err) {
			row.put("reason", "missing")
			continue
		}
		if err != nil || !st.IsDir() || resolved(root) != root || generation(root) != id {
			row.put("reason", "replaced")
			continue
		}
		if r.str("class") != "rebuildable" {
			row.put("reason", "separate_archive_proof_required")
			continue
		}
		proofs := r.obj("file_proofs")
		if len(proofs) == 0 || len(proofs) != len(r.list("rebuildable_files")) {
			row.put("reason", "unverified_files")
			continue
		}
		var size int64
		last := st.ModTime()
		count := 0
		err = filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
			if err != nil {
				return err
			}
			info, err := d.Info()
			if err != nil {
				return err
			}
			if info.ModTime().After(last) {
				last = info.ModTime()
			}
			if path == root {
				return nil
			}
			if d.IsDir() || !info.Mode().IsRegular() || info.Sys().(*syscall.Stat_t).Nlink != 1 || !slices.Contains([]string{".o", ".d"}, filepath.Ext(path)) || !slices.Contains(r.list("rebuildable_files"), d.Name()) {
				return fmt.Errorf("private or nested")
			}
			if info.Size() > bytes-size || !matchesArtifact(path, info, proofs.str(d.Name())) {
				return fmt.Errorf("artifact changed or over budget")
			}
			count++
			size += info.Size()
			return nil
		})
		if err != nil || count == 0 || count != len(r.list("rebuildable_files")) {
			row.put("reason", "private_or_unknown_files")
			continue
		}
		after, err := os.Lstat(root)
		if err != nil || !os.SameFile(st, after) || !st.ModTime().Equal(after.ModTime()) || resolved(root) != root {
			row.put("reason", "replaced")
			continue
		}
		row.put("bytes", size)
		age := now.Sub(last)
		if used := time.Unix(r.num("last_use"), 0); used.After(last) {
			age = now.Sub(used)
		}
		proof := rehearsal.Inventory{Identity: id, Observed: generation(root), Class: r.str("class"), Age: age,
			RegisteredAfterOptIn: pin.num("opt_in") > 0 && r.num("registered") >= pin.num("opt_in") && r.num("registered") <= r.num("last_use"),
			SelfManaged:          r.flag("managed"), Authorized: r.flag("authorized"), NoUsers: r.flag("no_users"), NoReferences: r.flag("no_refs"),
			NoPrivateFiles: true, NoLinks: true, NoNestedRepo: true, Recoverable: r.flag("rebuilt"), NoPendingEvidence: r.flag("resolved")}
		decision := proof.Preview()
		if decision == "protect" {
			row.put("reason", "incomplete_proof_or_active")
			continue
		}
		if selected >= limit || size > bytes-estimate {
			row.put("reason", "budget")
			continue
		}
		selected++
		estimate += size
		row.put("decision", decision)
		row.put("reason", "eligible_for_review")
	}
	return object("mode", "preview_only", "policy_version", pin.num("policy_version"), "valid_until", pin.num("valid_until"), "items", items, "selected", selected, "estimate_bytes", estimate, "released_bytes", 0, "isolated_bytes", nil, "soft_limit_bytes", 20*rehearsal.GiB)
}

// Verify the registered bytes, including replacements with the original mtime.
func matchesArtifact(path string, before fs.FileInfo, want string) bool {
	if len(want) != 64 {
		return false
	}
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return false
	}
	defer f.Close()
	opened, err := f.Stat()
	if err != nil || !os.SameFile(before, opened) || opened.Size() != before.Size() || !opened.Mode().IsRegular() {
		return false
	}
	h := sha256.New()
	n, err := io.CopyN(h, f, opened.Size())
	if err != nil || n != opened.Size() || fmt.Sprintf("%x", h.Sum(nil)) != want {
		return false
	}
	after, err := os.Lstat(path)
	return err == nil && os.SameFile(opened, after) && after.Size() == before.Size() && after.ModTime().Equal(before.ModTime()) && after.Sys().(*syscall.Stat_t).Nlink == 1
}
