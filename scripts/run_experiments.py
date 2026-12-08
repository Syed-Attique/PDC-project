#!/usr/bin/env python3
"""Stage 5: run the experiment matrix unattended (resumable).

  A  speedup     N ∈ {1,2,4,8}, fixed exec budget, sync on
  B  sync        N = n_bc, fixed time, sync on vs --no-sync   (paired seeds)
  C  sweep       N = n_bc, fixed time, sync interval ∈ sweep

Parameters come from results/calibration.json (run scripts/calibrate.py first).
Runs are ordered trial-major (all configs of trial 0, then trial 1, ...) so slow
thermal drift spreads evenly over configs instead of biasing one of them.
A run whose summary.json already exists is skipped, so re-running resumes.

usage:
  python3 scripts/run_experiments.py [--only A,B,C] [--trials 3] [--dry-run] [--mini]
  --mini  : 1 trial, tiny budgets, into results/mini/  (end-to-end smoke test)
"""
import argparse
import json
import subprocess
import sys
import time

from common import RESULTS, ROOT, cooldown, run_fuzz

COOLDOWN_EST_S = 25  # typical cool-down, for the ETA only


def matrix(cal: dict, trials: int, only: set[str], mini: bool) -> list[dict]:
    budget = cal["budget"] // 10 if mini else cal["budget"]
    time_b = 30 if mini else cal["time_b"]
    time_c = 20 if mini else cal["time_c"]
    n1_rate = cal["execs_per_s"]["1"]
    n_bc = cal["n_bc"]

    configs = []
    if "A" in only:
        for n in (1, 2, 4, 8):
            est = budget / (n1_rate * min(n, 4) * 0.7) if n > 1 else budget / n1_rate
            configs.append(dict(exp="A", name=f"n{n}", nprocs=n, est_s=est,
                                args=["--budget", str(budget), "--sync-interval", "5000"]))
    if "B" in only:
        for mode in ("sync", "nosync"):
            configs.append(dict(exp="B", name=mode, nprocs=n_bc, est_s=time_b,
                                args=["--time-limit", str(time_b)] + (["--no-sync"] if mode == "nosync" else [])))
    if "C" in only:
        for iv in cal["sweep"]:
            configs.append(dict(exp="C", name=f"i{iv}", nprocs=n_bc, est_s=time_c,
                                args=["--time-limit", str(time_c), "--sync-interval", str(iv)]))

    base = RESULTS / "mini" if mini else RESULTS
    runs = []
    for t in range(trials):
        for c in configs:
            runs.append({**c, "trial": t,
                         "out": base / c["exp"] / f"{c['name']}_t{t}",
                         "args": c["args"] + ["--seed", str(t + 1), "--label", c["exp"], "--trial", str(t)]})
    return runs


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="A,B,C")
    ap.add_argument("--trials", type=int)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--mini", action="store_true")
    a = ap.parse_args()

    cal_path = RESULTS / "calibration.json"
    if not cal_path.exists():
        sys.exit("results/calibration.json missing: run scripts/calibrate.py first")
    cal = json.loads(cal_path.read_text())
    trials = 1 if a.mini else (a.trials or cal["trials"])
    runs = matrix(cal, trials, set(a.only.split(",")), a.mini)

    todo = [r for r in runs if not (r["out"] / "summary.json").exists()]
    eta = sum(r["est_s"] + COOLDOWN_EST_S for r in todo)
    print(f"{len(runs)} runs, {len(todo)} to do, ETA ≈ {eta / 60:.0f} min "
          f"(budget={cal['budget']:,}, n_bc={cal['n_bc']}, trials={trials}{', MINI' if a.mini else ''})", flush=True)
    if a.dry_run:
        for r in runs:
            state = "done" if r not in todo else "todo"
            print(f"  [{state}] {r['exp']} {r['name']:<8} t{r['trial']}  N={r['nprocs']}  {' '.join(r['args'])}")
        return

    log = (RESULTS / ("mini_run_log.txt" if a.mini else "run_log.txt")).open("a")
    for i, r in enumerate(todo, 1):
        for attempt in (1, 2):
            temp = cooldown()
            t0 = time.time()
            try:
                s = run_fuzz(r["out"], r["nprocs"], r["args"], timeout_s=r["est_s"] * 3 + 300,
                             meta={"start_temp_c": temp, "config": r["name"], "exp": r["exp"]})
                subprocess.run([sys.executable, str(ROOT / "scripts" / "triage.py"), str(r["out"])],
                               check=True, capture_output=True)
                bugs = json.loads((r["out"] / "bugs.json").read_text())["bugs_found"]
                msg = (f"[{i}/{len(todo)}] {r['exp']} {r['name']} t{r['trial']}: {s['wall_time_s']:.0f}s "
                       f"{s['execs_per_s']:.0f}/s edges {s['global_edges']} bugs {bugs} "
                       f"sync {s['sync_time_fraction'] * 100:.1f}% start {temp}°C")
                break
            except Exception as e:  # noqa: BLE001 - keep the unattended run going
                msg = f"[{i}/{len(todo)}] {r['exp']} {r['name']} t{r['trial']} attempt {attempt} FAILED after {time.time() - t0:.0f}s: {e}"
                summary = r["out"] / "summary.json"
                if summary.exists():
                    summary.unlink()  # never leave a half-valid run behind
        print(msg, flush=True)
        log.write(msg + "\n")
        log.flush()


if __name__ == "__main__":
    main()
