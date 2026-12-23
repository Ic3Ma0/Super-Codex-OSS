package rehearsal

import "testing"

func TestWithdrawAtConsumption(t *testing.T) {
	r := Registry{1: {Principle: CheckReceiptOwner, Revision: 1, SourceSample: [32]byte{1}}}
	v := Validation{[32]byte{2}, true, true, true, true}
	if err := r.Derive(1, 1, 2, v); err != nil {
		t.Fatal(err)
	}
	if r.Eligible(2, 1, v) {
		t.Fatal("reused sample")
	}
	v.Sample = [32]byte{3}
	if err := r.Derive(2, 1, 3, v); err != nil {
		t.Fatal(err)
	}
	v.Sample = [32]byte{4}
	if !r.Eligible(3, 1, v) {
		t.Fatal("valid held-out sample")
	}
	l := r[1]
	l.Withdrawn = true
	r[1] = l
	if r.Eligible(3, 1, v) {
		t.Fatal("stale index")
	}
	l.Withdrawn = false
	l.Revision++
	r[1] = l
	if r.Eligible(3, 1, v) {
		t.Fatal("replaced source")
	}
	delete(r, 1)
	if r.Eligible(3, 1, v) {
		t.Fatal("offline source")
	}
}
