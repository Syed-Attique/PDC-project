//! `PersistentExecutor`: a LibAFL executor in the style of AFL's "persistent mode".
//!
//! WHY: LibAFL's `InProcessForkExecutor` forks a fresh child for EVERY input.
//! With AddressSanitizer that is very slow: ASan reserves terabytes of address
//! space, which every fork() must process. Measured on this machine: plain C
//! fork-per-exec ≈ 5,157 execs/s, the same with ASan ≈ 431 execs/s.
//!
//! HOW: fork ONE child and keep it alive. The child loops:
//!
//!     parent                                   child
//!     write input to shared memory
//!     send "go" byte  ───── pipe ────────────► read "go"
//!                                              run LLVMFuzzerTestOneInput
//!                                              (coverage → shared edges map)
//!     poll (with timeout) ◄──── pipe ──────── send "done" byte
//!
//!   "done" received         → ExitKind::Ok
//!   pipe closed (child died) → ExitKind::Crash   (fork a new child next run)
//!   no answer before timeout → kill it, ExitKind::Timeout
//!
//! We pay for fork() only after a crash instead of on every execution, while a
//! crash still can't take down the fuzzer (or the MPI job).
//!
//! The coverage map is reset/read by LibAFL in the PARENT via the observers
//! (`StdFuzzer::execute_input` calls `pre_exec_all` / `post_exec_all` around
//! `run_target`), so this executor only has to deliver inputs and report how
//! the run ended.

use core::{ffi::c_void, ptr, time::Duration};

use libafl::{
    Error,
    executors::{Executor, ExitKind, HasObservers},
    inputs::HasTargetBytes,
    state::HasExecutions,
};
use libafl_bolts::tuples::RefIndexable;

/// Largest input we pass to the target (LibAFL's default max input size is 1 MiB).
const MAX_INPUT: usize = 1 << 20;

/// The C harness signature (`LLVMFuzzerTestOneInput`).
pub type Harness = unsafe extern "C" fn(*const u8, usize) -> i32;

struct Child {
    pid: libc::pid_t,
    ctl_w: i32, // parent → child: "go"
    st_r: i32,  // child → parent: "done"
}

pub struct PersistentExecutor<OT> {
    observers: OT,
    harness: Harness,
    shm: *mut u8, // shared input buffer: [u32 len][bytes ...]
    child: Option<Child>,
    timeout_ms: i32,
    /// How many children we had to fork (1 + number of crashes/timeouts).
    pub forks: u64,
}

impl<OT> PersistentExecutor<OT> {
    pub fn new(observers: OT, harness: Harness, timeout: Duration) -> Result<Self, Error> {
        let shm = unsafe {
            libc::mmap(
                ptr::null_mut(),
                MAX_INPUT + 4,
                libc::PROT_READ | libc::PROT_WRITE,
                libc::MAP_SHARED | libc::MAP_ANONYMOUS,
                -1,
                0,
            )
        };
        if shm == libc::MAP_FAILED {
            return Err(Error::unknown("mmap of shared input buffer failed"));
        }
        Ok(Self {
            observers,
            harness,
            shm: shm.cast(),
            child: None,
            timeout_ms: timeout.as_millis() as i32,
            forks: 0,
        })
    }

    fn spawn(&mut self) -> Result<(), Error> {
        let (mut ctl, mut st) = ([0i32; 2], [0i32; 2]);
        unsafe {
            if libc::pipe2(ctl.as_mut_ptr(), libc::O_CLOEXEC) != 0
                || libc::pipe2(st.as_mut_ptr(), libc::O_CLOEXEC) != 0
            {
                return Err(Error::unknown("pipe2 failed"));
            }
            match libc::fork() {
                -1 => Err(Error::unknown("fork failed")),
                0 => {
                    libc::close(ctl[1]);
                    libc::close(st[0]);
                    child_loop(ctl[0], st[1], self.shm, self.harness)
                }
                pid => {
                    libc::close(ctl[0]);
                    libc::close(st[1]);
                    self.child = Some(Child { pid, ctl_w: ctl[1], st_r: st[0] });
                    self.forks += 1;
                    Ok(())
                }
            }
        }
    }

    /// Wait for the (dead or killed) child, close its pipes, forget it.
    fn reap(&mut self) {
        if let Some(c) = self.child.take() {
            unsafe {
                let mut status = 0;
                libc::waitpid(c.pid, &mut status, 0);
                libc::close(c.ctl_w);
                libc::close(c.st_r);
            }
        }
    }
}

/// Runs in the forked child, forever (until the parent closes the pipe or the target crashes).
unsafe fn child_loop(ctl_r: i32, st_w: i32, shm: *mut u8, harness: Harness) -> ! {
    unsafe {
        // Die with the parent: never leave orphan children behind.
        libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL);
        // MPI installs its own crash handlers; in the child we want plain
        // "crash = die", so the parent sees the death. (ASan reports first, then abort()s.)
        for sig in [libc::SIGABRT, libc::SIGSEGV, libc::SIGBUS, libc::SIGILL, libc::SIGFPE] {
            libc::signal(sig, libc::SIG_DFL);
        }
        let mut byte = 0u8;
        loop {
            if read_byte(ctl_r, &mut byte) != 1 {
                libc::_exit(0); // parent closed the pipe: shut down
            }
            let len = (shm as *const u32).read_unaligned() as usize;
            harness(shm.add(4), len);
            if libc::write(st_w, (&raw const byte).cast::<c_void>(), 1) != 1 {
                libc::_exit(0);
            }
        }
    }
}

/// read(2) one byte, retrying on EINTR. Returns read's result.
fn read_byte(fd: i32, b: &mut u8) -> isize {
    loop {
        let r = unsafe { libc::read(fd, (b as *mut u8).cast::<c_void>(), 1) };
        if r == -1 && std::io::Error::last_os_error().kind() == std::io::ErrorKind::Interrupted {
            continue;
        }
        return r;
    }
}

impl<EM, I, S, Z, OT> Executor<EM, I, S, Z> for PersistentExecutor<OT>
where
    I: HasTargetBytes,
    S: HasExecutions,
{
    fn run_target(&mut self, _fuzzer: &mut Z, state: &mut S, _mgr: &mut EM, input: &I) -> Result<ExitKind, Error> {
        *state.executions_mut() += 1;

        // 1. Put the input in shared memory.
        let bytes = input.target_bytes();
        let len = bytes.len().min(MAX_INPUT);
        unsafe {
            (self.shm as *mut u32).write_unaligned(len as u32);
            ptr::copy_nonoverlapping(bytes.as_ptr(), self.shm.add(4), len);
        }

        // 2. Make sure a child is alive, then tell it to go.
        if self.child.is_none() {
            self.spawn()?;
        }
        let (ctl_w, st_r) = {
            let c = self.child.as_ref().unwrap();
            (c.ctl_w, c.st_r)
        };
        let go = 1u8;
        if unsafe { libc::write(ctl_w, (&raw const go).cast::<c_void>(), 1) } != 1 {
            // Child vanished between runs (should not happen; we reap after every death).
            self.reap();
            return Ok(ExitKind::Crash);
        }

        // 3. Wait for "done", a death, or the timeout.
        let mut pfd = libc::pollfd { fd: st_r, events: libc::POLLIN, revents: 0 };
        let ready = loop {
            let r = unsafe { libc::poll(&mut pfd, 1, self.timeout_ms) };
            if r == -1 && std::io::Error::last_os_error().kind() == std::io::ErrorKind::Interrupted {
                continue;
            }
            break r;
        };
        if ready == 0 {
            unsafe { libc::kill(self.child.as_ref().unwrap().pid, libc::SIGKILL) };
            self.reap();
            return Ok(ExitKind::Timeout);
        }
        let mut done = 0u8;
        if read_byte(st_r, &mut done) == 1 {
            Ok(ExitKind::Ok)
        } else {
            // EOF: the child died while running this input → it crashed.
            self.reap();
            Ok(ExitKind::Crash)
        }
    }
}

impl<OT> HasObservers for PersistentExecutor<OT> {
    type Observers = OT;

    fn observers(&self) -> RefIndexable<&Self::Observers, Self::Observers> {
        RefIndexable::from(&self.observers)
    }

    fn observers_mut(&mut self) -> RefIndexable<&mut Self::Observers, Self::Observers> {
        RefIndexable::from(&mut self.observers)
    }
}

impl<OT> Drop for PersistentExecutor<OT> {
    fn drop(&mut self) {
        // Closing the "go" pipe makes the child exit cleanly; then reap it.
        if let Some(c) = &self.child {
            unsafe { libc::close(c.ctl_w) };
            if let Some(c) = self.child.take() {
                unsafe {
                    let mut status = 0;
                    libc::waitpid(c.pid, &mut status, 0);
                    libc::close(c.st_r);
                }
            }
        }
        unsafe { libc::munmap(self.shm.cast(), MAX_INPUT + 4) };
    }
}
