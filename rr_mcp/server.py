"""Royal Render MCP server (stdio).

Exposes the render farm as MCP tools: query jobs/clients, control jobs and nodes,
and submit new render jobs. Every RR call is serialized through a single process-wide
lock (see :mod:`rr_mcp.rr_client`).
"""

from typing import Optional

from mcp.server.fastmcp import FastMCP

from . import chunks as _chunks
from . import clients as _clients
from . import diagnostics as _diag
from . import jobs as _jobs
from . import outputs as _outputs
from . import presets as _presets
from . import scripts as _scripts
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
def get_job_log(job_id: str, kind: str = "post", tail: int = 200, contains: str = "",
                node: str = "") -> dict:
    """Read a job's RR render/script log (from rrJobdata\\<folder>\\log).

    kind: 'post' (post-render/finished scripts - includes the previews stdout),
    'render' (the per-frame render log), 'finished', or 'all'.
    Use contains to filter lines (e.g. 'OIIO' or 'ffmpeg'), tail for the last N lines.
    """
    return _jobs.get_job_log(get_client(), job_id, kind, tail, contains, node)


@mcp.tool()
def list_clients(include_threads: bool = True) -> dict:
    """List all render nodes (clients) with hardware, status and per-thread activity."""
    return _clients.list_clients(get_client(), include_threads)


@mcp.tool()
def farm_status() -> dict:
    """One-glance farm summary: nodes online, threads rendering, cores, average CPU."""
    return _clients.farm_status(get_client())


# -------------------------------------------------------------------- diagnostics
@mcp.tool()
def job_events(job_id: str, limit: int = 200, failures_only: bool = False) -> dict:
    """Ordered event timeline for one job: dispatches, completions, errors and
    aborts with timestamps and the node each came from. The raw material for
    "why is this shot late".

    Set failures_only=true to drop routine bookkeeping. Note the 'event' label is
    an observational name for the log entry's numeric id and is NOT authoritative
    (the same id appears with different meanings); 'text' is what decides.
    """
    return _diag.job_events(get_client(), job_id, limit, failures_only)


@mcp.tool()
def job_diagnose(job_id: str = "", project: str = "", scene_contains: str = "",
                 user: str = "", status: str = "all", limit: int = 200) -> dict:
    """Classify a job's (or a filtered set's) failures into a cause taxonomy:
    NETWORK/UNC, DISK/SPACE, MEMORY, CRASH/FROZE, GPU/DRIVER, LICENSE,
    RENDER/APP, plus 'unclassified' for genuine failures the taxonomy does not
    recognise. Tallies per node, with sample messages.

    Failures are decided by log TEXT, never by the numeric event id, and routine
    job management (checks, dispatches, deliberate preemption) is excluded rather
    than counted as faults.
    """
    return _diag.job_diagnose(get_client(), job_id, project, scene_contains,
                              user, status, limit)


@mcp.tool()
def job_frame_times(job_id: str = "", project: str = "", scene_contains: str = "",
                    user: str = "", status: str = "all", limit: int = 100) -> dict:
    """Per-frame render timing and freeze events, for sizing freeze timeouts and
    capacity planning. Returns each job's average frame seconds plus a summary
    with the slowest observed frame, which is the FLOOR any freeze timeout must
    clear to avoid aborting healthy renders.
    """
    return _diag.job_frame_times(get_client(), job_id, project, scene_contains,
                                 user, status, limit)


@mcp.tool()
def node_history(node: str = "", app_contains: str = "", max_logs: int = 400) -> dict:
    """Per-node render outcomes from the farm's retained job logs: how often a
    machine has actually completed renders, when it last succeeded and last
    failed, filterable by render app or renderer.

    Script-phase logs (pre/post/finished) are counted separately and never as
    render successes: a node can keep running post scripts long after it stopped
    rendering, and conflating the two reports a broken node as healthy. Reads
    RETAINED logs only, so absence of an old success is not proof it never
    happened.
    """
    return _diag.node_history(get_client(), node, app_contains, max_logs)


@mcp.tool()
def node_triage(project: str = "", scene_contains: str = "", user: str = "",
                status: str = "all", limit: int = 200, max_logs: int = 400,
                node: str = "") -> dict:
    """Which render nodes are healthy, and what is wrong with the ones that are not.

    Joins the queue's per-node failure buckets with the retained render logs,
    because either view alone misleads: a node can look busy and fault-free on
    the queue while having completed no render in days. Nodes are ranked worst
    first. A node with no retained history is reported 'unknown', never 'ok'.
    """
    return _diag.node_triage(get_client(), project, scene_contains, user, status,
                             limit, max_logs, node)


@mcp.tool()
def list_presets() -> dict:
    """Available submission presets (render app, renderer, licenses) and what
    each is for. Renderer and license names vary per farm."""
    return _presets.list_presets()


@mcp.tool()
def build_submission(preset: str, scene_file: str, version: str = "",
                     output_dir: str = "", output_stem: str = "",
                     project: str = "", custom_seq: str = "", custom_shot: str = "",
                     user_name: str = "", layer: str = "", image_output: str = "",
                     seq_start: int = 1, seq_end: int = 1,
                     priority: Optional[int] = None) -> dict:
    """Build a submission spec from a preset, resolving the output VERSION.

    By default the version is the next unused one for this output, so a render
    never overwrites its predecessor. Passing `version` explicitly pins it, and
    if that version already exists the result carries a WARNING that the render
    will overwrite: an overwrite is a deliberate per-project choice, never a
    default inherited from a preset.

    Returns {spec, meta}. Feed `spec` to submit_job/submit_jobs (they accept
    these fields directly), or inspect it first.
    """
    return _presets.build_spec(
        preset, scene_file, version=version or None, output_dir=output_dir,
        output_stem=output_stem, project=project, custom_seq=custom_seq,
        custom_shot=custom_shot, user_name=user_name, layer=layer,
        image_output=image_output, seq_start=seq_start, seq_end=seq_end,
        priority=priority,
    )


@mcp.tool()
def job_chunks(job_id: str, check_output: bool = True) -> dict:
    """Per-chunk view of a running job - use this to WATCH a job, not frames_done.

    For every node currently on the job: its chunk range, when it received it,
    elapsed vs expected (job average x frames), node CPU/GPU now, frames of the
    chunk landed in the output folder and how long ago the newest landed.
    suspect=true when a chunk runs >2x its expected time, or the node is idle
    (CPU+GPU <5%) with no frame for >3x the average: read that node's log with
    get_job_log(job_id, kind='render', node=<node>) and act on it. One job-level
    'frames rising' hides a hung chunk that blocks the end of the job.
    """
    return _chunks.job_chunks(get_client(), job_id, check_output)


@mcp.tool()
def check_output(job_id: str = "", folder: str = "", prefix: str = "", ext: str = ".exr",
                 start: int = 0, end: int = 0, step: int = 1, padding: int = 4,
                 hash_duplicates: bool = True, expect_compression: str = "") -> dict:
    """Check rendered frames: missing (as ranges), truncated (<20% of median size),
    zero-byte, duplicates (same bytes, md5-proven), stray files (.part, conflicted
    copies) and EXR compression read from the header (sampled first/middle/last).

    Give job_id to use the job's own output pattern and range, or folder + prefix +
    ext + start/end/step/padding for any sequence (e.g. a delivery copy).
    expect_compression='piz' flags any sampled frame that differs. ok=true only
    when nothing is wrong. Never patch a bad frame with a copy: re-render it.
    """
    if job_id:
        return _outputs.check_job_output(get_client(), job_id, hash_duplicates,
                                         expect_compression)
    if not folder:
        return {"error": "Give job_id, or folder + prefix + start/end."}
    return _outputs.check_frames(folder, prefix, ext, start, end, step, padding,
                                 hash_duplicates, expect_compression)


# ------------------------------------------------------------------------ job control
@mcp.tool()
def job_command(job_ids: list[str], action: str, confirm: bool = False) -> dict:
    """Send a command to one or more jobs.

    action: enable | disable | restart | clear_errors | clear_errors_enable |
    approve | disapprove | ignore_wait_for | reassign_deassigned (puts back ALL
    nodes removed from the job, incl. ones removed by hand in rrControl).
    Destructive (require confirm=true): delete | abort | reset_delete_frames |
    disable_abort. 'abort' alone leaves the job ENABLED and the server
    re-dispatches it at once; to take a job out, use disable_abort.
    Without confirm, destructive actions return a preview of what would be affected.

    Commands are applied server-side with a propagation delay (measured ~5-10s):
    a read issued immediately after can still show the old state, so re-read
    before concluding a command did not take. 'restart' resets the job into
    'First Check' and leaves it DISABLED (verified live); follow with 'enable'
    to run it again.

    DELETING A JOB THAT IS RENDERING is not immediate: the call returns ok, the
    job moves to a disabled-but-present state, and it only leaves the queue once
    the node releases it (measured ~35s over several polls). Confirm a delete by
    re-querying until the job is gone rather than trusting the ok.
    """
    return _jobs.job_command(get_client(), job_ids, action, confirm)


@mcp.tool()
def rerun_scripts(job_ids: list[str], kind: str = "post") -> dict:
    """Re-run a finished job's post-render (kind='post') or finished (kind='finished')
    scripts - e.g. to regenerate previews or A/B a post-script change. Re-runs ALL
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
    required_gpu_memory_gb: Optional[int] = None,
    required_memory_gb: Optional[int] = None,
    max_frame_time: Optional[int] = None,
    no_freeze_detection: Optional[bool] = None,
) -> dict:
    """Modify settings for one or more jobs: priority, frame range, division,
    required_gpu_memory_gb / required_memory_gb (minimum card VRAM / RAM a client
    needs - the way to keep small GPUs off a heavy job; 0 clears),
    max_clients (the 'maximum clients at a time' cap - set 1 to keep a job on a
    single node), and abort_lower_priority ('abort jobs with lower priority'  - 
    with a high priority this PREEMPTS running lower-priority jobs on the
    clients this job can use; their in-flight frames re-render later).
    max_frame_time sets RR's per-job max frame time parameter (raw RR value, 30
    by default here) and no_freeze_detection its freeze check - the levers when
    heavy frames keep getting killed on a live job."""
    return _jobs.set_job_settings(
        get_client(), job_ids, priority, seq_start, seq_end, seq_step, division,
        max_clients, abort_lower_priority, required_gpu_memory_gb, required_memory_gb,
        max_frame_time, no_freeze_detection,
    )


@mcp.tool()
def job_scripts(job_id: str) -> dict:
    """List a submitted job's pre/post/preview/finished scripts and which are ON.

    A job's flags do NOT follow the farm-wide cfg defaults (e.g. a job can run
    the v2 previews with Sequence Check off). Read this instead of inferring.
    """
    return _scripts.job_scripts(get_client(), job_id)


@mcp.tool()
def set_job_scripts(job_ids: list[str], enable: Optional[list[str]] = None,
                    disable: Optional[list[str]] = None) -> dict:
    """Switch scripts on/off on already-submitted jobs, by name as job_scripts
    lists them ('PP' prefix, spaces and case ignored), e.g.
    disable=['Shotgun-PublishMovie','Shotgun-PublishSeque','CreatePreviews(v2)']
    on a test job, or enable=['CreatePreviews(v2)'], disable=['CreateCustomVideo',
    'MP4QuickTimeBRIO'] to switch a job to the v2 previews. Only the named
    entries change. Applies to future script runs; a script already running is
    not stopped.
    """
    return _scripts.set_job_scripts(get_client(), job_ids, enable, disable)


# --------------------------------------------------------------------- client control
@mcp.tool()
def client_command(client_names: list[str], action: str, confirm: bool = False,
                   verify_s: int = 90) -> dict:
    """Send a command to one or more render nodes.

    action: enable | disable | reload_config | wake
    abort (abort this node's current render only; chunk re-queues, job untouched)
    abort_disable (abort + disable the node) | abort_after_frame
    abort_deassign (abort + remove this node from the job it is on; node stays on other jobs)
    Disruptive (require confirm=true): restart_client | reboot | shutdown.

    enable/disable take effect when the node next checks in (measured 10-45 s),
    so the call polls until the node shows the new state (verify_s, default 90;
    0 = return at once) and reports confirmed / not_confirmed per node.
    """
    return _clients.client_command(get_client(), client_names, action, confirm, verify_s)


@mcp.tool()
def job_assignment(job_id: str) -> dict:
    """Read which render nodes a job is actually allowed to run on.

    Setting an arbitrary node list is not possible through the API (checked
    2026-12-06: no assignment field in job settings; the XML exporter drops it;
    lDeassignClients only acts on nodes rendering the job). What does work:
    client_command(node, 'abort_deassign') pulls one node off the job it is
    rendering, job_command(job, 'reassign_deassigned') puts removed nodes back,
    and set_job_settings(required_gpu_memory_gb=N) keeps small cards off.
    Anything else: rrControl.
    """
    return _clients.job_assignment(get_client(), job_id)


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
    required_licenses: str = "",
    pre_id: Optional[int] = None,
    wait_for_pre_ids: Optional[list[int]] = None,
    submitter_params: Optional[dict] = None,
) -> dict:
    """Submit a new render job to the farm.

    app is the RR render-app name ("Maya", "Houdini", "Nuke", "Blender", or
    "Execute" for a command line). Set dry_run=true to export the job as XML
    without submitting (useful for testing).

    Submission goes through rrSubmitterconsole so the farm's on-submission
    plugins run. On farms where those hooks register jobs with production
    tracking, `project` (and usually `custom_seq`/`custom_shot`) must name
    entities that tracking system knows, or the submission is rejected - the
    hook's rejection text comes back in `output`. Note the hooks' side effects
    are real: a successful submit may create tracking entities.
    """
    return _submit.submit_job(
        get_client(), scene_file, app, app_version, renderer, layer, image_output,
        seq_start, seq_end, seq_step, priority, division, user_name,
        project, custom_seq, custom_shot, custom_version,
        extra_vars, dry_run, required_licenses, pre_id, wait_for_pre_ids,
        submitter_params,
    )


@mcp.tool()
def submit_jobs(jobs: list[dict], dry_run: bool = False) -> dict:
    """Submit SEVERAL jobs as one submission, so they can depend on each other.

    Each entry in `jobs` takes the same fields as submit_job. Express a
    dependency with `pre_id` on the job being waited for and `wait_for_pre_ids`
    on the job that waits, which is how a dependent pass (comp after render) is
    built. Those ids are scoped to a single submission, so dependent jobs MUST
    go in together rather than as separate calls.

    Rejection is all-or-nothing, so a refused submission never leaves half a
    chain on the queue. Same tracking-hook caveats as submit_job.
    """
    return _submit.submit_jobs(get_client(), jobs, dry_run)


@mcp.tool()
def submit_xml(xml_path: str) -> dict:
    """Submit an existing RR job XML through rrSubmitterconsole.

    The reliable route for real jobs: a copy of the last good XML of the same kind
    (or one written by a DCC's own RR submitter) with only the needed fields
    changed. Runs the farm's on-submission hooks; returns job_ids as
    [{numeric_id, id}] parsed from the console's 'Job IDs send' line. Track jobs
    by numeric_id: short ids collide when sent in the same second.
    """
    return _submit.submit_xml(get_client(), xml_path)


@mcp.tool()
def fusion_comp_savers(comp_path: str) -> dict:
    """List a Fusion comp's Savers (also inside groups/macros) without opening Fusion.

    Returns each Saver's path (``Group.Saver`` when nested), whether it is
    passed through, and its output filename, plus the comp's Fusion version and
    render range. Reads the saved file: save the comp first.
    """
    from .fusion import cache as _fc
    try:
        return _fc.inspect_comp(comp_path)
    except _fc.CacheError as e:
        return {"error": str(e)}


@mcp.tool()
def submit_fusion_cache(comp_path: str, target: str, start: Optional[int] = None,
                        end: Optional[int] = None, step: int = 1, project: str = "",
                        user: str = "", seq: Optional[str] = None,
                        shot: Optional[str] = None, version: Optional[str] = None,
                        priority: Optional[int] = None, post_scripts: bool = False,
                        keep_scripts: Optional[list[str]] = None,
                        overwrite: bool = False, dry_run: bool = False) -> dict:
    """Render ONE node of a SAVED Fusion comp on the farm (a farm file cache).

    `target` is a Saver name, or a group/macro whose Savers all render
    (``Group.Saver`` addresses a nested one). A snapshot comp is written next to
    the comp (``_farm_<comp>__<target>_<stamp>.comp``) in which only the target
    renders; the open comp is never touched, so work continues while RR renders.

    Range defaults to the comp's render range; seq/shot are parsed from the comp
    path (RR_SHOT_PATTERN), version from the Saver's ``v###``. Post-render
    scripts (previews, tracker uploads) are OFF unless post_scripts=true or named
    in keep_scripts. Refuses to render over existing frames of the range unless
    overwrite=true: a cache version is written once, a change gets a new version.
    The tracker hook rejects comps outside its project storage. dry_run returns
    the plan and XML without writing or sending anything.
    """
    from .fusion import cache as _fc
    try:
        return _fc.submit_fusion_cache(
            get_client(), comp_path, target, dry_run=dry_run, start=start, end=end,
            step=step, project=project, user=user, seq=seq, shot=shot,
            version=version, priority=priority, post_scripts=post_scripts,
            keep_scripts=tuple(keep_scripts or ()), overwrite=overwrite)
    except _fc.CacheError as e:
        return {"status": "error", "error": str(e)}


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
