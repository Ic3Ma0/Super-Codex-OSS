package main

import "testing"

func TestIndependentDirectReceipt(t *testing.T) {
	for _, field := range []string{"submitted", "success", "hostId", "status", "accepted", "clientUserMessageId", "nested", "duplicate"} {
		t.Run(field, func(t *testing.T) {
			p, f, dir := fixture(t)
			reservedJob(p, dir)
			reply := object("turn", object("id", "reported", "status", "completed"))
			switch field {
			case "nested":
				reply.put("turn", object("id", "reported", "status", "completed", "success", false))
			case "hostId":
				reply.put("hostId", "other")
			case "status":
				reply.put("status", "failed")
			case "duplicate":
				s := p.open()
				old := object("id", "old", "state", "done", "thread", "worker", "turn_id", "reported", "event_id", 5, "acked", true)
				s.save(old)
				s.close()
			default:
				reply.put(field, false)
			}
			f.reply = reply
			output := p.send("job", nil, "")
			t.Logf("%s", canonical(output))
			if output.str("delivery") != "uncertain" || !p.send("job", nil, "").flag("skipped") || f.sent != 1 {
				t.Fatalf("contradiction accepted or repeated: %s", canonical(output))
			}
		})
	}
}
