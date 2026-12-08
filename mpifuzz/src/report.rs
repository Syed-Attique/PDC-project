//! Result files. Layout of one run directory:
//!   timeline.csv            rank 0, one row per sync epoch (global view)
//!   summary.json            rank 0, one object per run
//!   rank_<r>_crashes.csv    every rank, one row per saved crash input
//!   crashes/rank_<r>/       every rank, the crash input files themselves

use std::{
    fs::{File, OpenOptions},
    io::{BufWriter, Write},
    path::Path,
};

pub struct Csv(BufWriter<File>);

impl Csv {
    pub fn create(path: &Path, header: &str) -> std::io::Result<Self> {
        let mut w = BufWriter::new(OpenOptions::new().create(true).write(true).truncate(true).open(path)?);
        writeln!(w, "{header}")?;
        Ok(Self(w))
    }

    pub fn row(&mut self, line: std::fmt::Arguments) {
        // Results are the whole point of the project: fail loudly rather than lose them.
        writeln!(self.0, "{line}").expect("failed to write results row");
    }

    pub fn flush(&mut self) {
        self.0.flush().expect("failed to flush results file");
    }
}

pub const TIMELINE_HEADER: &str =
    "epoch,elapsed_s,total_execs,global_edges,unique_crashes,imported_total,sync_s_rank0,fuzz_s_rank0";

pub const CRASHES_HEADER: &str = "rank,elapsed_s,local_execs,hash,file";

/// FNV-1a: tiny, dependency-free hash for exact-duplicate crash detection.
pub fn fnv1a(bytes: &[u8]) -> u64 {
    let mut h: u64 = 0xcbf29ce484222325;
    for &b in bytes {
        h ^= b as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}
