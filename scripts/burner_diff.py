"""Find addresses that follow the burner state.

Usage: python burner_diff.py off1.csv off2.csv on1.csv on2.csv

Two scans taken with the burner OFF and two with the burner ON. An address is a candidate when
it is identical in both OFF scans, identical in both ON scans, and differs between OFF and ON
(this filters out temperatures and counters, which change between scans in the same state).
Also prints addresses that differ between the two scans of one state (noise) for reference.
"""
import sys


def load(f):
    d = {}
    for line in open(f):
        line = line.strip()
        if line:
            p = line.split(",")
            d[p[0].upper()] = p[1].upper() if len(p) > 1 else ""
    return d


def main(files):
    off1, off2, on1, on2 = (load(f) for f in files)
    addrs = sorted(set(off1) | set(off2) | set(on1) | set(on2))
    noise_off = [a for a in addrs if off1.get(a) != off2.get(a)]
    noise_on = [a for a in addrs if on1.get(a) != on2.get(a)]
    print(f"noise in OFF scans: {len(noise_off)} addresses, in ON scans: {len(noise_on)} addresses")
    cands = [a for a in addrs
             if off1.get(a) == off2.get(a) and on1.get(a) == on2.get(a)
             and off1.get(a) != on1.get(a) and off1.get(a) not in (None, "")
             and on1.get(a) not in (None, "")]
    print(f"\ncandidates (stable per state, differ between states): {len(cands)}")
    for a in cands:
        print(f"  {a}: OFF={off1[a]}  ON={on1[a]}")
    return cands


if __name__ == "__main__":
    if len(sys.argv) != 5:
        raise SystemExit(__doc__)
    main(sys.argv[1:5])
