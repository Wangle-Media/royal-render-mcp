# Royal Render MCP Server

Talk to your [Royal Render](https://www.royalrender.de) farm in plain language.

This is an [MCP](https://modelcontextprotocol.io) server that gives an AI assistant
(Claude Code, Claude Desktop, and others) real access to your render farm: what is
queued, what is rendering, why a shot is late, which node has quietly stopped working,
and how to submit the next job. It wraps Royal Render's official Python API
(`libpyRR`) and exposes it as MCP tools over stdio.

Instead of opening the farm manager and reading logs by hand, you ask:

> *"What's rendering right now?"*
> *"Why did shot 42 take three times longer than the others?"*
> *"Has this node actually completed a render this week, or just been online?"*
> *"Submit the comp once the render pass finishes."*

---

## How it fits together

```mermaid
flowchart LR
    You["You<br/><i>plain language</i>"] --> Assistant["AI assistant<br/>Claude Code / Desktop"]
    Assistant -->|MCP over stdio| Server["Royal Render<br/>MCP server"]
    Server -->|libpyRR| RRServer["rrServer"]
    Server -.->|reads job logs| Logs[("Job log<br/>archive")]
    Server -.->|submits via console| Submitter["rrSubmitter<br/>console"]
    RRServer --> Nodes["Render nodes"]
    Submitter --> RRServer

    style You fill:#e8f0fe,stroke:#4a76c7,color:#12233f
    style Assistant fill:#e8f0fe,stroke:#4a76c7,color:#12233f
    style Server fill:#dbeedd,stroke:#3f8a52,color:#12331c
    style RRServer fill:#fdf0d9,stroke:#c08a2e,color:#3a2a08
    style Nodes fill:#fdf0d9,stroke:#c08a2e,color:#3a2a08
    style Logs fill:#f2eef8,stroke:#7a5ea8,color:#241a38
    style Submitter fill:#f2eef8,stroke:#7a5ea8,color:#241a38
```

Submissions deliberately go through `rrSubmitterconsole` rather than a direct API
call, so **your farm's own on-submission plugins run** (production-tracking hooks,
naming validation, and so on) and their rejection messages come back to you intact.

---

## What you can do with it

The tools group into four jobs. You rarely name a tool: you ask a question, and the
assistant picks.

```mermaid
flowchart TD
    Q{"What do you<br/>want to know?"}

    Q --> W["<b>WATCH</b><br/>what is happening now"]
    Q --> D["<b>DIAGNOSE</b><br/>why something went wrong"]
    Q --> C["<b>CONTROL</b><br/>change what the farm is doing"]
    Q --> S["<b>SUBMIT</b><br/>put new work on"]

    W --> W1["farm_status<br/>list_jobs / get_job<br/>list_clients"]
    D --> D1["job_events<br/>job_diagnose<br/>job_frame_times<br/>node_history / node_triage<br/>get_job_log"]
    C --> C1["job_command<br/>set_job_settings<br/>client_command<br/>rerun_scripts"]
    S --> S1["list_presets<br/>build_submission<br/>submit_job / submit_jobs"]

    style Q fill:#eceff4,stroke:#5b6577,color:#1b2430
    style W fill:#e8f0fe,stroke:#4a76c7,color:#12233f
    style D fill:#f2eef8,stroke:#7a5ea8,color:#241a38
    style C fill:#fdf0d9,stroke:#c08a2e,color:#3a2a08
    style S fill:#dbeedd,stroke:#3f8a52,color:#12331c
    style W1 fill:#f7faff,stroke:#9db4d8,color:#1b2430
    style D1 fill:#faf8fd,stroke:#b3a3cf,color:#1b2430
    style C1 fill:#fefaf2,stroke:#dcc08a,color:#1b2430
    style S1 fill:#f4faf5,stroke:#a3c9ae,color:#1b2430
```

### Watch

*"What's rendering?"* → `farm_status` gives one line per node and the jobs on them.
`list_jobs` filters the queue by user, project, scene text or status. `get_job` opens
one job up in full.

### Diagnose

This is the part that saves afternoons.

- **`job_events`** replays a job's whole life: every dispatch, completion, error and
  abort, with timestamps and which node each came from. The answer to *"why is this
  shot late"* is usually visible in one read.
- **`job_diagnose`** sorts failures into causes: network, disk, memory, crash, GPU
  driver, license, renderer. It reports per node, with sample messages. Genuine
  failures it cannot place come back as `unclassified` rather than being guessed into
  a plausible-looking bucket.
- **`job_frame_times`** gives average seconds per frame and flags freeze events, which
  is how you size a freeze timeout without aborting healthy slow frames.
- **`node_history` / `node_triage`** answer *"is this machine actually working?"* by
  reading the retained render logs. Crucially, a node that only runs post-render
  scripts is **not** counted as rendering, because a broken node keeps doing that long
  after it stops producing frames. They also flag an empty `LicenseFlags = ""` in a
  Cinema 4D render log's startup header, a sign the node never obtained a license for
  that session, which otherwise reads as a generic crash and gets misdiagnosed as a
  hardware fault.

### Control

`job_command` enables, disables, restarts and (with an explicit confirmation)
deletes or aborts. `set_job_settings` changes priority, frame range, node cap, and
the preempt-lower-priority flag. `client_command` enables or wakes nodes.

### Submit

`list_presets` and `build_submission` handle the boilerplate and, importantly,
**resolve the output version for you** (see below). `submit_job` sends one job;
`submit_jobs` sends several that depend on each other.

---

## Dependent passes: render, then comp

A comp cannot start until its render finishes. Express that by giving the first job a
`pre_id` and the second a `wait_for_pre_ids`, and submitting them **together**:

```mermaid
sequenceDiagram
    participant A as Assistant
    participant S as MCP server
    participant Q as Farm queue
    participant N as Render nodes

    A->>S: submit_jobs([render pre_id=1,<br/>comp wait_for_pre_ids=[1]])
    S->>Q: one submission, two jobs
    Q->>N: render starts
    Note over Q: comp sits in "Wait for 1 job"
    N-->>Q: render finished
    Q->>N: comp starts automatically
```

Those ids are scoped to a single submission, which is why dependent jobs have to go in
together rather than as two separate calls.

---

## Output versions are never overwritten by default

`build_submission` resolves the output version to **the next unused one**, so a
re-render lands beside its predecessor instead of destroying it.

```mermaid
flowchart LR
    Ask["build_submission<br/>(no version given)"] --> Scan{"Scan output<br/>folder"}
    Scan -->|"v001, v003 exist"| Next["Use v004<br/><i>next unused</i>"]
    Scan -->|"nothing yet"| First["Use v001"]

    Pin["build_submission<br/>version='003'"] --> Exists{"Does v003<br/>exist?"}
    Exists -->|no| Fine["Use v003"]
    Exists -->|yes| Warn["Use v003<br/><b>+ WARNING:<br/>this overwrites</b>"]

    style Ask fill:#dbeedd,stroke:#3f8a52,color:#12331c
    style Pin fill:#fdf0d9,stroke:#c08a2e,color:#3a2a08
    style Next fill:#f4faf5,stroke:#a3c9ae,color:#1b2430
    style First fill:#f4faf5,stroke:#a3c9ae,color:#1b2430
    style Fine fill:#f4faf5,stroke:#a3c9ae,color:#1b2430
    style Warn fill:#fbe6e4,stroke:#c0564a,color:#3b1512
    style Scan fill:#eceff4,stroke:#5b6577,color:#1b2430
    style Exists fill:#eceff4,stroke:#5b6577,color:#1b2430
```

Gaps are never reused: a missing version usually means it was cleaned up, and reusing
the number would quietly mix two different renders under one name. Pinning a version
is a deliberate per-project choice, and if it would overwrite, the result says so.

---

## Safety: destructive things ask first

```mermaid
flowchart LR
    Call["job_command<br/>action=delete"] --> Gate{"confirm=true?"}
    Gate -->|no| Preview["<b>Preview only</b><br/>lists exactly what<br/>WOULD be affected<br/><i>nothing is sent</i>"]
    Gate -->|yes| Execute["Execute<br/>then re-query to<br/>confirm it landed"]

    style Call fill:#eceff4,stroke:#5b6577,color:#1b2430
    style Gate fill:#fdf0d9,stroke:#c08a2e,color:#3a2a08
    style Preview fill:#dbeedd,stroke:#3f8a52,color:#12331c
    style Execute fill:#fbe6e4,stroke:#c0564a,color:#3b1512
```

`delete`, `abort`, `reset_delete_frames`, `restart_client`, `reboot` and `shutdown`
all refuse to run without `confirm=true`, returning a preview instead. The assistant
has to consciously opt in before anything is destroyed.

Two farm behaviours worth knowing, both measured rather than assumed:

- Commands take **about 5 to 10 seconds** to propagate. A read immediately afterwards
  can still show the old state, so re-read before concluding a command failed.
- Deleting a job that is **actively rendering** is not instant: it goes
  disabled-but-present and only leaves once the node releases it (around 35 seconds).
  Confirm deletes by re-querying, not by the acknowledgement.

---

## Tools

| Tool | Purpose |
| --- | --- |
| **Watch** | |
| `farm_status` | One line per node: online, rendering what, CPU/GPU |
| `list_jobs` | Filter the queue by user, project, scene text or status (`user`/`project` are exact; `scene_contains` supports include/exclude words like `shot34 beauty -background`) |
| `get_job` | Everything about one job, by its short id |
| `list_clients` | All nodes with hardware and per-thread activity |
| **Diagnose** | |
| `job_events` | Full event timeline for a job, per node; `failures_only` drops the bookkeeping |
| `job_diagnose` | Failures sorted into causes, tallied per node, with samples |
| `job_frame_times` | Average seconds per frame, freeze events, freeze-timeout floor |
| `node_history` | Has this node actually completed renders, and when did it last succeed? |
| `node_triage` | All nodes ranked worst first, joining queue faults with real render outcomes |
| `job_assignment` | Which nodes a job is allowed to run on (read-only, see the note below) |
| `get_job_log` | The raw log; `kind`: `post` \| `render` \| `finished` \| `all`, filterable with `contains` |
| **Control** | |
| `job_command` | `enable`/`disable`/`restart`/`clear_errors`/`approve`/`disapprove`, plus confirm-gated `delete`/`abort`/`reset_delete_frames` |
| `set_job_settings` | Priority, frame range, division, `max_clients`, `abort_lower_priority` |
| `client_command` | `enable`/`disable`/`reload_config`/`wake`, plus confirm-gated `restart_client`/`reboot`/`shutdown` |
| `rerun_scripts` | Re-run a job's `post`/`finished` scripts, e.g. to regenerate previews. Runs **all** scripts of that phase, including any publish or upload step |
| **Submit** | |
| `list_presets` | Available render-app presets and what each is for |
| `build_submission` | Preset plus scene into a ready submission, resolving the output version |
| `submit_job` | Submit one job, with tracking metadata; `dry_run` exports the XML instead |
| `submit_jobs` | Submit several jobs together so they can depend on each other |

> **A note on `job_assignment`.** Restricting a job to particular nodes can be read but
> not set through this server. The library accepts the setting and reads it back in
> memory, but the XML export drops it and the job arrives on the queue unrestricted;
> job modification has no assignment field either. Rather than offer a parameter that
> silently does nothing while looking like a working safety control, only the read is
> exposed. Change a restriction in Royal Render's own control application.

---

## Requirements

- **Royal Render 9.x installed and configured** on the machine running the server
  (`rrWorkstationInstaller` sets the `RR_ROOT` environment variable).
- **Python 3.11** - `libpyRR` is a version-locked native module and this build targets
  the `libpyRR311` binary shipped with RR 9.1.
- Network access to your `rrServer`.

## Install

Create the virtualenv on a **local disk**, not on a synced or network share: pip into
a synced folder is extremely slow and leaves thousands of files to synchronise.

```bash
py -3.11 -m venv C:\Users\<you>\venvs\rr-mcp
C:\Users\<you>\venvs\rr-mcp\Scripts\python -m pip install -e <path-to-this-repo>
```

## Verify

```bash
C:\Users\<you>\venvs\rr-mcp\Scripts\python -m rr_mcp --selftest
```

Expected output (numbers reflect your farm):

```json
{
  "connected": true,
  "jobs_in_queue": 312,
  "clients_total": 7,
  "clients_enabled": 7,
  "threads_rendering": 0
}
```

> The **first** connection copies RR's native modules to `%TEMP%\rrbin64_py`
> (about 60 seconds). Later runs are fast.

## Configure your MCP client

### Claude Code

```bash
claude mcp add royal-render -- C:\Users\<you>\venvs\rr-mcp\Scripts\python.exe -m rr_mcp
```

### Claude Desktop (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "royal-render": {
      "command": "C:\\Users\\<you>\\venvs\\rr-mcp\\Scripts\\python.exe",
      "args": ["-m", "rr_mcp"]
    }
  }
}
```

### Setting `RR_ROOT` explicitly (UNC paths need FOUR backslashes)

The server finds RR from the `RR_ROOT` environment variable, falling back to the
Windows registry. If you set it in an MCP config, remember the file is JSON and a
backslash is an escape character, so a UNC root needs **four** backslashes to survive
decoding as two:

```json
"env": { "RR_ROOT": "\\\\\\\\server\\\\share\\\\RR" }
```

Written with two, it decodes to `\server\share\RR` and every tool fails with
`RR SDK python folder not found`, naming a path that looks almost correct. The server
repairs that case automatically and writes the corrected value back, but the config is
better fixed at source. `--selftest` prints the `rr_root` it resolved, which is the
quickest way to confirm.

## Authentication

By default the server connects anonymously, which works from inside a studio network.
If your `rrServer` requires authentication (rrConfig, rrLogin tab), set:

```
RR_USER=<username>
RR_PASSWORD=<password>
```

---

## Architecture

```
rr_mcp/
  server.py       FastMCP app + @mcp.tool definitions (stdio)
  rr_client.py    connection wrapper: sys.path bootstrap, global lock, fresh connection per call
  jobs.py         list / get / command / modify job logic
  clients.py      node list, commands, farm aggregation, assignment reads
  diagnostics.py  event timelines, failure taxonomy, frame timing, node history and triage
  presets.py      per-app submission presets and output-version resolution
  submit.py       new-job submission (XML export + rrSubmitterconsole)
  serialize.py    native RR objects -> JSON-safe dicts
  enums.py        friendly-name -> RR command/filter enum maps
  rrmods.py       lazy, cached import of libpyRR / rrJob / rrSubmit
tests/            logic tests against a mocked connection; no farm required
```

`libpyRR` is single-threaded, so every call is funnelled through one process-wide
lock. Each call also gets a **fresh connection**: the connection object caches job
data, and a reused one silently under-reports on later queries, which is a far worse
failure than the fraction of a second a reconnect costs.

## Tests

```bash
C:\Users\<you>\venvs\rr-mcp\Scripts\python -m pytest tests/ -q
```

They run against a mocked connection layer, so no farm is needed. Several tests are
paired with a deliberately broken partner that asserts the check actually notices: a
check nobody has watched fail is not evidence.

## Known limitation: partial job records, and why `scene_contains` under-reports

rrServer does not return a `jobInfo` for every job. Older and finished jobs commonly
come back as **min-info only**, carrying `id`, `user`, `app` and `project` and nothing
else. Those records are now reported as `detail: "minimal"`, and `list_jobs` adds a
`minimal_detail` count plus a `warning` when any are present. **A `null` scene means
"not returned", not "empty" — check `detail` before drawing a conclusion.**

The same gap sits underneath the server-side filter, so `scene_contains` cannot match a
job whose scene it never received. It fails *silently*, returning a small result rather
than an error. **Treat any filtered list as a lower bound, never an inventory.**

Measured on a 570-job queue (2026-09-29): `scene_contains="fusion"` returned **4** jobs
while the project actually had **69** Fusion comp jobs. `scene_contains` is also
case-sensitive — `comp` matched 25 where `CMP` matched 5. The `project` filter returned
0 for both `"The Blackout"` and `"the blackout"` on jobs whose `get_job` clearly
reports `project: "The Blackout"`, so it appears to match some other field; prefer
`user` + `status`, which do work.

To enumerate a project exhaustively, read RR's own job-data folders instead:

```
<RR_ROOT>/rrJobdata/<project>/<firstChar>/<JOBID>_<hash>_<App>__<truncated scene>
```

The folder name carries the job id and app; `log/*.txt` inside holds the full scene
path, so the exact scene version is recoverable. Note `<project>` is RR's own
space-stripped name (`theblackout`), and a job submitted **without**
`CompanyProjectName` lands in a folder named after whatever RR derived from the scene
path — typically the client directory, which creates convincing-looking phantom
projects.

## License

MIT

## Known limitation: `submit_job` and `set_job_settings` fail with boost-python signature errors

Both tools can fail with a C++ signature mismatch rather than a useful message.
Observed live on 2026-09-30/10-01 against RR 9.1.16:

```
submit_job:        Python argument types in rrJob.exportJobAsXml_MultiAdd(_JobBasics, bool)
                   did not match C++ signature:
                   exportJobAsXml_MultiAdd(class rrJ::_JobSubmitter job, bool withSettings)

set_job_settings:  Python argument types in _rrTCP.jobModify(_rrTCP, list, _SettingsOnly, _SettingsOnly)
                   did not match C++ signature:
                   jobModify(class _rrTCP {lvalue} self, class boost::python::list jobID,
                   struct rrJ::_SettingsOnly settings, struct rrJ::_SettingsOnly changeFlags)
```

**Unverified hypothesis — two libpyRR builds, two class registries.** `bin/win64` ships
both `libpyRR<ver>.pyd` and `libpyRR<ver>_submit.pyd`. `rr_modules()` loads the core lib
(via `load_rrlib`) while `rr_submit_module()` loads the submit lib (via `load_rrsubmit`).
Each registers its *own* boost-python `_JobSubmitter` / `_SettingsOnly` types. Handing the
core build's object to a submit-build function is then refused, and boost names the
argument by its nearest registered type — which is exactly the `_JobBasics` in the error,
even though `_build_job` constructs `rrJob._JobSubmitter()`.

The strongest evidence is ordering: `set_job_settings(priority=50)` **succeeded** on six
jobs, then every later call failed — the failures all came *after* the first `submit_job`
in the same process had imported `rrSubmitLib`.

If so, the fix is to take the job/settings classes from the same module that owns the
function being called, rather than always from the cached core `rrJob`.

**Not confirmed**, because the identity check could not be reproduced outside the server's
own environment: `load_rrlib` refuses both Python 3.11 and 3.14 standalone
(`Unable to load RR module for python version ...`) despite 3.11 being the supported
version, so the comparison needs running inside the configured venv with its synced
`rrbin64_py` folder.

**Workaround meanwhile:** write the `RR_Job_File` XML by hand and submit it with
`<RR_ROOT>/bin/win64/rrSubmitterconsole.exe <file.xml>`. That path is reliable. Note that
new jobs arrive `approved_main: false` and need `job_command(action="approve")`, and that
**in a multi-job file the shot/sequence custom fields must be repeated inside every
`<Job>` block** — set once at the top, all jobs inherit the first job's identity, which
silently mislinks every resulting ShotGrid Version to the first shot.
