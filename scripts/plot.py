#!/usr/bin/env python3
"""Stage 6: figures + LaTeX tables from the experiment results.

usage: .venv/bin/python scripts/plot.py [results_dir] [out_dir]
       defaults: results/  report/
writes <out>/figures/*.pdf|png and <out>/tables/*.tex
"""
import sys
import warnings
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RES = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "results"
OUT = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "report"
FIG, TAB = OUT / "figures", OUT / "tables"

# Reference palette (dataviz skill), light mode: categorical slots 1-2, text, grid.
BLUE, ORANGE = "#2a78d6", "#eb6834"
INK, INK2, MUTED, GRID = "#0b0b0b", "#52514e", "#8a8984", "#e4e3df"
SERIES = {"sync": BLUE, "nosync": ORANGE}
LABEL = {"sync": "Sync on", "nosync": "Sync off"}

plt.rcParams.update({
    "font.size": 9, "axes.titlesize": 10, "axes.labelsize": 9,
    "axes.edgecolor": MUTED, "axes.labelcolor": INK2, "axes.titlecolor": INK,
    "xtick.color": INK2, "ytick.color": INK2, "text.color": INK,
    "axes.grid": True, "axes.axisbelow": True, "grid.color": GRID, "grid.linewidth": 0.6,
    "axes.spines.top": False, "axes.spines.right": False,
    "legend.frameon": False, "lines.linewidth": 2, "savefig.dpi": 200,
    "pdf.fonttype": 42,
})


def save(fig, name: str) -> None:
    fig.tight_layout()
    for ext in ("pdf", "png"):
        fig.savefig(FIG / f"{name}.{ext}", bbox_inches="tight")
    plt.close(fig)
    print(f"  figures/{name}.pdf")


def pm(series: pd.Series, fmt: str = "{:.2f}") -> str:
    """'mean ± std' (std omitted when only one trial)."""
    m, s = series.mean(), series.std()
    return fmt.format(m) if np.isnan(s) else f"{fmt.format(m)} $\\pm$ {fmt.format(s)}"


def write_table(name: str, header: list[str], rows: list[list[str]], align: str) -> None:
    lines = [f"\\begin{{tabular}}{{{align}}}", "\\toprule", " & ".join(header) + " \\\\", "\\midrule"]
    lines += [" & ".join(r) + " \\\\" for r in rows]
    lines += ["\\bottomrule", "\\end{tabular}"]
    (TAB / f"{name}.tex").write_text("\n".join(lines) + "\n")
    print(f"  tables/{name}.tex")


# ── Experiment A: speedup, efficiency, where the time goes ───────────────────
def exp_a(df: pd.DataFrame) -> None:
    a = df[df.exp == "A"].copy()
    if a.empty:
        return
    base = a[a.nprocs == 1].set_index("trial").wall_time_s
    a["speedup"] = a.apply(lambda r: base.get(r.trial, np.nan) / r.wall_time_s, axis=1)
    a["efficiency"] = a.speedup / a.nprocs
    g = a.groupby("nprocs")
    ns = np.array(sorted(a.nprocs.unique()))

    # Speedup
    fig, ax = plt.subplots(figsize=(4.6, 3.2))
    ax.axvspan(4, 8.4, color=GRID, alpha=0.5, lw=0)
    ax.text(6.2, 0.6, "hyperthreads\n(4 physical cores)", ha="center", va="bottom", fontsize=8, color=INK2)
    ax.plot(ns, ns, ls="--", lw=1.2, color=MUTED)
    ax.text(ns[-1], ns[-1], " ideal", va="center", fontsize=8, color=INK2)
    ax.errorbar(ns, g.speedup.mean().loc[ns], yerr=g.speedup.std().loc[ns].fillna(0),
                color=BLUE, marker="o", ms=6, capsize=3, mec="white", mew=1.5)
    for n in ns:
        ax.annotate(f"{g.speedup.mean()[n]:.2f}×", (n, g.speedup.mean()[n]), textcoords="offset points",
                    xytext=(0, -14), ha="center", fontsize=8, color=INK)
    ax.set(xlabel="MPI processes (N)", ylabel=r"Speedup  $T_1\,/\,T_N$", xticks=ns, xlim=(0.6, 8.4), ylim=(0, 8.4))
    ax.set_title("Speedup for a fixed 5M-execution budget", loc="left")
    save(fig, "a_speedup")

    # Efficiency
    fig, ax = plt.subplots(figsize=(4.6, 3.0))
    ax.axhline(1, ls="--", lw=1.2, color=MUTED)
    ax.errorbar(ns, g.efficiency.mean().loc[ns], yerr=g.efficiency.std().loc[ns].fillna(0),
                color=BLUE, marker="o", ms=6, capsize=3, mec="white", mew=1.5)
    for n in ns:
        ax.annotate(f"{g.efficiency.mean()[n] * 100:.0f}%", (n, g.efficiency.mean()[n]),
                    textcoords="offset points", xytext=(0, 8), ha="center", fontsize=8)
    ax.set(xlabel="MPI processes (N)", ylabel="Parallel efficiency  (speedup / N)", xticks=ns, ylim=(0, 1.15))
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    ax.set_title("Parallel efficiency", loc="left")
    save(fig, "a_efficiency")

    # Where the time goes (stacked 100% bars)
    sync = g.sync_time_fraction.mean().loc[ns]
    fig, ax = plt.subplots(figsize=(4.6, 3.0))
    x = np.arange(len(ns))
    ax.bar(x, 1 - sync, width=0.6, color=BLUE, label="Fuzzing", edgecolor="white", linewidth=2)
    ax.bar(x, sync, bottom=1 - sync, width=0.6, color=ORANGE, label="Sync (exchange + merge + waiting)",
           edgecolor="white", linewidth=2)
    for xi, s in zip(x, sync):
        if s > 0.005:
            ax.text(xi, 1 - s / 2, f"{s * 100:.0f}%", ha="center", va="center", fontsize=8, color="white")
    ax.set(xticks=x, xticklabels=[f"N={n}" for n in ns], ylim=(0, 1), ylabel="Share of worker time")
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    ax.grid(axis="x", visible=False)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.14), ncol=2)
    ax.set_title("Where each worker's time goes", loc="left")
    save(fig, "a_time_split")

    rows = []
    for n in ns:
        r = a[a.nprocs == n]
        rows.append([str(n), pm(r.wall_time_s, "{:.1f}"), pm(r.speedup), pm(r.efficiency * 100, "{:.0f}") + "\\%",
                     pm(r.execs_per_s / 1000, "{:.1f}"), pm(r.sync_time_fraction * 100, "{:.1f}") + "\\%"])
    write_table("a_speedup", ["$N$", "Wall time (s)", "Speedup", "Efficiency", "kexec/s", "Sync time"], rows, "rrrrrr")


# ── Experiment B: sync on vs off ─────────────────────────────────────────────
def load_timelines(exp_dir: Path, config: str) -> list[pd.DataFrame]:
    return [pd.read_csv(p / "timeline.csv") for p in sorted(exp_dir.glob(f"{config}_t*")) if (p / "timeline.csv").exists()]


def exp_b(df: pd.DataFrame) -> None:
    b = df[df.exp == "B"]
    if b.empty:
        return
    limit = float(b.time_limit.max())
    grid = np.linspace(0, limit, 300)

    fig, ax = plt.subplots(figsize=(5.2, 3.2))
    for cfg in ("sync", "nosync"):
        curves = [np.interp(grid, t.elapsed_s, t.global_edges, left=np.nan) for t in load_timelines(RES / "B", cfg)]
        if not curves:
            continue
        c = np.vstack(curves)
        with warnings.catch_warnings():  # before the first epoch there is no data yet (NaN)
            warnings.simplefilter("ignore", RuntimeWarning)
            mean, lo, hi = np.nanmean(c, axis=0), np.nanmin(c, axis=0), np.nanmax(c, axis=0)
        ax.fill_between(grid, lo, hi, color=SERIES[cfg], alpha=0.15, lw=0)
        ax.plot(grid, mean, color=SERIES[cfg], label=LABEL[cfg])
        last = mean[~np.isnan(mean)][-1]
        ax.text(limit * 1.01, last, f"{LABEL[cfg]}: {last:.1f}", va="center", fontsize=8, color=INK)
    ax.set(xlabel="Wall-clock time (s)", ylabel="Global edges covered (of 55)", xlim=(0, limit))
    ax.legend(loc="lower right")
    n = int(b.nprocs.iloc[0])
    ax.set_title(f"Coverage over time, N={n} (mean, band = min–max of trials)", loc="left")
    save(fig, "b_coverage")

    # Time to each bug: dots per trial; not found → open marker at the limit
    fig, ax = plt.subplots(figsize=(5.2, 3.2))
    for k, cfg in enumerate(("sync", "nosync")):
        r = b[b.config == cfg]
        for bug in range(1, 5):
            vals = pd.to_numeric(r[f"bug{bug}_s"], errors="coerce")
            x = bug + (-0.12 if k == 0 else 0.12)
            found = vals.dropna()
            ax.scatter([x] * len(found), found.clip(lower=0.01), s=40, color=SERIES[cfg], edgecolor="white",
                       linewidth=1.5, zorder=3, label=LABEL[cfg] if bug == 1 else None)
            if vals.isna().any():
                ax.scatter([x], [limit], s=40, facecolor="white", edgecolor=SERIES[cfg], linewidth=1.5, zorder=3)
    # One combined "not found" note per bug, above the limit line (open markers = not found).
    for bug in range(1, 5):
        miss = {cfg: int(pd.to_numeric(b[b.config == cfg][f"bug{bug}_s"], errors="coerce").isna().sum())
                for cfg in ("sync", "nosync")}
        if any(miss.values()):
            total = {cfg: int((b.config == cfg).sum()) for cfg in miss}
            ax.text(bug, limit * 1.5, f"not found: on {miss['sync']}/{total['sync']}, off {miss['nosync']}/{total['nosync']}",
                    ha="center", va="bottom", fontsize=7, color=INK2)
    ax.set_yscale("log")
    ax.axhline(limit, ls=":", lw=1, color=MUTED)
    ax.set(xticks=range(1, 5), xticklabels=["Bug 1\neasy", "Bug 2\nmedium", "Bug 3\nhard", "Bug 4\ndeepest"],
           ylabel="Time to first crash (s, log)", ylim=(0.01, limit * 4))
    ax.text(0.55, limit / 1.5, f"time limit ({limit:.0f} s)", fontsize=7, color=INK2, va="top")
    ax.grid(axis="x", visible=False)
    ax.legend(loc="lower right")
    ax.set_title(f"Time to find each bug, N={n} (one dot per trial)", loc="left")
    save(fig, "b_time_to_bug")

    rows = []
    for cfg in ("sync", "nosync"):
        r = b[b.config == cfg]
        found4 = pd.to_numeric(r.bug4_s, errors="coerce").notna().sum()
        found3 = pd.to_numeric(r.bug3_s, errors="coerce").notna().sum()
        rows.append([LABEL[cfg], pm(r.execs_per_s / 1000, "{:.1f}"), pm(r.global_edges, "{:.1f}"),
                     pm(r.imported_total, "{:.0f}"), f"{found3}/{len(r)}", f"{found4}/{len(r)}",
                     pm(r.sync_time_fraction * 100, "{:.1f}") + "\\%"])
    write_table("b_sync", ["Mode", "kexec/s", "Edges", "Imported", "Bug 3", "Bug 4", "Sync time"], rows, "lrrrrrr")


# ── Experiment C: sync-interval sweep (small multiples, one axis each) ───────
def exp_c(df: pd.DataFrame) -> None:
    c = df[df.exp == "C"]
    if c.empty:
        return
    g = c.groupby("sync_interval")
    iv = np.array(sorted(c.sync_interval.unique()))
    panels = [("execs_per_s", 1 / 1000, "Throughput (kexec/s)"),
              ("sync_time_fraction", 100, "Sync time (% of worker time)"),
              ("global_edges", 1, "Global edges at end (of 55)")]
    fig, axes = plt.subplots(1, 3, figsize=(7.2, 2.6))
    for ax, (col, scale, title) in zip(axes, panels):
        m, s = g[col].mean().loc[iv] * scale, g[col].std().loc[iv].fillna(0) * scale
        ax.errorbar(iv, m, yerr=s, color=BLUE, marker="o", ms=6, capsize=3, mec="white", mew=1.5)
        ax.set_xscale("log")
        ax.set_xticks(iv, [f"{v:,}" for v in iv])
        ax.minorticks_off()
        ax.set_title(title, loc="left", fontsize=9)
        ax.set_xlabel("Sync interval (execs/rank)")
        lo, hi = ax.get_ylim()
        ax.set_ylim(min(0, lo) if col != "global_edges" else lo - 1, hi * 1.08 if col != "global_edges" else hi + 1)
    n = int(c.nprocs.iloc[0])
    fig.suptitle(f"Sync-interval tradeoff, N={n}, {int(c.time_limit.max())} s runs", x=0.01, ha="left", fontsize=10)
    save(fig, "c_sweep")

    rows = [[f"{v:,}", pm(c[c.sync_interval == v].execs_per_s / 1000, "{:.1f}"),
             pm(c[c.sync_interval == v].sync_time_fraction * 100, "{:.1f}") + "\\%",
             pm(c[c.sync_interval == v].global_edges, "{:.1f}"),
             pm(c[c.sync_interval == v].epochs, "{:.0f}")] for v in iv]
    write_table("c_sweep", ["Interval", "kexec/s", "Sync time", "Edges", "Epochs"], rows, "rrrrr")


def numbers(df: pd.DataFrame) -> None:
    """Key results as LaTeX macros (tables/numbers.tex), so the report text never drifts from the data."""
    m: dict[str, str] = {}
    words = {1: "One", 2: "Two", 4: "Four", 8: "Eight"}
    a = df[df.exp == "A"].copy()
    if not a.empty:
        base = a[a.nprocs == 1].set_index("trial").wall_time_s
        a["speedup"] = a.apply(lambda r: base.get(r.trial, np.nan) / r.wall_time_s, axis=1)
        for n, w in words.items():
            r = a[a.nprocs == n]
            if r.empty:
                continue
            m[f"Time{w}"] = f"{r.wall_time_s.mean():.1f}"
            m[f"Speedup{w}"] = f"{r.speedup.mean():.2f}"
            m[f"Eff{w}"] = f"{r.speedup.mean() / n * 100:.0f}"
            m[f"Rate{w}"] = f"{r.execs_per_s.mean() / 1000:.1f}"
            m[f"SyncFrac{w}"] = f"{r.sync_time_fraction.mean() * 100:.1f}"
        m["Budget"] = f"{int(a.budget.iloc[0]) / 1e6:.0f}"
        m["Trials"] = str(a.trial.nunique())
    b = df[df.exp == "B"]
    for cfg, w in (("sync", "Sync"), ("nosync", "NoSync")):
        r = b[b.config == cfg]
        if r.empty:
            continue
        m[f"BEdges{w}"] = f"{r.global_edges.mean():.1f}"
        m[f"BRate{w}"] = f"{r.execs_per_s.mean() / 1000:.1f}"
        m[f"BSyncFrac{w}"] = f"{r.sync_time_fraction.mean() * 100:.1f}"
        m[f"BImported{w}"] = f"{r.imported_total.mean():.0f}"
        m[f"BTrials{w}"] = str(len(r))
        for bug, bw in ((3, "Three"), (4, "Four")):
            t = pd.to_numeric(r[f"bug{bug}_s"], errors="coerce")
            m[f"BFound{bw}{w}"] = str(int(t.notna().sum()))
            m[f"BMedian{bw}{w}"] = f"{t.median():.1f}" if t.notna().any() else "--"
    if not b.empty:
        m["NBC"] = str(int(b.nprocs.iloc[0]))
        m["TimeB"] = f"{b.time_limit.max():.0f}"
    c = df[df.exp == "C"]
    for v in sorted(c.sync_interval.unique()):
        r = c[c.sync_interval == v]
        w = {1000: "Low", 10000: "Mid", 100000: "High"}.get(int(v), f"I{int(v)}")
        m[f"CRate{w}"] = f"{r.execs_per_s.mean() / 1000:.1f}"
        m[f"CSyncFrac{w}"] = f"{r.sync_time_fraction.mean() * 100:.1f}"
        m[f"CEdges{w}"] = f"{r.global_edges.mean():.1f}"
    if not c.empty:
        m["TimeC"] = f"{c.time_limit.max():.0f}"
    lines = ["% Generated by scripts/plot.py from results/all_runs.csv. Do not edit."]
    lines += [f"\\newcommand{{\\{k}}}{{{v}}}" for k, v in sorted(m.items())]
    (TAB / "numbers.tex").write_text("\n".join(lines) + "\n")
    print(f"  tables/numbers.tex ({len(m)} macros)")


def main() -> None:
    FIG.mkdir(parents=True, exist_ok=True)
    TAB.mkdir(parents=True, exist_ok=True)
    df = pd.read_csv(RES / "all_runs.csv")
    df["sync"] = df["sync"].astype(str) == "True"
    print(f"{len(df)} runs from {RES / 'all_runs.csv'}")
    exp_a(df)
    exp_b(df)
    exp_c(df)
    numbers(df)
    cal = RES / "calibration.json"
    if cal.exists():
        (TAB / "calibration.json").write_text(cal.read_text())


if __name__ == "__main__":
    main()
