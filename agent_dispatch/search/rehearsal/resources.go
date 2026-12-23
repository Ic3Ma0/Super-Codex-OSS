package rehearsal

import (
	"sync"
	"time"
)

const GiB int64 = 1 << 30

type Holder struct {
	Project, Task, Boot, Directory string
	PID, Group                     int
	Started                        int64
}
type Reservation struct {
	Holder         Holder
	Volume, Device string
	Bytes          int64
	Until          time.Time
}
type Pool struct {
	mu     sync.Mutex
	serial uint64
	leases map[uint64]Reservation
}

// Expiry is a reason to verify the holder, never to steal its device.
func (p *Pool) Reserve(r Reservation, free, peak int64, pressure bool, now time.Time) (uint64, string) {
	p.mu.Lock()
	defer p.mu.Unlock()
	h := r.Holder
	if h.Project == "" || h.Task == "" || h.Boot == "" || h.Directory == "" || h.PID <= 0 || h.Group <= 0 || h.Started <= 0 || r.Volume == "" || r.Bytes <= 0 || !now.Before(r.Until) || peak <= 0 || free < r.Bytes || pressure {
		return 0, "wait"
	}
	available := free - r.Bytes
	for _, l := range p.leases {
		if r.Volume != l.Volume && (r.Device == "" || r.Device != l.Device) {
			continue
		}
		if !now.Before(l.Until) || l.Holder.Boot != r.Holder.Boot {
			return 0, "verify"
		}
		if r.Device != "" && l.Device == r.Device {
			return 0, "wait"
		}
		if l.Bytes > available {
			return 0, "wait"
		}
		available -= l.Bytes
	}
	if available < 15*GiB || available/2 < peak {
		return 0, "wait"
	}
	if p.leases == nil {
		p.leases = map[uint64]Reservation{}
	}
	p.serial++
	p.leases[p.serial] = r
	return p.serial, "reserved"
}
func (p *Pool) Release(id uint64, h Holder) bool {
	p.mu.Lock()
	defer p.mu.Unlock()
	l, ok := p.leases[id]
	if !ok || l.Holder != h {
		return false
	}
	delete(p.leases, id)
	return true
}

// Every protection check is positive evidence. Missing evidence protects.
type Inventory struct {
	Identity, Observed, Class                                                                                                                   string
	Age                                                                                                                                         time.Duration
	RegisteredAfterOptIn, SelfManaged, Authorized, NoUsers, NoReferences, NoPrivateFiles, NoLinks, NoNestedRepo, Recoverable, NoPendingEvidence bool
	SpareTrees                                                                                                                                  int
}

func (a Inventory) Preview() string {
	if a.Identity == "" || a.Identity != a.Observed || !a.RegisteredAfterOptIn || !a.SelfManaged || !a.Authorized || !a.NoUsers || !a.NoReferences || !a.NoPrivateFiles || !a.NoLinks || !a.NoNestedRepo || !a.Recoverable || !a.NoPendingEvidence {
		return "protect"
	}
	switch a.Class {
	case "rebuildable":
		if a.Age >= 48*time.Hour {
			return "preview_cache"
		}
	case "worktree":
		if a.Age >= 7*24*time.Hour && a.SpareTrees > 2 {
			return "preview_archive"
		}
	case "diagnostic":
		if a.Age >= 30*24*time.Hour {
			return "preview_diagnostic"
		}
	}
	return "protect"
}
