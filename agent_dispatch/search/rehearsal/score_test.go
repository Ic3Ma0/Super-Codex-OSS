package rehearsal

import "testing"

func TestBalancedScoring(t *testing.T) {
	var data []Trial
	for _, cat := range []string{"simple", "interaction", "state", "architecture"} {
		for _, name := range []string{"1", "2", "3"} {
			for _, g := range []string{"A", "B", "C"} {
				data = append(data, Trial{cat, name, g, "rev", "model", "local", "equal", "frozen", [3]Observation{{Timeout: true}, {Passed: true, FalseCompletion: true}, {Passed: true}}})
			}
		}
	}
	s, e := Compare(data)
	if e != nil || s["A"][0].Total != 12 || s["B"][1].Qualified != 0 || s["C"][2].Qualified != 12 || s["A"][2].UnknownUsage != 12 {
		t.Fatal(s, e)
	}
	data[0].Budget = "extra"
	if _, e = Compare(data); e == nil {
		t.Fatal("budget drift")
	}
	if Preference("left", "left") != "disagreement" || Preference("left", "right") != "A" {
		t.Fatal("order bias")
	}
}

func TestMetricAccounting(t *testing.T) {
	var s Summary
	zero, cached, tokens, wait, elapsed := int64(0), int64(4), int64(15), int64(2), int64(7)
	if err := s.Record(Observation{Usage: &tokens, CachedInput: &cached, Rework: &zero, WaitingForUserMS: &wait, ElapsedMS: &elapsed}); err != nil {
		t.Fatal(err)
	}
	if err := s.Record(Observation{Timeout: true}); err != nil {
		t.Fatal(err)
	}
	if s.Total != 2 || s.Timeouts != 1 || s.Usage != 15 || s.UnknownUsage != 1 || *s.CachedInput.Sum != 4 || *s.Rework.Sum != 0 || s.Rework.Missing != 1 || s.PeakBytes.Sum != nil || *s.ElapsedMS.Maximum != 7 {
		t.Fatal(s)
	}
	for _, o := range []Observation{{ElapsedMS: &wait, WaitingForUserMS: &elapsed}, {Usage: &cached, CachedInput: &tokens}} {
		if s.Record(o) == nil {
			t.Fatal("inconsistent timing or cache count")
		}
	}
}
