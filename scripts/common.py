"""Shared helpers for calibration and experiments: CPU cool-down + running one mpifuzz job."""
import json
import shutil
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "mpifuzz" / "target" / "release" / "mpifuzz"
SEEDS = ROOT / "build" / "seeds"
RESULTS = ROOT / "results"
PHYSICAL_CORES = 4  # i5-8250U: 4 cores / 8 hyperthreads


def cpu_temp() -> float | None:
    """CPU package temperature in °C (x86_pkg_temp), or None if unavailable."""
    for zone in Path("/sys/class/thermal").glob("thermal_zone*"):
        try:
            if (zone / "type").read_text().strip() == "x86_pkg_temp":
                return int((zone / "temp").read_text()) / 1000
        except OSError:
            pass
    return None


def cooldown(target_c: float = 60.0, min_s: float = 10.0, max_s: float = 90.0) -> float | None:
    """The laptop throttles when hot, which would skew throughput. Wait until the
    package is below target_c (at least min_s, at most max_s). Returns the start temperature."""
    start = time.time()
    time.sleep(min_s)
    while time.time() - start < max_s:
        t = cpu_temp()
        if t is None or t < target_c:
            break
        time.sleep(2)
    return cpu_temp()


def mpirun_cmd(nprocs: int, out: Path, extra: list[str]) -> list[str]:
    cmd = ["mpirun", "-np", str(nprocs)]
    if nprocs > PHYSICAL_CORES:
        cmd.append("--use-hwthread-cpus")  # OpenMPI only counts physical cores as slots
    return cmd + [str(BIN), "--seeds", str(SEEDS), "--out", str(out), *extra]


def run_fuzz(out: Path, nprocs: int, extra: list[str], timeout_s: float, meta: dict | None = None) -> dict:
    """Run one job into a fresh `out` dir. Returns summary.json (+ meta) or raises."""
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    cmd = mpirun_cmd(nprocs, out, extra)
    (out / "cmd.txt").write_text(" ".join(cmd) + "\n")
    with (out / "stdout.log").open("w") as log:
        subprocess.run(cmd, stdout=log, stderr=subprocess.DEVNULL, timeout=timeout_s, check=True, cwd=ROOT)
    summary = json.loads((out / "summary.json").read_text())
    if meta:
        summary.update(meta)
        (out / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary
