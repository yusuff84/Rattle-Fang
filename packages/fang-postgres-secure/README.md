# Fang PostgreSQL secure transport

This independent optional module adds verified TLS and SCRAM-SHA-256 to [fang-postgres](../fang-postgres/README.md), using the separately reviewed [OpenSSL adapter](../fang-tls-openssl/README.md). PostgreSQL protocol framing, typed queries, connection state and pool remain in native Rattle. Nothing is added to Fang core or to the default PostgreSQL module's dependencies.

## Install from source

This package declares version 0.1.0. It is not a published registry release. Use the checked-out, independently versioned `fang_postgres_secure`, `fang_postgres`, `fang_tls_openssl` and `fang_openssl_backend` modules together (the module file uses explicit local overrides within the repository). The [shared backend](../fang-openssl-backend/README.md) defaults to a private 3.5.10 source build; a consuming root may explicitly select system mode for its entire OpenSSL graph. Hosted checks use Rattle commit `3237c1496bb7566637d2bacf51c67d8c984d4e56` and Bazel 9.3.1. A separate application supplies its own module overrides for the same reviewed revisions.

An [executable integration](tests/backend.rt) constructs the configuration, runs typed queries on an authenticated session and reuses a reset pool lease. A CA file and expected peer identity are required, not optional verification switches.

## Security policy

The caller supplies a resolved socket address, expected certificate identity, trusted CA file, database, user and password. There is no plaintext fallback: the driver requires the PostgreSQL SSLRequest acceptance byte, then verifies TLS through the OpenSSL adapter, then requires a complete mutually verified SCRAM-SHA-256 exchange. A trust authentication success in place of SCRAM is rejected. Password bytes are never sent directly or included in errors.

This experimental implementation supports SCRAM-SHA-256 without channel binding, only printable ASCII usernames/passwords (to avoid incomplete SASLprep), server salt length 8–64 bytes, and iterations 4096–200000. SCRAM-SHA-256-PLUS, Unicode SASLprep, client certificates and other authentication mechanisms are not supported. The implementation uses OpenSSL's CSPRNG, SHA-256, HMAC, PBKDF2 and constant-time equality through the reviewed shared adapter; the wire state machine and base64 formatting are native Rattle. It does not claim cryptographic security or end-to-end proofs of OpenSSL. A bounded PBKDF2 call cannot be interrupted mid-call, even though its completion is checked against the startup deadline. Credentials have no Debug representation. Owned password and temporary key buffers are cleansed through OpenSSL on drop, but Rattle cannot guarantee erasure of every stack, heap or register copy; the caller retains responsibility for its own original password buffer.

`Config::new` constructs an owned configuration. `connect` starts one secure session with independent startup and operation timeouts (each 1 nanosecond to 60 seconds). `pool` owns the configuration and builds the same bounded native session pool, which verifies startup for every new connection and resets idle sessions before reusing them. Closed or unhealthy sessions are discarded; no statement is automatically retried. The existing `pool` accepts 1–32 slots. The new explicit `pool_extended(config, capacity, operation_timeout)` accepts 1–128 (including 100) and invokes the same TLS/SCRAM connection factory and native pool transitions. It stays lazy and performs no automatic server reconfiguration; see the [capacity and resource policy](../fang-postgres/README.md#explicit-larger-pool-profile). The expanded hosted fixture is designed to hold 100 and 128 distinct verified TLS/SCRAM sessions against the disposable PostgreSQL 17.6 TLS service with 140 configured connections, observe the actual count and check saturation, reset, timeout and cleanup. The fixture uses the existing synthetic bootstrap role, not production credentials or a least-privilege claim. Hosted evidence is pending; this is a capacity test, not a latency or throughput benchmark. See the native package for query and cancellation limitations.

Secure callers can also use the native package's [scoped typed session operation interface](../fang-postgres/README.md#scoped-typed-session-operations) over either the authenticated session or its exclusive lease. The operation surface does not expose the TLS transport or transfer connection ownership. The lease closes the transport after any failed declared COMMIT and retains its charged slot until disposal. The proposed real TLS/SCRAM fixture checks the same generic repository over both owners, exact strict rollback/commit and owned result/reset/retirement behavior. Fresh hosted verification under both existing providers is required. The conditional graph checks the actual driver and own theorem/typing producers and exact linked inputs, checked Linux logic/hash identity, no fallback or unproved module, and the same ten approved foreign imports. Only scrubbed proof associations are retained in CI artifacts before fixture credentials are created. No new foreign import or authentication mechanism.

## What is proved

The contracts are on the production functions, and the build checks them on every compile. The [theorems](proofs/Lib.antt) then say what the contracts mean.

| Property | Contract | Theorem |
| --- | --- | --- |
| Base64 text is accepted only in its one canonical spelling: padded length, zero pad bits, bounded value | [`decode64`, `encode64`](src/base64.rt) | [`accepted_text_is_canonical`, `encoded_is_decoded`](proofs/Base64.antt) |
| Credentials are 1–63 and 1–1024 bytes of printable ASCII. The first message determines the user and the nonce | [`validate_credentials`, `first_bare`](src/messages.rt) | [`first_message_is_injective`](proofs/Messages.antt) |
| The server's list names SCRAM-SHA-256 exactly once | [`mechanism_offered`](src/messages.rt) | [`offered_once`](proofs/Messages.antt) |
| A challenge is exactly one `r`, `s` and `i` in this order. Its nonce strictly extends the client's, its salt has 8–64 bytes and its count is 4096–200000 | [`challenge`](src/messages.rt) | [`accepted_challenge`](proofs/Messages.antt) |
| The bytes of the client's messages and of the text that both signatures cover, and the proof's byte-wise XOR | [`initial_payload`](src/scram.rt), [`final_bare`, `auth_message`, `mask`](src/messages.rt) | |
| The stage changes only with an accepted message. `Complete` answers only a bare AuthenticationOk that follows an accepted offer, challenge and server signature, in this order | [`next_stage`, `Scram::advance`](src/scram.rt) | [`completes_in_order`](proofs/Exchange.antt) |

These are assumed or only tested:

- PBKDF2, HMAC, SHA-256, the random bytes, the constant-time comparison, cleansing and TLS are foreign code. The proofs know nothing of their results. So they do not show that the keys are derived as RFC 5802 requires, or that the comparison's `true` means equal signatures. The RFC 7677 example and the wrong-signature test cover both.
- How `server_first` joins these parts is tested, not proved: which bytes go into each signature, and that the reply has the masked key. Its contract says only that the challenge was accepted and that the reply repeats its nonce. The RFC 7677 example covers the rest.
- The TLS startup in [`src/lib.rt`](src/lib.rt) has no contract: that only SSLRequest is sent in plaintext, that `S` and verified TLS come before credentials, and the shared deadline. The PostgreSQL service tests cover it.
- No cryptographic, timing or erasure theorem is claimed.

[`check_scram_proofs.py`](tests/check_scram_proofs.py) plants defects in these functions and requires the proofs to reject each one.

## Hosted checks

The proof-enabled build verifies Rattle code subject to the explicitly documented shared adapter's foreign-code assumptions. The hosted checks use the same pinned Rattle toolchain and a disposable PostgreSQL 17.6 service, test the published SCRAM-SHA-256 example from [RFC 7677](https://www.rfc-editor.org/rfc/rfc7677.html), malformed authentication messages, verified TLS with a test CA, wrong identity/CA/password and refusal of a server without TLS. The [exact hosted run 51143413559](https://github.com/hvckfy/Rattle-Fang/actions/runs/51143413559) at `aebda9e0892f08efb17fb5e95ff6a983b797cdd8` passed the conditional foreign verdict, SCRAM tests, real PostgreSQL 17.6 TLS/SCRAM connection and pool with security-fixed OpenSSL packages `3.0.13-0ubuntu3.18`. No production-readiness guarantee is made.

Protocol sources: [PostgreSQL SASL authentication](https://www.postgresql.org/docs/17/sasl-authentication.html), [PostgreSQL protocol message formats](https://www.postgresql.org/docs/17/protocol-message-formats.html), [RFC 5802](https://www.rfc-editor.org/rfc/rfc5802.html), [RFC 7677](https://www.rfc-editor.org/rfc/rfc7677.html).

The package is part of the repository's [Apache-2.0 licensed source](../../LICENSE).
