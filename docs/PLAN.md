# Build plan: Phase 1 (single-node baseline) and Phase 2 (MPI layer)

Every API named below was checked against the **LibAFL 0.16.1** and **rsmpi 0.8.2** source
in `~/.cargo/registry/src/*/`. Line references are to those crates.

---

## Phase 1: single-process LibAFL fuzzer (the sequential baseline). ✅ DONE

> **Changed during implementation:** `InProcessForkExecutor` was replaced by our own persistent executor (`mpifuzz/src/executor.rs`) because fork-per-exec under ASan ran at only ~190 execs/s. With the persistent child, gotcha 1 below no longer matters (any child death counts as a crash), but `abort_on_error=1` stays on. See CLAUDE.md for the other build fixes.

**Goal:** one process fuzzes `target/fzimg.c`, finds Bugs 1 and 2, saves crashes, and reports
execs/sec. Every speedup number in the project is measured against this.

### 1.1 Build wiring (`mpifuzz/build.rs`, `.cargo/config.toml`, `Cargo.toml`)

| Item | Decision | Why |
|---|---|---|
| Compile target | `cc::Build` with clang: `-fsanitize-coverage=trace-pc-guard -fsanitize=address -O1 -g -fno-omit-frame-pointer` → static lib | trace-pc-guard calls LibAFL's `__sanitizer_cov_trace_pc_guard` (feature `sancov_pcguard_edges`, already enabled) |
| Link ASan runtime | `.cargo/config.toml`: `linker = "clang"` plus `cargo:rustc-link-arg=-fsanitize=address` | The C object needs ASan's runtime; the Rust side is not instrumented |
| ASan options | Compile in a C shim: `const char *__asan_default_options(void){ return "abort_on_error=1:detect_leaks=0:symbolize=0"; }` | **Critical, see 1.4.** Built in, so it doesn't depend on the shell environment |
| Cargo profile | `panic = "abort"`, `debug = true` in release | LibAFL recommends `panic=abort` for fork executors (`inprocess_fork/mod.rs:40`) |
| CLI | `clap` derive: `--seeds`, `--out`, `--budget`, `--time-limit`, `--seed`, later `--sync-interval`, `--no-sync` | |

### 1.2 Coverage map in shared memory (the subtle part)

`InProcessForkExecutor` **forks a child for every execution** (`inprocess_fork/mod.rs:116-132`).
The child runs the target, so the child writes the coverage. A normal global array would be
copied on fork, and the parent would never see the child's writes. So:

1. `StdShMemProvider::new()` → `new_shmem(EDGES_MAP_DEFAULT_SIZE)`: a memory region shared between parent and child.
2. `EDGES_MAP_PTR = shmem.as_mut_ptr()`. The pcguard hook writes through `EDGES_MAP_PTR` (`libafl_targets/sancov_pcguard.rs:244`), so it lands in shared memory.
3. Observer: `HitcountsMapObserver::new(StdMapObserver::from_mut_ptr("edges", ptr, MAX_EDGES_FOUND))`.
   `MAX_EDGES_FOUND` is filled in by `__sanitizer_cov_trace_pc_guard_init`, which runs before `main`.
   Expect roughly 60–100 edges for fzimg.

### 1.3 Assembling the fuzzer (in this order, because each part takes the previous ones)

```
harness   = |input: &BytesInput| { LLVMFuzzerTestOneInput(ptr, len); ExitKind::Ok }
feedback  = MaxMapFeedback::new(&observer)              // "new edge?" → keep input
objective = CrashFeedback::new() (+ TimeoutFeedback)    // "crashed?" → save as solution
state     = StdState::new(StdRand::with_seed(seed),
                          InMemoryCorpus::new(),         // corpus lives in RAM (fast)
                          OnDiskCorpus::new(out/crashes),// crashes written to disk
                          &mut feedback, &mut objective)
fuzzer    = StdFuzzer::new(QueueScheduler::new(), feedback, objective)   // fuzzer/mod.rs:1279
mgr       = SimpleEventManager::new(monitor)            // local only. LLMP is NOT used
executor  = InProcessForkExecutor::new(harness, tuple_list!(observer),
                 &mut fuzzer, &mut state, &mut mgr, Duration::from_millis(1000), shmem_provider)
state.load_initial_inputs(&mut fuzzer, &mut executor, &mut mgr, &[seeds_dir])
stages    = tuple_list!(StdMutationalStage::new(HavocScheduledMutator::new(havoc_mutations())))
```

### 1.4 Gotchas found during research

1. **ASan exits with code 1 by default, and LibAFL would call that "Ok".** The fork executor's
   `parent()` (`inprocess_fork/inner.rs:169-198`) only reports a crash for a signal or an exit
   code of 129–159. Without `abort_on_error=1`, every ASan crash is **silently ignored**. The
   `__asan_default_options` shim fixes it (ASan then raises SIGABRT).
2. **`fuzz_loop_for(n)` counts `fuzz_one` calls, not executions.** Each `fuzz_one` runs a
   random number of mutations (havoc stacks up to 2^7). The budget and sync interval must use
   `state.executions()`, by calling `fuzz_one` in our own loop.
3. The child exits with `libc::_exit(0)` (`inner.rs:165`), so LeakSanitizer never runs in
   children. `detect_leaks=0` is still set for the parent.
4. Timing: record `(elapsed, executions, crash file)` whenever `state.solutions().count()`
   increases. That's our time-to-bug raw data.

### 1.5 Phase 1 done when

- [ ] `cargo build --release` links with ASan and no errors
- [ ] A 60 s run from `build/seeds/` finds Bug 1 and Bug 2 (checked with `scripts/triage.py`)
- [ ] Sanity check: the edges count grows over the run, and execs/sec is printed
- [ ] Negative test: rebuild once **without** `abort_on_error` and confirm no crashes are found (proves gotcha 1 is real; one sentence for the report)
- [ ] `scripts/triage.py`: replay each crash with `build/fzimg_repro`, parse `AddressSanitizer: <type>` plus the first `handle_*` frame, map it to Bug 1–4, and remove duplicates

---

## Phase 2: MPI layer (distributed fuzzing). ✅ DONE

**Goal:** `mpirun -np N mpifuzz ...` runs N cooperating fuzzers that share inputs, agree on
when to stop, and produce one set of results.

### 2.1 Startup

- `mpi::initialize()`, then `rank`, `size`. RNG seed = `base_seed + rank * 0x9E3779B9`, so every rank searches differently.
- Each rank keeps its own `crashes/rank_<r>/` and `rank_<r>.log`. Only rank 0 writes `timeline.csv` and `summary.json`.
- All ranks load the same seeds.
- Risk: OpenMPI plus `fork()`. The children never call MPI and leave with `_exit`, which is safe with the shared-memory transport on one node. If OpenMPI prints fork warnings, set `OMPI_MCA_mpi_warn_on_fork=0`.

### 2.2 The epoch loop (every rank runs exactly this)

```
t0 = MPI_Wtime()
loop {
  ── FUZZ ───────────────────────────────────────────────
  while state.executions() - last_sync_execs < SYNC_INTERVAL:
      fuzzer.fuzz_one(&mut stages, &mut executor, &mut state, &mut mgr)
      record any new crashes (time, execs, file)

  ── SHARE INPUTS (skipped if --no-sync) ───────────────
  new = corpus entries added since last sync AND not imported from others
        (cap: at most MAX_SHARE inputs / bytes per epoch so messages stay small)
  blob = [u32 len][bytes][u32 len][bytes]...                 // flat byte buffer
  world.all_gather_into(&blob.len(), &mut lens)              // collective.rs:79
  displs = prefix sums of lens
  world.all_gather_varcount_into(&blob, &mut PartitionMut)   // collective.rs:112
  for each input from OTHER ranks:
      (res, id) = fuzzer.evaluate_input(&mut state, &mut executor, &mut mgr, &input)
      if id.is_some(): imported.insert(id)     // new to ME → now in my corpus
                                               // marked so I don't re-broadcast it

  ── GLOBAL STATS (always, even with --no-sync) ─────────
  local_cov = edges-seen bitmap (from MaxMapFeedback history metadata, nonzero → 1)
  world.all_reduce_into(&local_cov, &mut global_cov, SystemOperation::bitwise_or())
  world.all_reduce_into(&local_execs, &mut total_execs, SystemOperation::sum())
  world.all_reduce_into(&elapsed, &mut max_elapsed, SystemOperation::max())
  world.all_gather_into(crash hashes found this epoch)   // exact-duplicate removal + global count

  rank 0: append row to timeline.csv
          (elapsed, total_execs, global_edges, unique_crashes, imported, sync_seconds)

  ── STOP? (decided from REDUCED values → every rank agrees → no deadlock) ──
  if total_execs >= BUDGET or max_elapsed >= TIME_LIMIT: break
}
rank 0: write summary.json
```

**Fairness:** the stats reductions run in **both** modes, so sync on vs off differs only by
the input exchange. Imported inputs are real executions and count toward the budget.

**Extra metric:** time each rank spends in the sync phase (comm + import evaluation) vs.
fuzzing. This explains the efficiency loss directly: compute time vs. coordination time.

### 2.3 Crash de-duplication, two levels

1. **Online (MPI):** gather crash-input hashes to rank 0 each epoch, which removes exact duplicates and gives the global crash count over time.
2. **Offline (`triage.py`):** label every crash with its bug (ASan type + crashing function) and take the earliest time across all ranks, which gives **global time-to-bug** per bug.

Two crashing inputs can be different bytes but the same bug, so the meaningful
de-duplication is the second one. Say this honestly in the report.

### 2.4 MPI rules that keep the job from hanging

- Every rank calls the same collectives in the same order every epoch.
- The stop decision uses reduced values only (never a rank's local view).
- An empty share (0 new inputs) still takes part with `len = 0`.
- `universe` dropped at the end calls `MPI_Finalize`.

### 2.5 Phase 2 done when

- [ ] `mpirun -np 2` and `-np 4` run to the budget and exit cleanly (no hang, no zombie children)
- [ ] With sync: `imported > 0` in the logs; global edges ≥ every rank's local edges
- [ ] With `--no-sync`: `imported == 0`, and the stats still get reported
- [ ] Total executions ≈ budget (within one epoch of overshoot)
- [ ] N=1 under MPI runs at the same speed as Phase 1 (MPI adds no overhead with no peers)
- [ ] A quick N=4 run shows Bug 4 progress (Bug-4 gate edges appear in global coverage)

### 2.6 Parameters to fix during calibration (Stage 4)

| Parameter | First guess | Decided by |
|---|---|---|
| `BUDGET` (execs) | 1–3 M | N=1 should take ~5–6 min |
| `TIME_LIMIT` (sync on/off, sweep) | 3–5 min | Long enough that sync-on finds Bug 4 |
| `SYNC_INTERVAL` default | 5 000 execs (~1–2 s) | Calibration |
| Sweep values | 1 000 / 10 000 / 100 000 | Spread across "too often" → "too rarely" |
| `MAX_SHARE` per epoch | 64 inputs | Keeps messages small |

---

## Research we're building on (for the report's related-work section)

| Work | What it gives us |
|---|---|
| **LibAFL**, Fioraldi et al., CCS 2022 | Our engine. Its built-in multi-core layer (LLMP) is what our MPI layer replaces: the comparison point |
| **AFL / AFL++ parallel mode** (`-M`/`-S`) | The classic sync design: instances share queue directories through the filesystem |
| **PAFL**, FSE 2018 | Shares guiding information between parallel instances and divides tasks to reduce redundant work |
| **UniFuzz / UltraFuzz**, arXiv 2009.06124 | Centralised seed distribution across machines. Reports sync overhead around 0.4–1.3%, a benchmark for our sync-time numbers |
| **AFL-EDGE** (mutually-exclusive task distribution), arXiv 2109.08635 | Splits the search space so parallel workers don't duplicate work: the "redundant work" side of our tradeoff |
| **Distributed fuzzing using MPI**, arXiv 2512.01617 | **Closest prior work:** MPI-based sync vs. filesystem sync. Read it before writing the report |
| **Evaluating Fuzz Testing**, Klees et al., CCS 2018 | Fuzzing is random: run multiple trials and report spread. Justifies our 3 trials per config |
| **SoK: Prudent Evaluation Practices for Fuzzing**, Schloegel et al., 2024 | Finds that 3–20 trials is common in practice; name 3 trials as a limitation |
