package main

import (
	"bufio"
	"encoding/json"
	"io"
	"slices"
	"strings"
	"time"
)

// Acceptance criteria are the ordered non-empty lines of the original brief.
// Preserve the single-criterion contract with its mandatory overall evidence.
func criteria(text string) []string {
	var result []string
	for _, line := range strings.Split(text, "\n") {
		if v := strings.TrimSpace(line); v != "" {
			result = append(result, v)
		}
	}
	return result
}

func (r reviewRecord) verifyChecks() {
	status := []string{"verified", "pending", "violation"}
	for _, v := range []string{r.Verdict.Quality, r.Verdict.Experience, r.Verdict.Requirements} {
		check(slices.Contains(status, v), "复核结论无效")
	}
	items := criteria(r.Brief.Constraints)
	if len(items) == 1 && len(r.Checks) == 0 {
		return
	}
	check(len(items) > 0 && len(items) == len(r.Checks), "须逐项提供验收证据")
	aggregate := "verified"
	for i, item := range r.Checks {
		v := item.str("status")
		check(len(item) == 3 && item.num("index") == int64(i+1) && slices.Contains(status, v) && strings.TrimSpace(item.str("evidence")) != "", "验收项序号、判断或证据不符")
		if v == "violation" || v == "pending" && aggregate == "verified" {
			aggregate = v
		}
	}
	check(aggregate == r.Verdict.Requirements, "需求结论与逐项证据不一致")
}

// One authorized session and two bounded JSON replies. Never execute a
// reviewer-provided command. Authentication and read isolation belong to
// the caller. No transaction or delivery lock spans a wait on the reviewer.
func (p repository) reviewChannel(key string, reader io.Reader, writer io.Writer) {
	input := bufio.NewScanner(reader)
	input.Buffer(nil, 1<<20)
	send := json.NewEncoder(writer)
	deadline := time.Now().Add(30 * time.Minute)
	receive := func() event {
		result := make(chan []byte, 1)
		go func() {
			if input.Scan() {
				result <- input.Bytes()
			} else {
				result <- nil
			}
		}()
		select {
		case raw := <-result:
			check(len(raw) > 0, "复核中断，保留待核回执")
			return desktopObject(raw)
		case <-time.After(time.Until(deadline)):
			panic("复核通道已到期，未自动重试")
		}
	}
	brief := p.assurance("brief", key, nil)
	check(brief.str("phase") == "briefed", "已开始复核，须核对原阶段，禁止另行重放")
	checked(send.Encode(brief))
	counter := receive()
	check(len(counter) == 3 && counter.str("trigger") != "" && counter.str("expected") != "" && counter.str("consequence") != "", "仅接受锁定反例")
	p.assurance("lock", key, counter)
	checked(send.Encode(p.assurance("reveal", key, nil)))
	checked(send.Encode(p.assurance("verdict", key, receive())))
}
