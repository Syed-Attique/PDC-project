# Distributed Parallel Fuzzing with MPI

University Parallel & Distributed Computing (PDC) course project. A coverage-guided
fuzzer built on **LibAFL (Rust)** where each **MPI rank** is an independent fuzzing
worker. Workers share newly discovered inputs (corpus sync) and combine coverage and
crash results with MPI collectives. The deliverable is a **performance study**:
speedup and efficiency versus process count, and how much corpus sync helps.

The original proposal is `PDC_Project_Proposal.pdf`. Ignore its week-by-week timeline;
the scope below is what we actually build.

## Locked scope (do not change without the user's say-so)

- **Engine:** LibAFL 0.16.1 + rsmpi (`mpi` crate 0.8.2) on OpenMPI 5.
- **Target:** `target/fzimg.c`, a deliberately buggy toy image parser (stands in for libpng), built with SanitizerCoverage + ASan.
- **Platform:** one 8-core Linux machine via `mpirun` (distributed-memory model; a hostfile would make it multi-node).
- **Budget:** a fixed execution budget scaled down from the proposal's 200M so N=1 takes about 5–6 min. Set during calibration.
- **Experiments:**
  - A. Speedup and efficiency at N = 1, 2, 4, 8 (3 trials each, fixed exec budget)
  - B. Sync on vs off at N = 8 (coverage over time, time to each bug)
  - C. Sync-interval sweep, 3 values at N = 8

## Build plan / status

Detailed design for Phases 1–2 (API references, gotchas, done-criteria): `docs/PLAN.md`.
Key gotcha: ASan must run with `abort_on_error=1`, or LibAFL's fork executor treats every crash as a normal exit.

1. [x] Single-process LibAFL fuzzer (baseline): `build.rs` links fzimg.c; `InProcessForkExecutor`, `HitcountsMapObserver`, `MaxMapFeedback`, `CrashFeedback`, havoc mutations, `QueueScheduler`, `SimpleEventManager` (LibAFL's LLMP is NOT used; MPI replaces it).
2. [x] MPI layer: every `--sync-interval` execs → `Allgather`/`Allgatherv` new corpus entries → evaluate received inputs → `Allreduce(BOR)` coverage map → `Allreduce(SUM)` exec count → gather crashes on rank 0. `--no-sync` skips only the input exchange.
3. [x] Measurement: rank 0 writes a per-sync CSV (`time,total_execs,global_edges,crashes`) plus a summary JSON per run; `scripts/triage.py` labels crashes Bug 1–4 from ASan reports.
4. [x] Calibration: measure execs/s, choose the budget and time limits.
5. [x] `scripts/run_experiments.py`: runs the experiment matrix unattended.
6. [x] `scripts/plot.py`: speedup, efficiency, coverage over time, time to bug, interval sweep.
7. [x] Report.

Done so far: environment, target, Phases 1–3 (fuzzer + MPI sync + CSV/JSON output + `scripts/triage.py`).

## Implementation facts learned the hard way (don't undo these)

- **Executor:** `mpifuzz/src/executor.rs` is a custom *persistent* executor (one long-lived forked child runs many inputs over a pipe; re-fork only after a crash). LibAFL's `InProcessForkExecutor` forks per exec, and ASan makes fork ~12× slower (measured 5,157 → 431 execs/s), so we got ~190 execs/s. Persistent mode: ~30–40k execs/s per rank.
- `libafl_targets` needs feature **`pointer_maps`**, otherwise the pcguard hook ignores `EDGES_MAP_PTR` and writes to a private static (coverage stays empty → "No entries in corpus").
- `asan_opts.c` must be linked with **`+whole-archive`** (nothing references `__asan_default_options`, so the linker drops it).
- ASan **`quarantine_size_mb=1`, `malloc_context_size=0`**: the default 256 MB quarantine bloated RSS to ~577 MB and made every fork ~20 ms.
- OpenMPI's memory patcher segfaults under ASan: `main.rs` sets `OMPI_MCA_memory=^patcher` before `MPI_Init`.
- Zero-length `MPI_Allgatherv` errors in OpenMPI: `sync.rs` skips it when every count is 0 (all ranks see the same counts → no deadlock).
- The linker must be clang: `.cargo/config.toml` lives at the **repo root**, so cargo finds it from either directory.
- Machine: i5-8250U, **4 physical cores / 8 hyperthreads**, laptop that thermally throttles. `-np 8` needs `mpirun --use-hwthread-cpus`. Expect sub-linear 4→8 scaling, and let the CPU cool between experiment runs.
- `--max-stack-pow 3` (default) beats LibAFL's 7: fewer stacked mutations climb Bug 4's byte ladder better.
- Bug 4 is genuinely hard: N=8 with sync reaches 53/55 edges in 3 min. Sync on/off runs need ≈5 min.

## Final results (27 runs, 3 trials each; `results/all_runs.csv`, report in `report/report.pdf`)

- A, 5M-exec budget: N=1 183.8 s → speedup 1.89× (N=2), 2.54× (N=4), 3.74× (N=8); efficiency 94/64/47%; sync time 9/16/23%.
- B, N=8, 300 s: sync 53.0 edges vs no-sync 51.0; Bug 4 found only with sync (1/3, at 180 s).
- C, N=8, 180 s: interval 1k/10k/100k → 73/98/108 kexec/s, sync 39/17/13%, edges 51.0/50.0/53.3. Rare sync wins on this cheap target, so B (interval 5k) likely understates the sync benefit.
- Regenerate: `python3 scripts/collect.py && .venv/bin/python scripts/plot.py`, then build the PDF (report text uses macros from `report/tables/numbers.tex`).

## Earlier smoke tests

- N=1, 20 s: ~37k execs/s, Bugs 1–3 (Bug 3 at 16 s; libFuzzer never found it in 2 min).
- Fixed 1M-exec budget: N=1 37.3 s, N=4 14.6 s (2.55×).

## Layout

```
target/fzimg.c        the fuzz target (harness: LLVMFuzzerTestOneInput)
target/repro_main.c   replays one input file, used for crash triage
target/gen_inputs.py  writes seeds/ (fuzzer start corpus) and pocs/ (one crash per bug)
Makefile              builds the target, inputs, and a libFuzzer reference binary
mpifuzz/              Rust crate: main.rs (setup + epoch loop), sync.rs (MPI collectives), executor.rs (persistent executor), report.rs (CSV/JSON)
scripts/              triage.py (bug labels), calibrate.py, run_experiments.py, collect.py, plot.py, common.py
report/               report.tex + refs.bib → report.pdf; figures/ and tables/ generated by plot.py
results/              per-run output (gitignored) + all_runs.csv, calibration.json, run_log.txt (committed)
.venv/                Python venv with matplotlib + pandas (gitignored)
```

## The target's planted bugs (ground truth for "time to bug")

| Bug | Function | Trigger | ASan report | Difficulty |
|---|---|---|---|---|
| 1 | `handle_text` | TEXT key ≥ 16 bytes overflows `char key[16]` | stack-buffer-overflow | easy |
| 2 | `handle_data_v1` | v1 pixel index ≥ palette size | heap-buffer-overflow (read) | medium |
| 3 | `handle_data_v2` | v2 RLE run past the image end; the checksum must still match | heap-buffer-overflow (write) | hard |
| 4 | `handle_text` → `handle_end` | key `dbg` + value `DE AD BE EF` frees pixels, END! reads them | heap-use-after-free | deepest |

Bug 4's check is written as nested one-byte `if`s on purpose, so coverage feedback gives
a step-by-step gradient. Don't "simplify" it into a `memcmp`. Keep CmpLog and dictionaries
**off** in experiments; otherwise every config finds the deep bugs instantly and the sync
on/off comparison becomes meaningless. Never feed `pocs/` to the fuzzer.

Reference: libFuzzer (`make libfuzzer-check`) finds Bugs 1–2 within 2 minutes but not Bugs 3–4.

## Commands

```sh
make verify                                   # build target + inputs; seeds must pass, PoCs must crash
./build/fzimg_repro <file>                    # replay one input under ASan
cd mpifuzz && cargo build --release           # build the fuzzer
mpirun -np 4 ./mpifuzz/target/release/mpifuzz --seeds build/seeds --out results/x --time-limit 60   # or --budget N
mpirun --use-hwthread-cpus -np 8 ...           # 8 ranks (hyperthreads)
python3 scripts/triage.py results/x            # which bugs, when
MPIFUZZ_DEBUG=1 ...                            # prints MPI counts + uncovered edge ids
.venv/bin/python scripts/plot.py              # figures + tables + numbers.tex
```

## Conventions

- Check LibAFL calls against the 0.16.1 source in `~/.cargo/registry/src/*/libafl-0.16.1/` (and its examples). The API changes a lot between versions, so don't write it from memory.
- Each rank must use a different RNG seed (base seed + rank).
- Only rank 0 writes results files; all ranks take part in every collective call (otherwise the job deadlocks).
- The user is learning this material: explain the fuzzing and MPI concepts behind changes, not just the code.
