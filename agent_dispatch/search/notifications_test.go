package main

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
)

func TestNotificationGates(t *testing.T) {
	dir := t.TempDir()
	item := event{}
	item.put("id", "job")
	item.put("state", "done")
	item.put("scope", []string{"src"})
	var messages []string
	send := func(title, body string) error {
		messages = append(messages, body)
		return errors.New("unknown submission")
	}
	fire := func() { notifyCommitted(dir, "agent", item, send) }
	fire()
	checked(os.WriteFile(filepath.Join(dir, "agent-notifications.enabled"), nil, 0600))
	for _, state := range []string{"running", "review", "blocked", "cancel"} {
		item.put("state", state)
		fire()
	}
	item.put("state", "done")
	item.put("exempt", "docs")
	fire()
	delete(item, "exempt")
	if len(messages) != 0 {
		t.Fatal(messages)
	}
	item.put("state", "blocked")
	item.put("needs_user", "授权？")
	fire()
	fire()
	item.put("state", "done")
	delete(item, "needs_user")
	fire()
	fire()
	if len(messages) != 2 || messages[0] != "job · 授权？" || messages[1] != "job" {
		t.Fatal(messages)
	}
}
