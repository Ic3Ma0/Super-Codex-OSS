// PATH entry point. A promoted writer always enters the verified dispatcher,
// even when smart routing is disabled. Legacy reads remain available before promotion.
package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"syscall"
)

// Pinned at build time with -ldflags -X.
var home, original, sha, writer string

func routed(args []string) bool {
	if len(args) >= 3 && args[0] == "--prefix" {
		args = args[2:]
	}
	if len(args) == 0 {
		return false
	}
	switch args[0] {
	case "--help", "health", "tasks", "list", "task-status", "brief", "inspection", "dependency-graph",
		"integration-plan", "integration-queue", "drift-diagnosis", "replan", "unread", "watch", "probe", "delta", "audit":
		return false
	}
	return true
}

func verify(path, digest string, executable bool) error {
	info, err := os.Lstat(path)
	if err != nil {
		return err
	}
	if !info.Mode().IsRegular() || (executable && info.Mode().Perm()&0111 == 0) {
		return fmt.Errorf("文件类型或执行权限异常 %s", path)
	}
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	current, err := f.Stat()
	if err != nil || !os.SameFile(info, current) {
		return fmt.Errorf("校验期间文件已变化 %s", path)
	}
	sum := sha256.New()
	if _, err := io.Copy(sum, f); err != nil {
		return err
	}
	if fmt.Sprintf("%x", sum.Sum(nil)) != digest {
		return fmt.Errorf("文件摘要不符 %s", path)
	}
	return nil
}

// Reject duplicate keys rather than letting two loaders disagree about
// which release is active. Other release metadata belongs to dispatch.py.
func object(raw []byte) (map[string]json.RawMessage, error) {
	d := json.NewDecoder(bytes.NewReader(raw))
	if tok, err := d.Token(); err != nil || tok != json.Delim('{') || !json.Valid(raw) {
		return nil, errors.New("智能路由清单格式无效")
	}
	fields := map[string]json.RawMessage{}
	for d.More() {
		tok, err := d.Token()
		key, ok := tok.(string)
		if err != nil || !ok || fields[key] != nil {
			return nil, errors.New("智能路由清单字段异常或重复")
		}
		var value json.RawMessage
		if err := d.Decode(&value); err != nil {
			return nil, err
		}
		fields[key] = value
	}
	return fields, nil
}

func enabled() (bool, error) {
	if !filepath.IsAbs(home) || filepath.Clean(home) != home {
		return false, errors.New("未固定主目录")
	}
	// A genuinely absent selection preserves the old command. A broken
	// symlink, unreadable file or incomplete selection must not fall back.
	marker := filepath.Join(home, ".git", "smart-routing", "active.json")
	if writer != "" {
		marker = filepath.Join(home, ".git", "writer-releases", "manifest.json")
	}
	for _, path := range []string{home, filepath.Join(home, ".git"), filepath.Dir(marker), marker} {
		info, err := os.Lstat(path)
		if os.IsNotExist(err) {
			if writer != "" {
				return false, errors.New("写入版本清单缺失，禁止降级")
			}
			return false, nil
		}
		if err != nil {
			return false, err
		}
		if (path != marker && !info.IsDir()) || (path == marker && !info.Mode().IsRegular()) {
			return false, errors.New("智能路由路径异常")
		}
	}
	raw, err := os.ReadFile(marker)
	if err != nil {
		return false, err
	}
	if writer != "" && fmt.Sprintf("%x", sha256.Sum256(raw)) != writer {
		return false, errors.New("写入版本清单变化，禁止降级")
	}
	release, err := object(raw)
	if err != nil {
		return false, err
	}
	sources, err := object(release["sources"])
	if err != nil {
		return false, err
	}
	for _, name := range []string{"dispatch.py", "agent_dispatch/__init__.py", "agent_dispatch/cli.py"} {
		if sources[name] == nil {
			return false, fmt.Errorf("入口源码未登记 %s", name)
		}
	}
	for name, value := range sources {
		var digest string
		if !filepath.IsLocal(name) || filepath.Clean(name) != name || json.Unmarshal(value, &digest) != nil {
			return false, errors.New("智能路由源码清单无效")
		}
		path := filepath.Join(home, name)
		if resolved, err := filepath.EvalSymlinks(path); err != nil || resolved != path {
			return false, fmt.Errorf("源码路径异常 %s", name)
		}
		if err := verify(path, digest, false); err != nil {
			return false, err
		}
	}
	entries, err := os.ReadDir(filepath.Join(home, "agent_dispatch"))
	if err != nil {
		return false, err
	}
	for _, entry := range entries {
		if strings.HasSuffix(entry.Name(), ".py") && sources["agent_dispatch/"+entry.Name()] == nil {
			return false, fmt.Errorf("源码未登记 %s", entry.Name())
		}
	}
	return true, nil
}

func launch() error {
	if !filepath.IsAbs(original) || filepath.Clean(original) != original || filepath.Base(original) != "super-codex" {
		return errors.New("未固定原生程序")
	}
	if err := verify(original, sha, true); err != nil {
		return err
	}
	args := os.Args[1:]
	if len(args) > 0 && args[0] == "core" {
		args = args[1:]
	}
	if writer != "" || routed(args) {
		on, err := enabled()
		if err != nil {
			return err
		}
		if on {
			const python = "/usr/bin/python3"
			return syscall.Exec(python, append([]string{python, "-B", filepath.Join(home, "dispatch.py")}, args...), os.Environ())
		}
	}
	return syscall.Exec(original, append([]string{original}, os.Args[1:]...), os.Environ())
}

func main() {
	if err := launch(); err != nil {
		fmt.Fprintln(os.Stderr, "super-codex:", err)
		os.Exit(1)
	}
}
