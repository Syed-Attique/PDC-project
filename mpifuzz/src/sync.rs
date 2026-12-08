//! MPI helpers: everything that crosses process boundaries lives here.
//!
//! Every function in this file is a *collective*: ALL ranks must call it, in the
//! same order, or the job deadlocks (some ranks wait forever for the others).

use mpi::{
    Count,
    collective::SystemOperation,
    datatype::PartitionMut,
    topology::SimpleCommunicator,
    traits::*,
};

/// Pack many inputs into one flat byte buffer: `[u32 len][bytes][u32 len][bytes]...`
/// MPI sends contiguous buffers, so variable-length inputs need a framing format.
pub fn pack(inputs: &[Vec<u8>]) -> Vec<u8> {
    let mut blob = Vec::with_capacity(inputs.iter().map(|i| i.len() + 4).sum());
    for input in inputs {
        blob.extend_from_slice(&(input.len() as u32).to_le_bytes());
        blob.extend_from_slice(input);
    }
    blob
}

/// Inverse of [`pack`].
pub fn unpack(mut blob: &[u8]) -> Vec<Vec<u8>> {
    let mut out = Vec::new();
    while blob.len() >= 4 {
        let len = u32::from_le_bytes(blob[..4].try_into().unwrap()) as usize;
        blob = &blob[4..];
        if len > blob.len() {
            break; // malformed; never expected
        }
        out.push(blob[..len].to_vec());
        blob = &blob[len..];
    }
    out
}

/// Exclusive prefix sum: where each rank's chunk starts in the gathered buffer.
fn displacements(counts: &[Count]) -> Vec<Count> {
    counts
        .iter()
        .scan(0, |acc, &c| {
            let start = *acc;
            *acc += c;
            Some(start)
        })
        .collect()
}

/// All-gather a variable-length slice from every rank (MPI_Allgather + MPI_Allgatherv).
/// Returns one Vec per rank, indexed by rank.
fn all_gather_varcount<T>(world: &SimpleCommunicator, mine: &[T]) -> Vec<Vec<T>>
where
    T: Equivalence + Copy + Default,
{
    let size = world.size() as usize;

    // Step 1: everyone learns everyone's length (fixed-size gather).
    let my_count = mine.len() as Count;
    let mut counts = vec![0 as Count; size];
    world.all_gather_into(&my_count, &mut counts[..]);

    // Step 2: everyone receives everyone's data (variable-size gather).
    let displs = displacements(&counts);
    let total: usize = counts.iter().map(|&c| c as usize).sum();
    if std::env::var("MPIFUZZ_DEBUG").is_ok() {
        eprintln!("[rank {}] allgatherv counts={counts:?} displs={displs:?} send_len={}", world.rank(), mine.len());
    }
    if total == 0 {
        // Nobody has anything to send. Every rank sees the same counts, so every
        // rank skips together (no deadlock), and we avoid zero-size MPI buffers.
        return vec![Vec::new(); size];
    }
    let mut buf = vec![T::default(); total];
    {
        let mut partition = PartitionMut::new(&mut buf[..], &counts[..], &displs[..]);
        world.all_gather_varcount_into(mine, &mut partition);
    }

    (0..size)
        .map(|r| {
            let start = displs[r] as usize;
            buf[start..start + counts[r] as usize].to_vec()
        })
        .collect()
}

/// Broadcast-and-merge, the corpus sync step. Every rank contributes its new
/// inputs; every rank gets back the inputs from the OTHER ranks.
pub fn exchange_inputs(world: &SimpleCommunicator, mine: &[Vec<u8>]) -> Vec<Vec<u8>> {
    let me = world.rank() as usize;
    all_gather_varcount(world, &pack(mine))
        .into_iter()
        .enumerate()
        .filter(|(r, _)| *r != me)
        .flat_map(|(_, blob)| unpack(&blob))
        .collect()
}

/// Gather the hashes of every rank's new crash inputs onto every rank.
pub fn gather_crash_hashes(world: &SimpleCommunicator, mine: &[u64]) -> Vec<u64> {
    all_gather_varcount(world, mine).into_iter().flatten().collect()
}

/// Global coverage: bitwise OR of every rank's 0/1 "edge seen" bitmap.
/// An edge counts as covered if ANY worker has reached it.
pub fn global_coverage(world: &SimpleCommunicator, local: &[u8]) -> Vec<u8> {
    let mut global = vec![0u8; local.len()];
    world.all_reduce_into(local, &mut global[..], SystemOperation::bitwise_or());
    global
}

pub fn sum_u64(world: &SimpleCommunicator, x: u64) -> u64 {
    let mut out = 0u64;
    world.all_reduce_into(&x, &mut out, SystemOperation::sum());
    out
}

pub fn max_f64(world: &SimpleCommunicator, x: f64) -> f64 {
    let mut out = 0f64;
    world.all_reduce_into(&x, &mut out, SystemOperation::max());
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pack_roundtrip() {
        let inputs = vec![b"abc".to_vec(), vec![], vec![0xde, 0xad]];
        assert_eq!(unpack(&pack(&inputs)), inputs);
    }
}
