//! Compiles the C fuzz target into this Rust binary.
//!
//! `-fsanitize-coverage=trace-pc-guard` makes clang insert a call to
//! `__sanitizer_cov_trace_pc_guard()` on every edge of fzimg.c. LibAFL's
//! `libafl_targets` crate (feature `sancov_pcguard_edges`) provides that function,
//! and it records each hit edge into the coverage map (`EDGES_MAP_PTR`).
//!
//! `-fsanitize=address` adds ASan checks, so memory bugs crash loudly.

fn main() {
    let target = "../target/fzimg.c";
    let asan_opts = "asan_opts.c";
    println!("cargo:rerun-if-changed={target}");
    println!("cargo:rerun-if-changed={asan_opts}");

    // The fuzz target: instrumented for coverage + ASan.
    cc::Build::new()
        .compiler("clang")
        .file(target)
        .flag("-fsanitize-coverage=trace-pc-guard")
        .flag("-fsanitize=address")
        .flag("-fno-omit-frame-pointer")
        .opt_level(1)
        .debug(true)
        .compile("fzimg");

    // ASan default options. Deliberately NOT coverage-instrumented.
    // +whole-archive: nothing in our code *calls* __asan_default_options (ASan's
    // runtime looks it up), so without this the linker silently drops it.
    cc::Build::new()
        .compiler("clang")
        .file(asan_opts)
        .link_lib_modifier("+whole-archive")
        .compile("asan_opts");

    // Link the ASan runtime into the final binary (the linker is clang, see .cargo/config.toml).
    println!("cargo:rustc-link-arg=-fsanitize=address");
}
