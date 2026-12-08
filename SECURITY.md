# Security Policy

## Reporting a Vulnerability

If you discover a security issue in `jitjat-core`, please email `stephen@dslabs.io` with a clear description and reproduction steps. Do not open a public GitHub issue for unpatched security vulnerabilities.

## Scope & Guarantees

* `jitjat-core` uses parameterized SQLite queries across all engine, transducer, plasticity, and SwaT bus operations.
* `SwatBusController` validates nonces, ledger state, byte counts, and SHA-256 payload digests before returning shared-memory buffers and unlinks `/dev/shm` files immediately after consumption.
* `jitjat-core` makes zero outbound network requests.
