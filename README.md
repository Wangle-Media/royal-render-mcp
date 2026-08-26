# Royal Render MCP Server

An [MCP](https://modelcontextprotocol.io) server that lets an AI assistant (Claude
Code, Claude Desktop, etc.) monitor and drive a [Royal Render](https://www.royalrender.de)
render farm - query the queue, control jobs and render nodes, and submit new jobs  - 
through natural language.

It wraps Royal Render's official Python API (`libpyRR`) and exposes it as MCP tools
over stdio.

## Requirements

- **Royal Render 9.x installed and configured** on the machine running the server
  (the `RR_ROOT` environment variable must be set by `rrWorkstationInstaller`).
- **Python 3.11** - `libpyRR` is a version-locked native module; this build targets
  the `libpyRR311` binary that ships with RR 9.1.
- Network access to your `rrServer`.

## Install

Create the virtualenv on a **local disk**, not on a Dropbox/network share - pip into
a synced folder is extremely slow and pollutes Dropbox with thousands of files.

```bash
py -3.11 -m venv C:\Users\<you>\venvs\rr-mcp
C:\Users\<you>\venvs\rr-mcp\Scripts\python -m pip install -e "E:\path\to\royal-render-mcp"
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
> (~60 seconds). Subsequent runs are fast.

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
backslash is an escape character, so a UNC root needs **four** backslashes to
survive decoding as two:

```json
"env": { "RR_ROOT": "\\\\\\\\server\\\\share\\\\RR" }
```

Written with two, it decodes to `\server\share\RR` and every tool fails with
`RR SDK python folder not found` naming a path that looks almost correct. The
server now repairs that case automatically and writes the corrected value back to
the environment, but the config is better fixed at source. `--selftest` prints the
`rr_root` it resolved, which is the quickest way to confirm.

## Authentication

By default the server connects anonymously (demo mode), which works from inside your
studio network. If your `rrServer` requires authentication (rrConfig → rrLogin), set:

```
RR_USER=<username>
RR_PASSWORD=<password>
```

## Tools

| Tool | Purpose |
| --- | --- |
| `list_jobs` | List/filter the queue by user, project, scene, or status (`user`/`project` are exact; `scene_contains` is substring with include/exclude words) |
| `get_job` | Full details for one job (by RR short id, e.g. `{85Ob}`) |
| `get_job_log` | Read a job's render/script log (`rrJobdata\<folder>\log`); `kind`: `post` \| `render` \| `finished` \| `all` - e.g. `contains="OIIO"` for the previews colour/timing lines |
| `list_clients` | All render nodes: hardware, status, per-thread activity |
| `farm_status` | One-glance summary: nodes online, threads rendering, cores, CPU |
| `job_command` | `enable`/`disable`/`restart`/`clear_errors`/`approve`/`disapprove` and (confirm-gated) `delete`/`abort`/`reset_delete_frames` |
| `set_job_settings` | Change priority, frame range, division, or `max_clients` (cap a job to N nodes) |
| `rerun_scripts` | Re-run a finished job's `post`/`finished` scripts (e.g. regenerate previews). Re-runs all scripts of that phase (incl. ShotGrid upload) |
| `client_command` | `enable`/`disable`/`reload_config`/`wake` and (confirm-gated) `restart_client`/`reboot`/`shutdown` |
| `submit_job` | Submit a new render job (Maya/Houdini/Nuke/Blender/Execute) via `rrSubmitterconsole`, so the farm's on-submission plugins run; carries tracking metadata (`project`, `custom_seq`, `custom_shot`, `user_name`); `dry_run` exports XML instead |

### Safety: confirm-token pattern

Destructive tools refuse to run unless called with `confirm=true`. Without it they
return a **preview** listing exactly which jobs/nodes *would* be affected, so the
assistant must consciously opt in before anything is deleted, aborted, or rebooted.

## Architecture

```
rr_mcp/
  server.py      FastMCP app + @mcp.tool definitions (stdio)
  rr_client.py   connection wrapper: sys.path bootstrap, single global lock, reconnect
  jobs.py        list / get / command / modify job logic
  clients.py     client list + commands + farm aggregation
  submit.py      new-job submission (XML export + rrSubmitterconsole)
  serialize.py   native RR objects -> JSON-safe dicts
  enums.py       friendly-name -> RR command/filter enum maps
  rrmods.py      lazy, cached import of libpyRR / rrJob / rrSubmit
```

`libpyRR` is single-threaded and its `tcp` object reconnects per command, so every RR
call is funnelled through one process-wide lock and the connection is dropped/rebuilt
on error.

## License

MIT
