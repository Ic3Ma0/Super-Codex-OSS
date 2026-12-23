package rehearsal

import "errors"

// No free-text payload crosses the project boundary. Catalogue entries can
// be enabled independently and never convey project permissions.
type Principle uint8

const (
	CheckReceiptOwner Principle = iota + 1
	VerifyCurrentTree
	VerifyDayBoundary
)

type Lesson struct {
	Principle              Principle
	Revision               uint64
	Parent, ParentRevision uint64
	SourceSample           [32]byte
	Withdrawn              bool
}
type Registry map[uint64]Lesson
type Validation struct {
	Sample                                                         [32]byte
	ReproducedWithout, PreventedWith, ControlPassed, ProjectAllows bool
}

func (r Registry) Eligible(key, revision uint64, v Validation) bool {
	seen := map[uint64]bool{}
	if key == 0 || v.Sample == [32]byte{} || !v.ProjectAllows || !v.ReproducedWithout || !v.PreventedWith || !v.ControlPassed {
		return false
	}
	var rule Principle
	for key != 0 {
		l, ok := r[key]
		if !ok || seen[key] || l.Withdrawn || l.Revision == 0 || l.Revision != revision || l.Principle < CheckReceiptOwner || l.Principle > VerifyDayBoundary || rule != 0 && l.Principle != rule || l.SourceSample == [32]byte{} || l.SourceSample == v.Sample {
			return false
		}
		seen[key] = true
		rule = l.Principle
		key, revision = l.Parent, l.ParentRevision
	}
	return revision == 0
}
func (r Registry) Derive(source, revision, target uint64, v Validation) error {
	if _, exists := r[target]; target == 0 || exists || !r.Eligible(source, revision, v) {
		return errors.New("local rules only")
	}
	r[target] = Lesson{r[source].Principle, 1, source, revision, v.Sample, false}
	return nil
}
