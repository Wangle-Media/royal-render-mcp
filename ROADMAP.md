# royal-render-mcp roadmap

Where this server is headed, phased so each stage ships something usable on its own.
Studio-specific values (show names, farm addresses, project paths) deliberately do not
appear here; each studio carries those in its own private notes.

## Phase 1 - Operate: make the farm legible from one place

The highest-value near-term work is absorbing the diagnostic patterns that farm
operators otherwise rebuild as one-off scripts per show:

- **`job_events`** - a job's full event timeline (submitted → checks → received →
  rendered / errored, with timestamps and client names). The raw material of every
  "why is this shot late" question.
- **`job_diagnose`** - classify a job's (or node's) recent failures into an error
  taxonomy: network/UNC, disk/space, memory, application crash, freeze, GPU/driver,
  license, renderer-specific. Log-forensics as a tool instead of an afternoon.
- **`job_frame_times`** - average seconds/frame per job and freeze-event detection,
  the numbers that drive frozen-timeout tuning and capacity planning.
- **`node_history`** - per-client success/failure history over the retained logs
  (when did this machine last complete a job of app X?).
- **Submission chaining** - `PreID` / `WaitForPreID` support in `submit_job`, plus
  multi-job submissions in one XML, so dependent-pass workflows (render pass ->
  comp pass) can be expressed. Also: renderer + required-licenses fields, custom
  `<Custom*>` field pass-through, sequence-division parameters, and post-script
  (`SubmitterParameter`) toggles.
- **Versioned, non-destructive outputs as the default submission posture**: the
  output version is resolved per submission (from tracking data or an increment
  scan), never pinned to a fixed number that overwrites prior renders. A pinned
  overwrite is an explicit opt-in for a project that wants it, not a default.
- **Unit tests** against a mocked tcp layer for the filter, serialization, and
  id-resolution logic, which is where the subtle bugs have lived.

## Phase 2 - Cinema 4D integration

- Submission presets for C4D + GPU renderers, carrying the tracking metadata
  (project / sequence / shot / user) that studio submitter hooks demand.
- **Client assignment tooling** - expose per-job client assignment and client
  groups, so VRAM-heavy scenes can be steered away from smaller-VRAM nodes
  deliberately rather than by crash-and-retry.
- Per-node failure triage built on `job_diagnose`, so a machine that stops
  completing jobs of one app is surfaced instead of silently error-looping.

## Phase 3 - Fusion integration

- Comp submissions with the saver/channel output fields (main + preview outputs),
  and disk-side comp version resolution.
- Combined-mode submissions: comp job chained onto its upstream render job via the
  Phase 1 chaining support.
- Verify the shared publish-plugin guards (e.g. an empty secondary-output glob
  crashing the publish step) are upstream in the farm config rather than patched
  per show.

## Phase 4 - Unreal Engine (MoviePipeline) integration

- MRQ submissions: renderer `MoviePipeline`, preset paths, sequence paths, and the
  license fields, expressed through the generalized submit fields.
- The known false-missing hazard: on slow shared storage, the queue's output scan
  can race the renderer's file flush and re-dispatch finished shots. The fix is
  farm-side (render to node-local storage, atomic copy-back before job completion);
  this server's contribution is a diagnostic that detects the re-dispatch pattern.
- Pre-submit validation hooks (sequence exists, bindings sane) belong to an
  engine-side bridge, not this server; keep the boundary clean.

## Phase 5 - Productionize

- Versioned releases with a changelog; the MCP protocol dependency pinned.
- A runbook README: install, selftest, per-tool examples, failure modes.
- Keep the server farm-only: production-tracking queries (which shots are ready)
  belong to the tracking system's own tooling, composed with this server at the
  agent level rather than baked in.

## Status

Phase 1 and Phase 2 are implemented and verified against a live queue. One Phase 2
item, per-job client assignment, turned out to be unreachable through this server's
submission path and was removed rather than shipped as a parameter that silently does
nothing; what works (reading a job's allowed-node list) is exposed instead. See the
module comments in `submit.py` for the measurements behind that.

## Acceptance criteria

A phase is DONE only when its criteria pass against a live queue, not merely in code
review. Two standing rules inherited from how this server's bugs were actually found:
verify the OUTCOME (read the value back from the farm, list the destination, compare
timestamps), never the call's exit status; and prove every new check CAN fail by
feeding it a case it must reject before trusting a pass.

**Phase 1**
- `job_events`: for a finished job, returns an ordered timeline whose submitted /
  received / finished timestamps match the job's rrControl log lines.
- `job_diagnose`: classifies a retained real-world failure burst into the correct
  buckets; returns "unclassified" (never silence or a guess) for a synthetic log with
  an unknown error; the synthetic-known-error canary is part of the test suite.
- `job_frame_times`: faithfully surfaces the server's per-frame average, and every
  derived figure is arithmetically correct from its inputs and labelled for what it
  is (summed frame cost is not elapsed wall-clock); freeze detection fires on a
  known-freeze log and stays quiet on a clean one.
  (An earlier draft of this criterion demanded agreement with an independently
  derived average. There is no second source of that quantity on the server:
  deriving it from dispatch-to-completion spans measures re-dispatched frame
  INSTANCES, not frame cost, and on a 76-frame job with retries that counts 313.
  A criterion that cannot be measured is worse than none, so it was replaced
  rather than quietly marked passing.)
- `node_history`: independently reproduces a manually-derived forensic result
  (last-success dates per app for one node).
- Chaining: dry-run XML carries PreID/WaitForPreID; a live pair of minimal jobs shows
  the second WAITING until the first finishes, then both are deleted and the queue is
  verified clean.
- Custom fields: every documented field round-trips into the exported XML verbatim.
- Unit tests: green in the pinned venv; suite includes at least one deliberately
  broken fixture per subsystem proving the tests can fail.

**Phase 2**
- `assign_clients`: assignment written to a self-submitted test job is read back from
  the job's stored client list per node; no job not created by the test is modified.
- Submit presets: dry-run XML validated field-by-field; one live submission only on a
  designated test target, deleted after, queue verified clean.
- Node triage: report reproduces the known per-node failure history and names the
  bucket (license vs crash vs memory) per failure window.

**Phase 3**
- Comp submission dry-run XML carries saver/channel output fields; version resolution
  picks the highest on-disk version in a fixture tree, including gap cases.
- Publish-plugin guard verified present in the farm config source (read, not assumed);
  if absent, the fix is committed for review, never hot-patched onto the live share.

**Phase 4**
- MRQ dry-run XML validates renderer/license/preset/sequence fields.
- False-missing detector flags a synthetic re-dispatch pattern (same-second requeue
  after completion) and stays quiet on a clean history.

**Phase 5**
- Version tag + changelog; README runbook walks install -> selftest -> one live query
  on a fresh machine without consulting anything outside the repo.

## Sequencing rationale

Phase 1 first because every later phase consumes it. Phase 2 next wherever C4D is
the live production workload. Fusion follows (comp always trails render). Unreal
lands when an engine-based show is active, since its farm-side storage fix needs a
production to validate against.
