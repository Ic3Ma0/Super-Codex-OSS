package main

import "testing"

func TestVotes(t *testing.T) {
	for raw, want := range map[string]string{
		`{"threadId":"w","turnId":"a"}`:                                                               "accepted",
		`{"threadId":"w","submitted":false}`:                                                          "failed",
		`{"threadId":"w","turnId":"old"}`:                                                             "unknown",
		`{"threadId":"w","turnId":"a","submitted":false}`:                                             "unknown",
		`{"threadId":"w","turnId":"a","turnId":"b"}`:                                                  "unknown",
		`{"threadId":"w","content":[{"type":"text","text":"{\"threadId\":\"w\",\"turnId\":\"a\"}"}]}`: "accepted",
		`{"structuredContent":{"threadId":"w","turnId":"a"},"content":[{"type":"text","text":"{\"threadId\":\"w\",\"turnId\":\"b\"}"}]}`: "unknown",
	} {
		if got := outcome([]byte(raw), "w", "old"); got.result != want {
			t.Fatal(raw, got)
		}
	}
	dup := outcome([]byte(`{"threadId":"w","turnId":"a","turnId":"b"}`), "w", "old")
	if len(dup.seen) != 2 {
		t.Fatal(dup)
	}
}
