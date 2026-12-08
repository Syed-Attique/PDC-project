//! mpifuzz: distributed coverage-guided fuzzing with LibAFL + MPI.
//!
//! Every MPI rank is an independent LibAFL fuzzer. Every `--sync-interval`
//! executions, all ranks meet for an "epoch boundary":
//!   1. share new corpus inputs           (Allgather + Allgatherv; skipped with --no-sync)
//!   2. evaluate received inputs, keep the ones that are new locally
//!   3. combine coverage                  (Allreduce, bitwise OR)
//!   4. total executions / elapsed time   (Allreduce, SUM / MAX)
//!   5. collect crash hashes              (Allgatherv)
//!   6. decide to stop, from the REDUCED values, so every rank agrees
//!
//! Run:  mpirun -np 4 ./mpifuzz --seeds build/seeds --out results/x --time-limit 60

mod executor;
mod report;
mod sync;

use std::{
    collections::HashSet,
    path::PathBuf,
    time::Duration,
};

use clap::Parser;
use libafl::{
    HasNamedMetadata,
    corpus::{Corpus, CorpusId, InMemoryCorpus, OnDiskCorpus},
    events::SimpleEventManager,
    feedback_and_fast, feedback_or_fast,
    feedbacks::{CrashFeedback, MapFeedbackMetadata, MaxMapFeedback, TimeoutFeedback},
    fuzzer::{Evaluator, Fuzzer, StdFuzzer},
    inputs::{BytesInput, HasTargetBytes},
    monitors::NopMonitor,
    mutators::{HavocScheduledMutator, havoc_mutations},
    observers::{HitcountsMapObserver, StdMapObserver},
    schedulers::QueueScheduler,
    stages::StdMutationalStage,
    state::{HasCorpus, HasExecutions, HasSolutions, StdState},
};
use libafl_bolts::{
    rands::StdRand,
    shmem::{ShMemProvider, StdShMemProvider},
    tuples::tuple_list,
};
use libafl_targets::{EDGES_MAP_DEFAULT_SIZE, EDGES_MAP_PTR, MAX_EDGES_FOUND};
use mpi::traits::*;
use executor::PersistentExecutor;
use report::{CRASHES_HEADER, Csv, TIMELINE_HEADER, fnv1a};

unsafe extern "C" {
    /// The fuzz target (target/fzimg.c), linked in by build.rs.
    fn LLVMFuzzerTestOneInput(data: *const u8, size: usize) -> i32;
}

#[derive(Parser, Debug)]
#[command(about = "Distributed coverage-guided fuzzer (LibAFL + MPI)")]
struct Args {
    /// Directory of seed inputs (starting corpus)
    #[arg(long, default_value = "build/seeds")]
    seeds: PathBuf,
    /// Output directory for this run
    #[arg(long)]
    out: PathBuf,
    /// Stop when the GLOBAL execution count reaches this (0 = no limit)
    #[arg(long, default_value_t = 0)]
    budget: u64,
    /// Stop after this many seconds of wall-clock time (0 = no limit)
    #[arg(long, default_value_t = 0.0)]
    time_limit: f64,
    /// Base RNG seed; rank r uses seed + r * 0x9E3779B9
    #[arg(long, default_value_t = 1)]
    seed: u64,
    /// Local executions between sync epochs
    #[arg(long, default_value_t = 5000)]
    sync_interval: u64,
    /// Disable corpus sharing (stats are still reduced, for a fair comparison)
    #[arg(long)]
    no_sync: bool,
    /// Max inputs a rank shares per epoch (bounds message size)
    #[arg(long, default_value_t = 64)]
    max_share: usize,
    /// Havoc stacks up to 2^N mutations per child (LibAFL default 7). Lower = more
    /// precise single-byte steps, which climbs byte-by-byte checks (Bug 4) faster.
    #[arg(long, default_value_t = 3)]
    max_stack_pow: usize,
    /// Experiment label written into summary.json (e.g. "speedup", "sync", "sweep")
    #[arg(long, default_value = "")]
    label: String,
    /// Trial number written into summary.json
    #[arg(long, default_value_t = 0)]
    trial: u32,
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args = Args::parse();
    if args.budget == 0 && args.time_limit <= 0.0 {
        return Err("set --budget and/or --time-limit".into());
    }

    // ── MPI ───────────────────────────────────────────────────────────────
    // OpenMPI's "memory patcher" rewrites malloc/free at startup, which clashes
    // with ASan's own malloc/free hooks (SEGV inside MPI_Init). We don't need it:
    // it only serves RDMA networks (InfiniBand), so turn it off before MPI_Init.
    if std::env::var_os("OMPI_MCA_memory").is_none() {
        // SAFETY: still single-threaded, nothing else reads the environment yet.
        unsafe { std::env::set_var("OMPI_MCA_memory", "^patcher") };
    }
    let universe = mpi::initialize().ok_or("MPI init failed")?;
    let world = universe.world();
    let rank = world.rank() as usize;
    let nprocs = world.size() as usize;
    let t0 = mpi::time(); // MPI_Wtime

    let crash_dir = args.out.join("crashes").join(format!("rank_{rank}"));
    std::fs::create_dir_all(&crash_dir)?;

    // ── Coverage map in SHARED memory ────────────────────────────────────
    // The target runs in a child process (see executor.rs). The child writes
    // coverage; the parent must see it. A shared-memory region does that.
    let mut shmem_provider = StdShMemProvider::new()?; // must outlive the run
    let mut shmem = shmem_provider.new_shmem(EDGES_MAP_DEFAULT_SIZE)?;
    let map_ptr = shmem.as_mut_ptr();
    // Number of edges in fzimg.c, counted by __sanitizer_cov_trace_pc_guard_init before main.
    let num_edges = unsafe { MAX_EDGES_FOUND };
    unsafe { EDGES_MAP_PTR = map_ptr };
    let observer = HitcountsMapObserver::new(unsafe { StdMapObserver::from_mut_ptr("edges", map_ptr, num_edges) });

    // ── Feedback (what is "interesting") and objective (what is a "bug") ──
    let mut feedback = MaxMapFeedback::new(&observer); // new edge → keep in corpus
    // Crash (or timeout) that ALSO hits a new edge on the crash map → save it.
    // Without the map check, the same easy bug would be saved thousands of times.
    let mut objective = feedback_and_fast!(
        feedback_or_fast!(CrashFeedback::new(), TimeoutFeedback::new()),
        MaxMapFeedback::with_name("crash_edges", &observer)
    );

    let mut state = StdState::new(
        StdRand::with_seed(args.seed.wrapping_add(rank as u64 * 0x9E37_79B9)),
        InMemoryCorpus::<BytesInput>::new(),
        OnDiskCorpus::new(&crash_dir)?,
        &mut feedback,
        &mut objective,
    )?;

    let mut fuzzer = StdFuzzer::new(QueueScheduler::new(), feedback, objective);
    let mut mgr = SimpleEventManager::new(NopMonitor::new());

    // Persistent child process runs the target; see executor.rs for why (fork+ASan cost).
    let mut executor = PersistentExecutor::new(tuple_list!(observer), LLVMFuzzerTestOneInput, Duration::from_millis(1000))?;

    state.load_initial_inputs(&mut fuzzer, &mut executor, &mut mgr, &[args.seeds.clone()])?;

    let mut stages = tuple_list!(StdMutationalStage::new(HavocScheduledMutator::with_max_stack_pow(havoc_mutations(), args.max_stack_pow)));

    // ── Output files ─────────────────────────────────────────────────────
    let mut crash_log = Csv::create(&args.out.join(format!("rank_{rank}_crashes.csv")), CRASHES_HEADER)?;
    let mut timeline = if rank == 0 {
        Some(Csv::create(&args.out.join("timeline.csv"), TIMELINE_HEADER)?)
    } else {
        None
    };
    if rank == 0 {
        println!(
            "mpifuzz: {nprocs} rank(s), {num_edges} edges, sync={} interval={} budget={} time_limit={}s",
            !args.no_sync, args.sync_interval, args.budget, args.time_limit
        );
    }

    // ── Epoch loop ───────────────────────────────────────────────────────
    let mut shared_or_imported: HashSet<CorpusId> = HashSet::new(); // never re-broadcast these
    let mut solutions_seen = state.solutions().count();
    let mut global_crashes: HashSet<u64> = HashSet::new();
    let mut imported_total: u64 = 0;
    let mut sync_seconds = 0f64;
    let mut fuzz_seconds = 0f64;
    let mut last_print = 0f64;
    let mut epoch: u64 = 0;

    let (total_execs, global_edges, elapsed) = loop {
        epoch += 1;

        // 1. FUZZ until this rank has done sync_interval more executions.
        let fuzz_start = mpi::time();
        let target_execs = *state.executions() + args.sync_interval;
        let mut new_crash_hashes: Vec<u64> = Vec::new();
        while *state.executions() < target_execs {
            fuzzer.fuzz_one(&mut stages, &mut executor, &mut state, &mut mgr)?;

            // Record any newly saved crash inputs (time-to-bug raw data).
            let n = state.solutions().count();
            while solutions_seen < n {
                let id = state.solutions().nth(solutions_seen);
                let input = state.solutions().cloned_input_for_id(id)?;
                let hash = fnv1a(&input.target_bytes());
                let file = state.solutions().get(id)?.borrow().file_path().clone();
                crash_log.row(format_args!(
                    "{rank},{:.3},{},{hash:016x},{}",
                    mpi::time() - t0,
                    state.executions(),
                    file.map(|p| p.display().to_string()).unwrap_or_default()
                ));
                new_crash_hashes.push(hash);
                solutions_seen += 1;
            }
        }
        crash_log.flush();
        fuzz_seconds += mpi::time() - fuzz_start;

        // 2. SHARE + MERGE corpus inputs (the part --no-sync turns off).
        let sync_start = mpi::time();
        let mut imported_now = 0u64;
        if !args.no_sync {
            let mut mine: Vec<Vec<u8>> = Vec::new();
            let ids: Vec<CorpusId> = state.corpus().ids().collect();
            for id in ids {
                if mine.len() >= args.max_share {
                    break;
                }
                if shared_or_imported.insert(id) {
                    let input = state.corpus().cloned_input_for_id(id)?;
                    mine.push(input.target_bytes().to_vec());
                }
            }
            for bytes in sync::exchange_inputs(&world, &mine) {
                // Re-run the received input HERE: kept only if it is new for THIS rank.
                let (_, id) = fuzzer.evaluate_input(&mut state, &mut executor, &mut mgr, &BytesInput::new(bytes))?;
                if let Some(id) = id {
                    shared_or_imported.insert(id);
                    imported_now += 1;
                }
            }
        }
        sync_seconds += mpi::time() - sync_start;

        // 3-5. GLOBAL STATS (always, so sync on/off differ only by step 2).
        let history = &state.named_metadata::<MapFeedbackMetadata<u8>>("edges")?.history_map;
        let local_cov: Vec<u8> = (0..num_edges).map(|i| u8::from(history.get(i).copied().unwrap_or(0) > 0)).collect();
        let global_cov = sync::global_coverage(&world, &local_cov);
        let global_edges = global_cov.iter().filter(|&&b| b != 0).count();
        let total_execs = sync::sum_u64(&world, *state.executions());
        imported_total += sync::sum_u64(&world, imported_now);
        global_crashes.extend(sync::gather_crash_hashes(&world, &new_crash_hashes));
        let elapsed = sync::max_f64(&world, mpi::time() - t0);

        if let Some(t) = timeline.as_mut() {
            t.row(format_args!(
                "{epoch},{elapsed:.3},{total_execs},{global_edges},{},{imported_total},{sync_seconds:.3},{fuzz_seconds:.3}",
                global_crashes.len()
            ));
            if elapsed - last_print >= 5.0 {
                last_print = elapsed;
                println!(
                    "[{elapsed:7.1}s] execs {total_execs:>11} ({:>8.0}/s)  edges {global_edges:>3}/{num_edges}  crashes {:>3}  imported {imported_total}",
                    total_execs as f64 / elapsed,
                    global_crashes.len()
                );
                if std::env::var("MPIFUZZ_DEBUG").is_ok() {
                    let missing: Vec<usize> = (0..num_edges).filter(|&i| global_cov[i] == 0).collect();
                    println!("    uncovered edge ids: {missing:?}");
                }
                t.flush();
            }
        }

        // 6. STOP? Decided from reduced values, identical on every rank.
        let budget_hit = args.budget > 0 && total_execs >= args.budget;
        let time_hit = args.time_limit > 0.0 && elapsed >= args.time_limit;
        if budget_hit || time_hit {
            break (total_execs, global_edges, elapsed);
        }
    };

    // ── Summary ──────────────────────────────────────────────────────────
    // Fraction of time each rank spent coordinating instead of fuzzing (averaged over ranks).
    let sync_frac = sync::sum_u64(&world, (sync_seconds * 1e6) as u64) as f64
        / sync::sum_u64(&world, ((sync_seconds + fuzz_seconds) * 1e6) as u64).max(1) as f64;
    if let Some(mut t) = timeline {
        t.flush();
        let summary = serde_json::json!({
            "label": args.label,
            "trial": args.trial,
            "nprocs": nprocs,
            "sync": !args.no_sync,
            "sync_interval": args.sync_interval,
            "budget": args.budget,
            "time_limit": args.time_limit,
            "seed": args.seed,
            "wall_time_s": elapsed,
            "total_execs": total_execs,
            "execs_per_s": total_execs as f64 / elapsed,
            "global_edges": global_edges,
            "num_edges": num_edges,
            "unique_crash_inputs": global_crashes.len(),
            "imported_total": imported_total,
            "epochs": epoch,
            "sync_time_fraction": sync_frac,
            "max_stack_pow": args.max_stack_pow,
            "child_forks": executor.forks,
        });
        std::fs::write(args.out.join("summary.json"), serde_json::to_string_pretty(&summary)?)?;
        println!("done: {total_execs} execs in {elapsed:.1}s ({:.0}/s), {global_edges}/{num_edges} edges, {} crash inputs, sync time {:.1}%",
            total_execs as f64 / elapsed, global_crashes.len(), sync_frac * 100.0);
    }

    drop(executor); // stop the child before the coverage map goes away
    drop(shmem);
    Ok(()) // `universe` dropped → MPI_Finalize
}
