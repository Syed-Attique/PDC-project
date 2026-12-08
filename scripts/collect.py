#!/usr/bin/env python3
"""Flatten every run (summary.json + bugs.json) into one CSV: results/all_runs.csv.

usage: python3 scripts/collect.py [results_dir]     (default: results/)
"""
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FIELDS = ["exp", "config", "trial", "nprocs", "sync", "sync_interval", "budget", "time_limit", "seed",
          "wall_time_s", "total_execs", "execs_per_s", "global_edges", "num_edges", "unique_crash_inputs",
          "imported_total", "epochs", "sync_time_fraction", "start_temp_c",
          "bug1_s", "bug2_s", "bug3_s", "bug4_s", "bugs_found"]


def main() -> None:
    base = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "results"
    rows = []
    for summary in sorted(base.glob("[ABC]/*/summary.json")):
        s = json.loads(summary.read_text())
        bugs_path = summary.parent / "bugs.json"
        bugs = json.loads(bugs_path.read_text()) if bugs_path.exists() else {"time_to_bug": {}, "bugs_found": []}
        row = {k: s.get(k, "") for k in FIELDS}
        for b in "1234":
            row[f"bug{b}_s"] = bugs["time_to_bug"].get(b, {}).get("time_s", "")
        row["bugs_found"] = " ".join(map(str, bugs["bugs_found"]))
        rows.append(row)
    out = base / "all_runs.csv"
    with out.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} runs → {out}")


if __name__ == "__main__":
    main()
