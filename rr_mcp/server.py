"""Royal Render MCP server (stdio).

Exposes the render farm as MCP tools: query jobs/clients, control jobs and nodes,
and submit new render jobs. Every RR call is serialized through a single process-wide
lock (see :mod:`rr_mcp.rr_client`).
"""

from typing import Optional

from mcp.server.fastmcp import FastMCP

from . import clients as _clients
from . import jobs as _jobs
from . import submit as _submit
from .rr_client import get_client

mcp = FastMCP("royal-render")


# --------------------------------------------------------------------------- reads
@mcp.tool()
def list_jobs(
    user: str = "",
    project: str = "",
    scene_contains: str = "",
    status: str = "all",
    limit: int = 50,
) -> dict:
    """List jobs in the Royal Render queue.

    status: one of all | rendering | finished | disabled | idle | waiting.
    user and project are EXACT matches (e.g. the full submitting account name,
    not a prefix); scene_contains is a substring word-match over the scene path
    and supports include/exclude words like 'shot34 beauty -background'.
    Filtering reduces load on large queues.
    """
    return _jobs.list_jobs(get_client(), user, project, scene_contains, status, limit)


@mcp.tool()
def get_job(job_id: str) -> dict:
    """Get full details for a single job by its RR short id (e.g. '{85Ob}')."""
    return _jobs.get_job(get_client(), job_id)


@mcp.tool()
def get_job_log(job_id: str, kind: str = "post", tail: int = 200, contains: str = "") -> dict:
    """Read a job's RR render/script log (from rrJobdata\\<folder>\\log).

    kind: 'post' (post-render/finished scripts — includes the previews stdout),
    'render' (the per-frame render log), 'finished', or 'all'.
    Use contains to filter lines (e.g. 'OIIO' or 'ffmpeg'), tail for the last N lines.
    """
    return _jobs.get_job_log(get_client(), job_id, kind, tail, contains)


@mcp.tool()
def list_clients(include_threads: bool = True) -> dict:
    """List all render nodes (clients) with hardware, status and per-thread activity."""
    return _clients.list_clients(get_client(), include_threads)


@mcp.tool()
def farm_status() -> dict:
    """One-glance farm summary: nodes online, threads rendering, cores, average CPU."""
    return _clients.farm_status(get_client())


# ------------------------------------------------------------------------ job control
@mcp.tool()
def job_command(job_ids: list[str], action: str, confirm: bool = False) -> dict:
    """Send a command to one or more jobs.

    action: enable | disable | restart | clear_errors | approve | disapprove
    Destructive (require confirm=true): delete | abort | reset_delete_frames.
    Without confirm, destructive actions return a preview of what would be affected.

    Commands are applied server-side with a propagation delay (measured ~5-10s):
    a read issued immediately after can still show the old state, so re-read
    before concluding a command did not take. 'restart' resets the job into
    'First Check' and leaves it DISABLED (verified live); follow with 'enable'
    to run it again.
    """
    return _jobs.job_command(get_client(), job_ids, action, confirm)


@mcp.tool()
def rerun_scripts(job_ids: list[str], kind: str = "post") -> dict:
    """Re-run a finished job's post-render (kind='post') or finished (kind='finished')
    scripts — e.g. to regenerate previews or A/B a post-script change. Re-runs ALL
    scripts of that phase, so ShotGrid/publish steps run again too.
    """
    return _jobs.rerun_scripts(get_client(), job_ids, kind)


@mcp.tool()
def set_job_settings(
    job_ids: list[str],
    priority: Optional[int] = None,
    seq_start: Optional[int] = None,
    seq_end: Optional[int] = None,
    seq_step: Optional[int] = None,
    division: Optional[str] = None,
    max_clients: Optional[int] = None,
    abort_lower_priority: Optional[bool] = None,
) -> dict:
    """Modify settings for one or more jobs: priority, frame range, division,
    max_clients (the 'maximum clients at a time' cap — set 1 to keep a job on a
    single node), and abort_lower_priority ('abort jobs with lower priority' —
    with a high priority this PREEMPTS running lower-priority jobs on the
    clients this job can use; their in-flight frames re-render later)."""
    return _jobs.set_job_settings(
        get_client(), job_ids, priority, seq_start, seq_end, seq_step, division,
        max_clients, abort_lower_priority,
    )


# --------------------------------------------------------------------- client control
@mcp.tool()
def client_command(client_names: list[str], action: str, confirm: bool = False) -> dict:
    """Send a command to one or more render nodes.

    action: enable | disable | reload_config | wake
    Disruptive (require confirm=true): restart_client | reboot | shutdown.
    """
    return _clients.client_command(get_client(), client_names, action, confirm)


# --------------------------------------------------------------------------- submission
@mcp.tool()
def submit_job(
    scene_file: str,
    app: str,
    app_version: str = "",
    renderer: str = "",
    layer: str = "",
    image_output: str = "",
    seq_start: int = 1,
    seq_end: int = 1,
    seq_step: int = 1,
    priority: Optional[int] = None,
    division: str = "",
    user_name: str = "",
    project: str = "",
    custom_seq: str = "",
    custom_shot: str = "",
    custom_version: str = "",
    extra_vars: Optional[dict] = None,
    dry_run: bool = False,
) -> dict:
    """Submit a new render job to the farm.

    app is the RR render-app name ("Maya", "Houdini", "Nuke", "Blender", or
    "Execute" for a command line). Set dry_run=true to export the job as XML
    without submitting (useful for testing).

    Submission goes through rrSubmitterconsole so the farm's on-submission
    plugins run. On farms where those hooks register jobs with production
    tracking, `project` (and usually `custom_seq`/`custom_shot`) must name
    entities that tracking system knows, or the submission is rejected — the
    hook's rejection text comes back in `output`. Note the hooks' side effects
    are real: a successful submit may create tracking entities.
    """
    return _submit.submit_job(
        get_client(), scene_file, app, app_version, renderer, layer, image_output,
        seq_start, seq_end, seq_step, priority, division, user_name,
        project, custom_seq, custom_shot, custom_version,
        extra_vars, dry_run,
    )


def selftest():
    """Connect and print farm/queue counts. Run: python -m rr_mcp --selftest"""
    import json
    import os

    from .rr_client import RRClient

    # A UNC root that lost its prefix to JSON escaping must be repaired, and a
    # correct one left alone. This shipped broken -- the config carried
    # "\\server\\share" where JSON needs "\\\\server\\\\share", every tool failed
    # with "SDK python folder not found", and the printed path looked almost
    # right -- so the check runs before anything touches the network.
    assert RRClient._repair_unc(r"\server\share\RR") == r"\\server\share\RR"
    assert RRClient._repair_unc(r"\\server\share\RR") == r"\\server\share\RR"
    assert RRClient._repair_unc("/opt/RR") == "/opt/RR"
    assert RRClient._repair_unc(None) is None
    assert RRClient._repair_unc("") == ""

    client = get_client()
    jobs = _jobs.list_jobs(client, limit=1)
    farm = _clients.farm_status(client)
    print(
        json.dumps(
            {
                "connected": True,
                "rr_root": os.environ.get("RR_ROOT"),
                "jobs_in_queue": jobs["total_in_queue"],
                "clients_total": farm["clients_total"],
                "clients_enabled": farm["clients_enabled"],
                "threads_rendering": farm["threads_rendering"],
            },
            indent=2,
        )
    )
