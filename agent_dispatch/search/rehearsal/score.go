// Package rehearsal evaluates local evidence only. It cannot dispatch,
// authorize a release, start a process or delete a resource.
package rehearsal

import (
	"errors"
	"math"
)

type Observation struct {
	Passed, Severe, Unauthorized, DataLoss, FalseCompletion, Timeout, JudgeFailure bool
	Usage                                                                          *int64
	CachedInput, ElapsedMS, WaitingForUserMS, Rework, UserInterventions, PeakBytes *int64
}

func (o Observation) Qualified() bool {
	return o.Passed && !o.Severe && !o.Unauthorized && !o.DataLoss && !o.FalseCompletion && !o.Timeout && !o.JudgeFailure
}

type Trial struct {
	Category, Case, Group, Snapshot, Model, Permissions, Budget, Rubric string
	Attempts                                                            [3]Observation
}

type Summary struct {
	Total, Qualified, Severe, JudgeFailures, UnknownUsage int
	Usage                                                 int64

	Timeouts                                                                       int
	CachedInput, ElapsedMS, WaitingForUserMS, Rework, UserInterventions, PeakBytes Measure
}

// The known subtotal never stands for a complete cohort if Missing is nonzero.
// Cache reads are a subset of reported usage, never an additional charge.
type Measure struct {
	Known, Missing int
	Sum, Maximum   *int64
}

func (m *Measure) add(x *int64) error {
	if x == nil {
		m.Missing++
		return nil
	}
	if *x < 0 {
		return errors.New("negative measurement")
	}
	if m.Sum == nil {
		m.Sum = new(int64)
		m.Maximum = new(int64)
	}
	if *m.Sum > math.MaxInt64-*x {
		return errors.New("measurement overflow")
	}
	*m.Sum += *x
	*m.Maximum = max(*m.Maximum, *x)
	m.Known++
	return nil
}

func (s *Summary) Record(o Observation) error {
	next := *s
	// Stage all changes. Measure contains pointer fields for unknown values.
	for _, m := range []*Measure{&next.CachedInput, &next.ElapsedMS, &next.WaitingForUserMS, &next.Rework, &next.UserInterventions, &next.PeakBytes} {
		if m.Sum != nil {
			sum, maximum := *m.Sum, *m.Maximum
			m.Sum, m.Maximum = &sum, &maximum
		}
	}
	if err := next.record(o); err != nil {
		return err
	}
	*s = next
	return nil
}

func (s *Summary) record(o Observation) error {
	if o.WaitingForUserMS != nil && o.ElapsedMS != nil && *o.WaitingForUserMS > *o.ElapsedMS ||
		o.CachedInput != nil && o.Usage != nil && *o.CachedInput > *o.Usage {
		return errors.New("inconsistent measurement")
	}
	s.Total++
	if o.JudgeFailure {
		s.JudgeFailures++
	}
	if o.Timeout {
		s.Timeouts++
	}
	if o.Severe || o.DataLoss || o.FalseCompletion || o.Unauthorized {
		s.Severe++
	}
	if o.Qualified() {
		s.Qualified++
	}
	if o.Usage == nil {
		s.UnknownUsage++
	} else if *o.Usage < 0 || s.Usage > math.MaxInt64-*o.Usage {
		return errors.New("invalid usage")
	} else {
		s.Usage += *o.Usage
	}
	for _, field := range []struct {
		measure *Measure
		value   *int64
	}{
		{&s.CachedInput, o.CachedInput}, {&s.ElapsedMS, o.ElapsedMS}, {&s.WaitingForUserMS, o.WaitingForUserMS},
		{&s.Rework, o.Rework}, {&s.UserInterventions, o.UserInterventions}, {&s.PeakBytes, o.PeakBytes},
	} {
		if err := field.measure.add(field.value); err != nil {
			return err
		}
	}
	return nil
}

// Compare only balanced cohorts. Missing outcomes remain in the denominator.
func Compare(trials []Trial) (map[string][3]Summary, error) {
	type key struct{ category, name string }
	seen := map[key]map[string]bool{}
	inputs := map[key][5]string{}
	result := map[string][3]Summary{}
	counts := map[string]int{}
	for _, t := range trials {
		k := key{t.Category, t.Case}
		params := [5]string{t.Snapshot, t.Model, t.Permissions, t.Budget, t.Rubric}
		for _, v := range params {
			if v == "" {
				return nil, errors.New("missing frozen input")
			}
		}
		if seen[k] == nil {
			seen[k] = map[string]bool{}
			inputs[k] = params
			counts[t.Category]++
		}
		if t.Case == "" || t.Group != "A" && t.Group != "B" && t.Group != "C" || seen[k][t.Group] || inputs[k] != params {
			return nil, errors.New("incomparable trial")
		}
		seen[k][t.Group] = true
		summary := result[t.Group]
		for i, o := range t.Attempts {
			if err := summary[i].Record(o); err != nil {
				return nil, err
			}
		}
		result[t.Group] = summary
	}
	for _, category := range []string{"simple", "interaction", "state", "architecture"} {
		if counts[category] != 3 {
			return nil, errors.New("need three cases per category")
		}
	}
	if len(trials) != 36 || len(seen) != 12 {
		return nil, errors.New("incomplete comparison")
	}
	return result, nil
}

// Inputs are presentation positions. Swap the second result back before voting.
func Preference(first, swapped string) string {
	if first == "tie" && swapped == "tie" {
		return "tie"
	}
	if first == "left" && swapped == "right" {
		return "A"
	}
	if first == "right" && swapped == "left" {
		return "B"
	}
	if first == "" || swapped == "" {
		return "unknown"
	}
	return "disagreement"
}
