package main

import (
	"context"
	"crypto/sha256"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

func noticesEnabled(common, prefix string) bool {
	return regular(filepath.Join(common, prefix+"-notifications.enabled"))
}

func postNotice(title, body string) error {
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	const script = "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
	return exec.CommandContext(ctx, "/usr/bin/osascript", "-e", script, title, body).Run()
}

// Called after a successful commit only. A timeout is not proof of non-delivery.
func notifyCommitted(common, prefix string, t event, post func(string, string) error) string {
	if !noticesEnabled(common, prefix) {
		return "disabled"
	}
	key, q := t.str("id"), t.str("needs_user")
	var title, body string
	switch t.str("state") {
	case "done":
		// Mobile completions require its adapter's simulator checks.
		if prefix != "agent" || len(t.list("scope")) == 0 || t.str("exempt") != "" {
			return "disabled"
		}
		q = ""
		title, body = "Super-Codex · 已整合并验收", t.str("goal")
		if body == "" {
			body = key
		}
	case "blocked":
		if q == "" {
			return "disabled"
		}
		title, body = "Super-Codex · 需要你决定", key+" · "+q
		if prefix == "mobile" {
			title = "Mobile · 需要你决定"
		}
	default:
		return "disabled"
	}
	if v := t.str("decision_id"); v != "" {
		key += "\x00" + v
	} else if t["event_id"] != nil {
		key += "\x00" + string(t["event_id"])
	} else if v := t.str("dispatch_id"); v != "" {
		key += "\x00" + v
	}
	token := sha256.Sum256([]byte(key + "\x00" + q))
	path := filepath.Join(common, fmt.Sprintf("%s-notice-%x", prefix, token))
	f, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if os.IsExist(err) {
		return "unknown"
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "通知回执创建失败，任务状态已保存")
		return "unknown"
	}
	defer f.Close()
	if _, err = f.WriteString("pending\n"); err != nil || f.Sync() != nil {
		return "unknown"
	}
	text := []rune(strings.Join(strings.Fields(body), " "))
	if err := post(title, string(text[:min(len(text), 140)])); err != nil {
		fmt.Fprintln(f, "unconfirmed")
		fmt.Fprintln(os.Stderr, "系统通知未确认，任务状态已保存，请在执行会话说明")
		return "unknown"
	}
	fmt.Fprintln(f, "submitted")
	return "submitted"
}
