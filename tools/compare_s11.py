#!/usr/bin/env python3
"""Compare S11 (several users at once) between runs, e.g. queue (parallel = 1) vs parallel (4).

    python tools/compare_s11.py runs/<run_queue> runs/<run_parallel>

Prints one table: for each number of users, what each user lives (wait, speed) and what the
board delivers in total, side by side for every run (decision D25).
"""
import json
import sys
from pathlib import Path


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    rows = []
    for run in sys.argv[1:]:
        s = json.loads((Path(run) / "summary.json").read_text(encoding="utf-8"))
        for x in s.get("s11") or []:
            rows.append((x["users"], str(x["server_parallel"]), x, Path(run).name))
    if not rows:
        sys.exit("No S11 data in those runs.")
    f = lambda v, nd=2: "—" if v is None else f"{v:.{nd}f}"
    print("| Users | Server parallel | Total (tok/s) | Per user (tok/s) | TTFT p50 · p95 (s) | Energy/answer (J) | Run |")
    print("| --- | --- | --- | --- | --- | --- | --- |")
    for users, par, x, run in sorted(rows, key=lambda r: (r[0], r[1])):
        print(f"| {users} | {par} | {f(x['aggregate_tps'])} | {f(x['user_tps'])} | "
              f"{f(x['ttft_p50_s'], 1)} · {f(x['ttft_p95_s'], 1)} | {f(x['energy_per_answer_j'], 1)} | {run} |")


if __name__ == "__main__":
    main()
