#!/usr/bin/env python3
"""Find pulse phrases in a span (a reviewer's tool for long takes).

    python3 pipeline/segment.py work/<name> A B BPM [--sub 2] [--num 4] [--phase K] [--minbars 3] [-v]

Tracks beats from A to B (snapped to the nearest onsets) at BPM, picks the downbeat phase by bass
weight, then splits the per-bar tempo into tempo-homogeneous phrases (optimal segmentation) and
says which look steady. --sub 2 tracks at the eighth and keeps every other beat (use it when
syncopation pulls a quarter-level tracker onto off-beat accents). -v lists every beat.
--json prints the phrases as plan sections (with explicit beats) to paste into plan.json.
"""
import argparse
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import propose as P  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("wd")
    ap.add_argument("a", type=float)
    ap.add_argument("b", type=float)
    ap.add_argument("bpm", type=float)
    ap.add_argument("--sub", type=int, default=1)
    ap.add_argument("--num", type=int, default=4)
    ap.add_argument("--phase", type=int)
    ap.add_argument("--minbars", type=int, default=3)
    ap.add_argument("--pen", type=float, default=0.006, help="cost per extra phrase (higher = fewer phrases)")
    ap.add_argument("-v", action="store_true")
    ap.add_argument("--json", action="store_true")
    o = ap.parse_args()

    A = json.load(open(os.path.join(o.wd, "analysis.json")))
    nb = {n["id"]: n for n in A["notes"]}
    cl = A["clusters"]
    ct = np.array([c["t"] for c in cl])
    x = P.onset_strength(cl, nb, A["end"])
    snap = lambda t: float(ct[np.argmin(np.abs(ct - t))])  # noqa: E731
    a, b = snap(o.a), snap(o.b)

    def bassw(t):
        k = int(np.argmin(np.abs(ct - t)))
        if abs(ct[k] - t) > 0.06:
            return 0.0
        ns = [nb[i] for i in cl[k]["ids"]]
        return sum(n["vel"] for n in ns if n["pitch"] < 55) / 127 + 0.5 * (min(n["pitch"] for n in ns) < 48)

    tb = P.snap_beats_to_onsets(P.track_beats(x, a, b, o.bpm * o.sub), ct, 60 / (o.bpm * o.sub))
    if o.sub > 1:
        sp = [np.mean([bassw(t) for t in tb[p:-1:o.sub]]) for p in range(o.sub)]
        beats = list(tb[int(np.argmax(sp))::o.sub])
        q = float(np.median(np.diff(beats)))
        if b - beats[-1] > 0.75 * q:  # keep the span's end as the closing beat
            beats.append(b)
    else:
        beats = list(tb)
    m = o.num
    bw = [bassw(t) for t in beats]
    ph = [float(np.mean(bw[p::m])) for p in range(m)]
    phase = o.phase if o.phase is not None else int(np.argmax(ph))
    db = beats[phase::m]
    per = np.diff(beats)
    print(f"{a:.3f}..{b:.3f}  quarter bpm median {60 / np.median(per):.1f}  bass weight by beat "
          f"{[round(v, 2) for v in ph]} -> downbeat phase {phase}, first downbeat {db[0]:.3f}")
    if o.v:
        for i, t in enumerate(beats[:-1]):
            sup = "*" if np.min(np.abs(ct - t)) < 0.05 else " "
            bar = "  |" if (i - phase) % m == 0 else ""
            print(f"   {i:3d} {t:9.3f} {per[i] * 1000:5.0f}ms {60 / per[i]:6.1f} {sup} bass {bw[i]:.2f}{bar}")
    if len(db) < 2:
        return
    bt = np.array([60 * m / (db[i + 1] - db[i]) for i in range(len(db) - 1)])
    lt = np.log(bt)
    N = len(bt)
    best, arg = [0.0] + [1e18] * N, [-1] * (N + 1)
    for j in range(1, N + 1):
        for i in range(j):
            if j - i < o.minbars and not (i == 0 and j == N):
                continue
            seg = lt[i:j]
            c = best[i] + float(((seg - np.median(seg)) ** 2).sum()) + o.pen
            if c < best[j]:
                best[j], arg[j] = c, i
    segs, j = [], N
    while j > 0:
        segs.append((arg[j], j))
        j = arg[j]
    out = []
    for i, j in reversed(segs):
        sb = beats[phase + i * m: phase + j * m + 1]
        lr = np.log(np.diff(sb) / np.median(np.diff(sb)))
        sm = np.array([np.median(lr[max(0, k - 3):k + 4]) for k in range(len(lr))])
        sup = float(np.mean([np.min(np.abs(ct - t)) < 0.05 for t in sb]))
        spread = float(np.std(lt[i:j]))
        steady = spread < 0.045 and np.std(sm) < 0.05 and sup > 0.7
        bpm = 60 * m * (j - i) / (db[j] - db[i])
        print(f"  {db[i]:9.3f}-{db[j]:9.3f} {j - i:3d} bars {bpm:6.1f} bpm  spread {spread:.3f} "
              f"smooth {np.std(sm):.3f} support {sup:.2f} -> {'steady' if steady else 'rubato?'}   "
              + " ".join(f"{v:.0f}" for v in bt[i:j]))
        out.append(dict(start=round(db[i], 3), bpm_hint=round(bpm, 1), num=m, den=4,
                        mode="steady" if steady else "rubato", end_=round(db[j], 3),
                        beats=[round(t, 3) for t in sb]))
    if o.json:
        print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
