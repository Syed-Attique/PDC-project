/*
 * Compiled-in AddressSanitizer options (read by ASan at startup, before main).
 *
 * abort_on_error=1  CRITICAL. By default ASan reports a bug and exits with code 1.
 *                   LibAFL's fork executor only treats a *signal* (or exit code
 *                   129-159) as a crash, so exit(1) would be counted as a normal
 *                   run and every bug silently missed. With this, ASan raises
 *                   SIGABRT, which LibAFL sees as ExitKind::Crash.
 * detect_leaks=0    Leak reports at exit are noise for us (and slow).
 * symbolize=0       Don't resolve stack traces while fuzzing (speed). The triage
 *                   script replays crashes with symbolize=1 to get function names.
 * quarantine_size_mb=1
 *                   ASan keeps freed memory in a "quarantine" (default 256 MB) to
 *                   catch use-after-free. The fuzzer itself allocates and frees
 *                   constantly, so the quarantine filled to ~577 MB of RSS and made
 *                   every fork() ~20 ms. 1 MB is still plenty to catch a UAF
 *                   within a single execution (Bug 4).
 * malloc_context_size=0
 *                   Don't record a stack trace on every malloc/free (speed). Triage
 *                   replays with the separate fzimg_repro binary, which has defaults.
 */
const char *__asan_default_options(void) {
    return "abort_on_error=1:detect_leaks=0:symbolize=0:quarantine_size_mb=1:malloc_context_size=0";
}
