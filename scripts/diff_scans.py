"""python diff_scans.py a.csv b.csv           -> all differences
python diff_scans.py a1.csv a2.csv b.csv [c.csv ...]
                                           -> a1/a2 are two baselines (noise); for each further
                                              file shows addresses stable in a1/a2 that differ."""
import sys


def load(f):
    d = {}
    for line in open(f):
        line = line.strip()
        if line:
            p = line.split(",")
            d[p[0].upper()] = p[1] if len(p) > 1 else ""
    return d


if len(sys.argv) == 3:
    a, b = load(sys.argv[1]), load(sys.argv[2])
    for k in sorted(a):
        if a[k] != b.get(k):
            print(k, a[k], "->", b.get(k))
else:
    a1, a2 = load(sys.argv[1]), load(sys.argv[2])
    noise = {k for k in a1 if a1[k] != a2.get(k)}
    print("noise:", sorted(noise))
    for f in sys.argv[3:]:                      # every further file is a changed scan
        b = load(f)
        print("==", f)
        for k in sorted(a1):
            if k not in noise and a1[k] != b.get(k):
                print("candidate:", k, a1[k], "->", b.get(k))
