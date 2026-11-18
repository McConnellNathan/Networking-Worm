# Compiled artifact messaging

The peer protocol transfers prebuilt, independently approved artifacts. Transfer
and execution are separate calls. The observer receives allowlisted activity
metadata and bounded worker output; it never receives artifact files, encoded
chunks, raw transfer records, or local artifact paths.

## Deployment prerequisites

Production artifact use remains blocked on a separately implemented trusted
controller, certificate provisioning, verified network/runtime isolation, and
an immutable experiment image. This repository implements their injection
boundary, not those prerequisites. The development container uses host networking
and unpinned packages and does not establish experiment isolation.

After verifying isolation and applying resource/network limits, the controller
must supply a `protocol.artifacts.TrustedRunContext` to each node. This frozen
policy contains:

- `run_id` and `node_id`: independently provisioned security identities.
- `peers`: a tuple of frozen `PeerIdentity(node_id, host, port)` records binding
  authorized identities to their configured listening endpoints.
- `approved_digests`: a frozen set of lowercase SHA-256 digests approved before
  the run. An incoming manifest cannot approve a digest.
- `runtime`: a frozen `RuntimeSpec` containing a SHA-256 image/runtime fingerprint,
  absolute Python executable, exact `sys.version`, four-byte CPython magic number,
  ELF machine/class/endianness, and expected ELF interpreter path (`None` for
  approved static executables).
- `client_tls` and `server_tls`: controller-owned SSL contexts that require peer
  certificates and TLS 1.2 or newer. The controller must not mutate these contexts
  after injection and must restrict trust to the per-run CA.

Certificates need a URI subject alternative name `urn:node:<node_id>`. The
certificate identity must match the claimed, authorized peer identity. The client
also checks the identity expected for the configured endpoint. With normal TLS
hostname checking enabled, include the peer node ID as a DNS SAN as well.

Runtime fingerprints are controller-provisioned claims about the verified image;
nodes compare them and check local runtime facts, but cannot independently attest
the image or network. There is no production context loader, CLI flag, or
environment variable that substitutes for the missing controller.

Existing loopback-only endpoint validation stays in force. Non-loopback experiment
networks require a separate verified endpoint policy. Without a trusted context,
nodes support v2 loopback ping/infection messaging but reject artifact operations.

## Build and approve before the run

1. Select the immutable experiment image and exact runtime/architecture through
   the trusted controller. Use that same image to build and run every artifact.
2. Compile benign source locally during preparation. For Python, explicitly write
   a `.pyc` using the pinned CPython interpreter, for example
   `py_compile.compile("hello.py", cfile="hello.pyc", doraise=True)`. For native
   code, build a Linux ELF executable for the pinned architecture, ABI, loader,
   and dependencies. Do not compile anything on receipt.
3. Review the resulting artifact and independently approve its SHA-256 digest in
   each participating node's trusted context. Rebuilding changes the bytes and
   requires fresh approval.
4. Verify isolation, provision per-run certificates, apply limits, and inject the
   context. Start configured nodes only through the authorized controller.
5. Explicitly transfer, inspect the verified acknowledgement, then explicitly
   request execution. Do not automatically retry uncertain execution outcomes.

`.pyc` files are CPython bytecode, not portable native executables. Receivers check
the header without unmarshalling its contents. ELF checks cover executable format,
machine/class/endianness, program-header bounds, and configured interpreter.
Approval and the pinned image remain responsible for artifact behavior and full
dependency compatibility; format checks are not a sandbox.

## Public API and migration

`Node`, `Client`, and `Server` accept `trusted_context=None`. The context's local
node identity must match the component. Supply the server's explicit
`allowed_node_ids` as before, in addition to the controller's peer policy.

```python
# node is an already started, controller-provisioned Node.
ack = node.send_artifact("node-b", "/prepared/hello.pyc", "python-pyc")
# ack confirms verified receipt only. No worker has run yet.
result = node.execute_artifact("node-b", ack.digest)
print(result.status)
```

Direct clients expose `send_artifact(path, kind)` and
`execute_artifact(digest)`. Valid kinds are `python-pyc` and `linux-elf`.
`send_artifact` returns `ArtifactAck`; execution returns
`ExecuteResponse(request_id, node_id, status, error=None)`. Output is activity data,
not part of the peer execution response. Transport/protocol failures invalidate
the connection until explicit reconnection. A valid worker-failure response
permits a fresh transfer and execution on the same connection.

The old `send_code`, source examples, `ExecuteRequest.code_block`, and
`executor.execute_code` interfaces are removed. Execution requests now carry a
digest and security run ID. Handshakes explicitly require protocol version 2;
unversioned or unsupported peers are rejected without source fallback.

The node CLI's `--demo` argument now names a prebuilt artifact;
`--artifact-kind` selects its kind. `node.main(..., trusted_context=...)` is the
controller injection entrypoint. Standalone artifact-demo invocation fails closed.
For the four-node demonstration, the controller calls
`protocol.examples.demo_main([artifact_path, "--kind", kind], nodes=nodes)` with
four already started, mutually connected, provisioned nodes. It performs twelve
explicit transfer/execute pairs. The controller owns observer lifecycle and node
cleanup. `demo_hello_world.sh` has no environment-based authorization bypass and
fails closed when invoked without controller injection.

## Transfer and cleanup contract

Frames remain newline-delimited JSON capped at 64 KiB. The sequence is offer,
acceptance, ordered base64 chunks (at most 32 KiB raw each), commit, and verified
acknowledgement. An acceptance is not a verified acknowledgement. The maximum
artifact size is 16 MiB.

The client uses one absolute 30-second deadline from sending the offer through
the final acknowledgement. The server separately bounds offer reading and gives
an accepted offer one absolute 30-second transfer budget; chunks never reset it.
This avoids charging idle time before an offer against its accepted transfer.

Each authenticated connection may stage one artifact. It is bound to the peer,
security run, and transfer, is single-use, and expires after 30 seconds. Receiver
expiry starts at verification; the client's local timer starts at acknowledgement
receipt, so the receiver may expire first. Its next application request must be
execution. Background health pings defer while staged; infection and additional
transfer calls reject locally. Expiry requires explicit reconnection.

Receivers stream bytes to private temporary storage under a receiver-generated
digest name. They verify identity, policy, length, digest, runtime, and format,
then recheck policy and disk contents before launch. The pinned interpreter runs
bytecode in isolated mode; native executables launch directly. No shell is used.

Files are removed on completion, failure, expiry, observed disconnect, or shutdown.
File-close errors still trigger directory cleanup, and staging/socket I/O errors
cannot bypass connection-capacity release. A filesystem that refuses deletion can
still prevent physical removal; cleanup errors are logged without artifact paths.
Synchronous execution detects disconnect when request handling resumes. Execution
deadlines and managed process-group cleanup bound the worker interval; controller
resource limits remain a separate prerequisite.

Output readers use nonblocking descriptor polling and own their pipe closure.
After managed cleanup, they finish draining available output within a bounded
grace interval, including when an inherited writer remains open. Incomplete output
is marked truncated. Shutdown never closes a buffered stream underneath a reader
that could hold its lock.

## Observer boundary and saved-run compatibility

Activity is projected to bounded scalar fields before entering the reporter's
1,000-entry queue, then validated again before observer buffering or SQLite
persistence. Fields describe kind, digest prefix, size, peers, correlation,
transfer/verification/execution stage, and outcome. Payload fields, paths, raw
transfer records, source previews, and arbitrary error text are rejected. No
artifact upload/download/storage endpoint is added to the observer.

Worker stdout/stderr still tee to the receiving terminal and retain at most 8 KiB
per stream. Additional truncation may be needed to keep JSON-escaped reports below
the 64 KiB observer frame limit. Empty output retains status-only completion.
The exclusion prevents direct artifact transfer to the observer; it does not
redact content an approved executable deliberately prints.

Observer run IDs remain mutable reporting context and confer no artifact
authority. Existing loss accounting, late-run attribution, live cursors, saved
event pagination, frame playback, and observer controls are preserved. New events
show artifact metadata; historical saved source previews remain readable. Additive
event metadata needs no SQLite schema migration.

See [test commands and coverage](../tests/README.md) for the verification boundary.
