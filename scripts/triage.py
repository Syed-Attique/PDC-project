#!/usr/bin/env python3
"""Label every saved crash input with the planted bug it triggers, and compute
time-to-bug.

For each crash file listed in <run>/rank_*_crashes.csv:
  1. replay it with build/fzimg_repro (a normal ASan build, full symbolized report)
  2. read the ASan bug type + the first `handle_*` function in the stack trace
  3. map that to Bug 1-4

The earliest crash for each bug, across ALL ranks, is the global time-to-bug.
Many different crash inputs can be the same bug, so this is the real de-duplication.

usage: python3 scripts/triage.py results/<run> [results/<run2> ...]
writes <run>/bugs.json
"""
import csv
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPRO = ROOT / "build" / "fzimg_repro"

BUGS = {
    ("stack-buffer-overflow", "handle_text"): 1,
    ("heap-buffer-overflow", "handle_data_v1"): 2,
    ("heap-buffer-overflow", "handle_data_v2"): 3,
    ("heap-use-after-free", "handle_end"): 4,
}
ENV = {**os.environ, "ASAN_OPTIONS": "symbolize=1:detect_leaks=0"}
_cache: dict[str, tuple[int | None, str]] = {}


def classify(path: Path) -> tuple[int | None, str]:
    """Return (bug number or None, short signature) for one crash input."""
    key = str(path)
    if key not in _cache:
        out = subprocess.run([REPRO, path], capture_output=True, text=True, env=ENV, timeout=30).stderr
        kind = re.search(r"AddressSanitizer: ([a-z-]+)", out)
        func = re.search(r"#\d+ 0x[0-9a-f]+ in (handle_\w+)", out)
        sig = f"{kind.group(1) if kind else 'no-asan-report'}@{func.group(1) if func else '?'}"
        bug = BUGS.get((kind.group(1), func.group(1))) if kind and func else None
        _cache[key] = (bug, sig)
    return _cache[key]


def resolve(file: str, run: Path) -> Path:
    p = Path(file)
    for cand in (p, ROOT / p, run / p, run / "crashes" / p.parent.name / p.name):
        if cand.is_file():
            return cand
    raise FileNotFoundError(file)


def triage(run: Path) -> dict:
    first: dict[int, dict] = {}
    counts: dict[str, int] = {}
    for log in sorted(run.glob("rank_*_crashes.csv")):
        with log.open() as f:
            for row in csv.DictReader(f):
                bug, sig = classify(resolve(row["file"], run))
                counts[sig] = counts.get(sig, 0) + 1
                if bug is None:
                    continue
                t = float(row["elapsed_s"])
                if bug not in first or t < first[bug]["time_s"]:
                    first[bug] = {"time_s": t, "rank": int(row["rank"]), "local_execs": int(row["local_execs"]),
                                  "file": row["file"]}
    result = {
        "run": str(run),
        "bugs_found": sorted(first),
        "time_to_bug": {str(b): first[b] for b in sorted(first)},
        "crash_signatures": counts,
    }
    (run / "bugs.json").write_text(json.dumps(result, indent=2))
    return result


def main() -> None:
    if not REPRO.exists():
        sys.exit(f"{REPRO} missing; run `make target` first")
    for arg in sys.argv[1:]:
        r = triage(Path(arg))
        print(f"{r['run']}: bugs found {r['bugs_found'] or 'none'}")
        for b, info in r["time_to_bug"].items():
            print(f"  Bug {b}: {info['time_s']:8.2f}s  (rank {info['rank']}, {info['local_execs']} local execs)")
        for sig, n in sorted(r["crash_signatures"].items()):
            print(f"    {n:4d} x {sig}")


if __name__ == "__main__":
    main()
