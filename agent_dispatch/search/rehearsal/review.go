package rehearsal

import (
	"crypto/sha256"
	"errors"
	"fmt"
	"time"
)

type Risk struct {
	Data, Permissions, Concurrency, Delivery, Recovery, Cleanup, MultipleSurfaces, ProductChoice, OutsideScope bool
	FailedRounds                                                                                               int
}

func (r Risk) Next() string {
	switch {
	case r.ProductChoice || r.OutsideScope:
		return "decision"
	case r.FailedRounds >= 2:
		return "investigate"
	case r.Data || r.Permissions || r.Concurrency || r.Delivery || r.Recovery || r.Cleanup:
		return "independent_review"
	case r.MultipleSurfaces || r.FailedRounds > 0:
		return "scenario_check"
	default:
		return "project_acceptance"
	}
}

// Only the brief is serializable in the first phase. Authentication and a
// separate read-only context must be provided by an authorized caller.
type Brief struct{ Requirement, Constraints, Base string }
type Grant struct {
	Owner, Reviewer, Task, Round string
	Until                        time.Time
	Revoked                      bool
}
type Review struct {
	grant          Grant
	brief          Brief
	counterexample string
	fingerprint    string
}
type Counterexample struct{ Trigger, Expected, Consequence string }
type Evidence struct {
	Head, Dependencies, IntegratedTree string
	NetDiff                            []byte
}
type Verdict struct{ Requirements, Quality, Experience string }

func digest(data []byte) string { return fmt.Sprintf("%x", sha256.Sum256(data)) }
func (r *Review) valid(g Grant, actor string, now time.Time) bool {
	return r.grant == g && !g.Revoked && g.Reviewer == actor && g.Owner != actor && now.Before(g.Until)
}

func Open(g Grant, b Brief, actor string, now time.Time) (*Review, error) {
	r := &Review{grant: g, brief: b}
	if g.Task == "" || g.Round == "" || g.Owner == "" || actor == "" || b.Requirement == "" || b.Base == "" || b.Constraints == "" || !r.valid(g, actor, now) {
		return nil, errors.New("review pending")
	}
	return r, nil
}
func (r *Review) Brief() Brief { return r.brief }
func (r *Review) Lock(g Grant, actor string, now time.Time, c Counterexample) error {
	if !r.valid(g, actor, now) || r.counterexample != "" || c.Trigger == "" || c.Expected == "" || c.Consequence == "" {
		return errors.New("invalid counterexample or authorization")
	}
	r.counterexample = digest([]byte(fmt.Sprintf("%q", c)))
	return nil
}
func (r *Review) signature(e Evidence) string {
	return digest([]byte(fmt.Sprintf("%q", []string{r.brief.Requirement, r.brief.Constraints, r.brief.Base, r.counterexample, e.Head, e.Dependencies, e.IntegratedTree, digest(e.NetDiff)})))
}
func (r *Review) Reveal(g Grant, actor string, now time.Time, e Evidence) ([]byte, error) {
	if !r.valid(g, actor, now) || r.counterexample == "" || e.Head == "" || len(e.NetDiff) == 0 || e.IntegratedTree == "" || e.Dependencies == "" {
		return nil, errors.New("evidence unavailable")
	}
	key := r.signature(e)
	if r.fingerprint != "" && key != r.fingerprint {
		return nil, errors.New("evidence changed")
	}
	r.fingerprint = key
	return append([]byte(nil), e.NetDiff...), nil
}

func (r *Review) Check(g Grant, actor string, now time.Time, b Brief, e Evidence, v Verdict) string {
	if !r.valid(g, actor, now) || b != r.brief || r.signature(e) != r.fingerprint {
		return "pending"
	}
	if v.Requirements == "violation" || v.Quality == "violation" || v.Experience == "violation" {
		return "repair"
	}
	for _, result := range []string{v.Requirements, v.Quality, v.Experience} {
		if result != "verified" {
			return "pending"
		}
	}
	return "project_acceptance"
}
