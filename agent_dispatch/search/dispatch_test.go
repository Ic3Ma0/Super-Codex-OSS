package main

import "testing"

func TestDispatchRoute(t *testing.T) {
	zero, first, second := 0, 1, 2
	for _, tc := range []struct {
		r    routeInput
		want string
	}{
		{routeInput{Count: nil, Status: "idle"}, "人工核对"},
		{routeInput{Count: &first, Status: "unknown"}, "人工核对"},
		{routeInput{Count: &zero, Status: "busy"}, "分叉并行"},
		{routeInput{Count: &first, Status: "idle"}, "优先复用"},
		{routeInput{Count: &first, Status: "idle", Drift: true}, "同步后复用"},
		{routeInput{Count: &second, Status: "busy"}, "换班新建"},
		{routeInput{Count: &second, Status: "idle", Risk: true}, "人工核对"},
	} {
		if got := tc.r.choice(); got != tc.want {
			t.Fatal(got)
		}
	}
}
func TestDispatchEvidence(t *testing.T) {
	task := Task{State: "done", Goal: "调整星轨采样", Paths: []string{"tools/stellar_track.py"}}
	a := measure(task, []string{"tools/test_stellar_track.py"}, "星轨采样", false)
	if a.Score == 0 || len(a.Risks) != 0 || len(a.Modules) != 1 {
		t.Fatal(a)
	}
	a = measure(task, []string{"README.md"}, "星轨采样", false)
	if len(a.Risks) == 0 {
		t.Fatal(a)
	}
}
