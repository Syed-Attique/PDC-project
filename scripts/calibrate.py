#!/usr/bin/env python3
"""Stage 4: measure steady-state throughput and choose experiment parameters.

Runs N = 1, 4, 8 for 60 s each (cooled start) and writes results/calibration.json:
  budget      fixed exec budget for experiment A, sized so N=1 takes ~3 min
  n_bc        process count for experiments B and C (8 unless N=4 is >10% faster)
  time_b/c    time limits for B and C
  sweep       sync intervals for C
usage: python3 scripts/calibrate.py
"""
import json

from common import RESULTS, cooldown, run_fuzz

SECONDS = 60
N_LIST = [1, 4, 8]
TARGET_N1_SECONDS = 180


def main() -> None:
    rates = {}
    for n in N_LIST:
        temp = cooldown()
        s = run_fuzz(RESULTS / "calibration" / f"n{n}", n, ["--time-limit", str(SECONDS), "--label", "calibration"],
                     timeout_s=SECONDS + 120, meta={"start_temp_c": temp})
        rates[n] = s["execs_per_s"]
        print(f"N={n}: {s['execs_per_s']:9.0f} execs/s  sync {s['sync_time_fraction']*100:4.1f}%  start {temp}°C", flush=True)

    budget = int(round(rates[1] * TARGET_N1_SECONDS / 500_000) * 500_000)
    n_bc = 4 if rates[4] > rates[8] * 1.10 else 8
    cal = {
        "execs_per_s": {str(n): r for n, r in rates.items()},
        "budget": budget,
        "n_bc": n_bc,
        "n_bc_reason": f"N=4 {rates[4]:.0f}/s vs N=8 {rates[8]:.0f}/s "
                       + ("(N=4 >10% faster → use 4)" if n_bc == 4 else "(→ keep locked N=8)"),
        "time_b": 300,
        "time_c": 180,
        "sweep": [1000, 10000, 100000],
        "trials": 3,
    }
    (RESULTS / "calibration.json").write_text(json.dumps(cal, indent=2))
    print(json.dumps(cal, indent=2))


if __name__ == "__main__":
    main()
