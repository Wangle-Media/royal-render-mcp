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

### Farm File Cache node (design, 2026-12-06)

A Fusion node that works like Houdini's File Cache: drop it into the flow after
an expensive branch, press **Render on Farm**, keep working. The farm renders
that branch in the background; the node reads the cached frames back as they
land and from then on the comp downstream is fast.

**Form.** A macro (group) the artist adds from the Tools menu, so it lives in the
comp, survives copy/paste and needs no plugin install on render nodes:

```
In ─┬───────────────────────────────┐
    └─> Saver (versioned EXR, PIZ)   │
        Loader (same path) ──> Switch(live | cache) ─> Out
```

**Controls** (macro inputs, buttons run a Python script):

| Control | Does |
|---|---|
| Name | cache name; path = `<shot>/<task>/work/images/<shot>_<task>_<name>_v###/<same>.####.exr` |
| Version | current cache version; **Version Up** button (`v###+1`, empty folder) |
| Range | comp range / custom start-end-step |
| Source | **Live** (pass input through) / **Cache** (read the Loader) / **Auto** (cache once complete) |
| Render on Farm | snapshot + submit (below); stores job ids on the node |
| Render Local | render this branch in the open Fusion (small caches) |
| Status line | `farm: {+XY1a} 412/827 frames, ETA 18 min, 0 suspect` / `on disk 827/827 PIZ ok` |
| Refresh | re-read farm job + check_output; reload the Loader |

**Render on Farm, step by step.**
1. Save the comp (the artist's file stays the one they work in).
2. Write a **snapshot comp** next to the cache: `<cache folder>/_farm/<name>_v###.comp`,
   in which every other Saver is passed through, this cache's Saver is on, and the
   Switch is set to Live. The farm reads the snapshot, so the artist keeps
   editing the real comp without changing what renders (nodes read scenes live).
3. Submit the snapshot with `submit_xml` from the Fusion XML template: SG
   seq/shot/project fields per job, the job's scripts as a pre-render (no
   SG Version / review movie unless asked), comp priority, GPU-memory requirement
   copied from the comp's needs, and the frame step equal to the inputs' step
   (the comp-step trap).
4. Store numeric job id + version on the node; the Loader already points at the
   cache path, so frames appear as they land.
5. Version the cache up only when the artist asks or re-renders, never silently:
   a version number promises "newest".

**Watching.** The status line comes from `job_chunks` + `check_output`
(missing / truncated / duplicate frames, PIZ). Fusion has no reliable timer in
scripts, so status refreshes on the Refresh button and when the comp is
loaded; the agent can watch with the same tools in the background.

**Chaining.** Cache B fed by cache A submits both in one XML with
`pre_id` / `wait_for_pre_ids`, so B starts when A finishes.

**Build order.**
1. DONE 2026-12-06: `rr_mcp.fusion.cache` (snapshot via `fuscript` +
   `snapshot.lua`, job XML, script flags, refusal rules) and MCP tools
   `fusion_comp_savers` / `submit_fusion_cache`. Verified on the farm: a test
   comp with three Savers (one inside a group) rendered only the target, 5/5
   frames, no errors, no post scripts. Lessons: RR keys a script by its name
   without spaces CUT TO 20 CHARACTERS (a full-length `PP...=0~0` is ignored);
   the farm's tracker on-submit hook rejects scenes outside project storage.
2. The macro + button scripts calling that library from inside Fusion.
3. Status line, Auto source, chaining.

## Next on the farm side (requested 2026-12-06)

- **OCIO done properly.** One OCIO config per project for previews, nodes and
  DCCs; previews and caches colour-managed from config, not hard-coded paths.
- **RR update check.** Server reports 9.1.13 while the local submitter console
  reports 9.1.16: compare installed builds against the current release, read the
  changelog for fixes that touch what this server works around, plan the update.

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
