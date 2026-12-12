# Threaded WASI dependencies

This directory contains `parking_lot_core` 0.9.12 from crates.io, with the
original MIT and Apache-2.0 licenses. The published crate has SHA-256
`2621685985a2ebf1c516881c026032ac7deafcda1a2c9b7850dc81e3dfcb64c1`.

The only source changes are the threaded WASI selector in `build.rs` and
`src/thread_parker/mod.rs` and its new `wasi_threads.rs` implementation.
Those changes come from [the NAPI-RS port](https://github.com/napi-rs/parking_lot/tree/ac046ba44e72159e90e36b7323b1058ba1d48ad2).
The newer [upstream fix](https://github.com/Amanieu/parking_lot/pull/538)
requires a newer libc release. This backport preserves the workspace's
pinned libc.

The distribution helper applies the Cargo lock adjustment and points Cargo
at this crate in a temporary source export for `wasm32-wasip1-threads`.
When updating upstream, remove the override once the locked crate can
park on the threaded WASI target.


The helper extracts Tokio 1.52.3 and Mio 1.2.4 from Cargo's registry cache
after checking both published archives against the pristine workspace lockfile.
The timed scheduler park uses a condition variable for the threaded Preview
1 build, where stable Rust omits `atomics` from the target's visible cfg.
Mio uses a Flocker named pipe to wake the Tokio I/O driver while it waits
for readiness or a timer. The wake-pipe thread owns and closes the lease.
These overrides apply only in the temporary threaded export. Recheck both
wake paths when updating the affected dependencies.

The WASI Hyper connector resolves names through Flocker's connection server.
The connector seeks back to offset zero after writing the query so the first
address in the reply is available, including for single-address hosts. It waits for writable readiness while a TCP connect is pending. It reads
the device's completion status before registering the connected stream for
ordinary read and write events. Socket buffer sizing and per-connection
keepalive timing are delegated to the Flocker provider.

Tonic binds TCP through the Flocker network device and reads the actual
remote address of each accepted connection. Unix stream endpoints report
an unsupported transport on this target.

The WASI Rustls certificate loader uses the workspace's pinned public CA
catalogue when no explicit certificate file or directory is configured.
Explicit trust settings use the original loader and report errors without
falling back to the catalogue. The Flocker HTTP device manages certificate
verification for requests it owns.

The helper applies the terminal adapter to the exact Crossterm fork commit
from Cargo.lock in the same temporary export. The adapter uses the FlockerOS
console control file for raw mode, descriptor readiness for input, and a named
pipe to wake a pending input worker. It reads the terminal size and resize
events from the pseudoterminal controls selected by stdin. Older terminal
launchers can still answer the bounded CSI size query. The native build uses
the original Crossterm dependency.

On the threaded target, model requests use the FlockerOS `/net/http`
device. The application retains destination checks and cancellation
through response streaming. Redirects can follow within the original
origin under the caller's redirect policy. Configure explicit proxies
and custom TLS roots in the Flocker web provider for this target.

The threaded export prepares the MCP Rust SDK from its locked Git commit in a
separate Cargo workspace. Reqwest and OpenTelemetry select their socket-based
clients on this target. Capability filesystem adapters use the pinned Rust
WASI metadata traits, and child process I/O uses Flocker's named process
conversations. When a dependency is missing, the preparation step fetches it
against the upstream lock before applying any overrides.

The threaded export uses SQLite's pthread mutex support. Its Unix VFS
opens existing database and journal files without requesting creation,
and uses exclusive creation for new files. This preserves existing
bytes on FlockerOS Preview 1, where a non-exclusive create can truncate
a file. SQLite retains its rollback journal and dotfile locking on WASI.
