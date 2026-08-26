"""New-job submission.

Two-stage by design: build the job with libpyRR and export it as XML, then hand
the XML to ``rrSubmitterconsole`` for the actual submission.

Why not ``Submitter.submitJobs()``: on the installs this was tested against it
returns ``False`` with an empty ``errorString()``, and - more importantly - it
bypasses the studio's submitter plugins. Farms commonly hook on-submission
scripts into rrSubmitter (``plugins/submitter_onsubmission``) that register the
job with production tracking and REJECT jobs without valid project metadata;
``rrSubmitterconsole`` runs those hooks and prints their real error messages,
which is exactly what a caller needs when a submission is refused.
"""

import ntpath
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime

from .rrmods import rr_modules, rr_submit_module

_SCRIPT_VERSION = "rrMCP 0.1.0"

_CONSOLE_TIMEOUT_S = 300


def _console_path():
    rr_root = os.environ.get("RR_ROOT") or ""
    sub = {"win32": "win64", "darwin": "osx64"}.get(sys.platform, "lx64")
    exe = "rrSubmitterconsole.exe" if sys.platform == "win32" else "rrSubmitterconsole"
    return os.path.join(rr_root, "bin", sub, exe)


def _build_job(rrJob, spec):
    """Construct one _JobSubmitter from a plain-dict job spec.

    Shared by single and multi-job submission so a field can never be supported
    by one path and silently missing from the other.
    """
    g = spec.get
    render_app = rrJob._RenderAppBasic()
    render_app.clear()
    render_app.name = g("app") or ""
    if g("app_version"):
        render_app.setVersionBoth(str(g("app_version")))
    render_app.rendererName = g("renderer") or ""

    # Backslash paths do not survive the XML round-trip: the exporter writes a
    # UNC prefix's two backslashes as one, and the console then reports
    # "Scene File does not exist! \server\share\..." (observed live). Forward
    # slashes mean the same thing to Windows and RR and cannot be eaten.
    scene = str(g("scene_file") or "").replace("\\", "/")
    job = rrJob._JobSubmitter()
    job.sceneName = scene
    job.sceneDatabaseDir = scene
    try:
        job.rrSubmitterPluginVersion = _SCRIPT_VERSION
    except AttributeError:
        pass  # read-only in some libpyRR builds; cosmetic either way
    job.renderApp = render_app
    if g("layer"):
        job.layer = g("layer")
    if g("image_output"):
        job.imageFileName = str(g("image_output")).replace("\\", "/")
    # `or 1` here would silently turn a genuine seq_start=0 into 1: 0 is
    # falsy, so "0 or 1" evaluates to 1. Frame/wedge ranges that legitimately
    # start at 0 are common (a 0-based wedge index, an Execute job counting
    # from 0), so default only on a true None.
    seq_start = g("seq_start")
    seq_end = g("seq_end")
    seq_step = g("seq_step")
    job.seqStart = int(seq_start) if seq_start is not None else 1
    job.seqEnd = int(seq_end) if seq_end is not None else 1
    job.seqStep = int(seq_step) if seq_step is not None else 1
    if g("priority") is not None:
        job.priority = int(g("priority"))
    if g("division"):
        job.division = g("division")
    if g("user_name"):
        job.userName = str(g("user_name"))
    if g("project"):
        job.companyProjectName = g("project")
    if g("custom_seq"):
        job.customSeqName = str(g("custom_seq"))
    if g("custom_shot"):
        job.customShotName = str(g("custom_shot"))
    if g("custom_version"):
        job.customVersionName = str(g("custom_version"))
    if g("required_licenses"):
        job.requiredLicenses = str(g("required_licenses"))

    # Chaining. pre_id labels this job so a later one can wait on it; the wait
    # is expressed in the WAITING job, which may wait on several ids.
    if g("pre_id") is not None:
        job.preID = int(g("pre_id"))
    waits = g("wait_for_pre_ids") or []
    if isinstance(waits, int):
        waits = [waits]
    for i, w in enumerate(waits):
        job.waitForPreID_set(i, int(w))

    # The submitter-parameter string is how the farm's own submitter options are
    # driven: sequence division, post-script toggles, notification flags. Values
    # use RR's "name=value~flag" form; passed through verbatim so a studio can
    # set anything its submitter understands without this server knowing about it.
    params = g("submitter_params")
    if params:
        if isinstance(params, dict):
            params = " ".join("%s=%s" % (k, v) for k, v in params.items())
        job.customDataSet_Str("rrSubmitterParameter", " " + str(params).strip())

    for key, value in (g("extra_vars") or {}).items():
        job.customDataSet_Str(str(key), str(value))
    return job


# CLIENT ASSIGNMENT CANNOT BE SET THROUGH THIS SUBMISSION PATH. Measured, not
# assumed, on libpyRR 9.1.13:
#
#   * the submitter job object accepts clientAssigned_Set and reads the value
#     back correctly in memory, so the call LOOKS like it worked;
#   * the XML exporter serializes no client-assignment element at all, with or
#     without settings, so nothing reaches the file;
#   * a job submitted that way arrives on the queue unrestricted (verified by
#     reading its stored assignment back: all nodes allowed);
#   * the submitter-parameter channel exposes no assignment option either.
#
# So the only place it could work is the direct submit API, which is itself
# non-functional here (see the module docstring). A parameter that silently does
# nothing is worse than an absent one: it would read as a working safety control
# while the job ran anywhere. Assignment is therefore READ-ONLY in this server
# (see clients.job_assignment) until a route is found that actually lands.


def submit_job(
    client,
    scene_file,
    app,
    app_version="",
    renderer="",
    layer="",
    image_output="",
    seq_start=1,
    seq_end=1,
    seq_step=1,
    priority=None,
    division="",
    user_name="",
    project="",
    custom_seq="",
    custom_shot="",
    custom_version="",
    extra_vars=None,
    dry_run=False,
    required_licenses="",
    pre_id=None,
    wait_for_pre_ids=None,
    submitter_params=None,
):
    """Submit a render job to Royal Render.

    :param app: RR render-app name, e.g. "Houdini", "Maya", "Nuke", "Blender",
        or "Execute" for a command-line job.
    :param user_name: RR user to submit as. Tracking hooks typically require
        this to be a user their database knows (often the account email), not
        the bare OS login the submitter defaults to.
    :param project: production project name. On farms whose submitter hooks
        register jobs with production tracking this must be a project that
        tracking system knows, or the submission is rejected (the rejection
        text is returned).
    :param custom_seq / custom_shot / custom_version: sequence / shot / version
        identifiers for the same tracking hooks.
    :param required_licenses: license tokens the job needs, in RR's ";Name" form.
    :param pre_id: label this job so a later job can wait on it (see
        wait_for_pre_ids). Only meaningful within one submission.
    :param wait_for_pre_ids: pre_id(s) this job must wait for before it starts,
        which is how a dependent pass (e.g. comp after render) is expressed.
    :param submitter_params: farm submitter options as a dict or raw string,
        passed through verbatim (sequence division, post-script toggles, ...).
    :param dry_run: if True, export the job to an XML file and return its path
        instead of submitting (safe for testing).
    """
    spec = {
        "scene_file": scene_file, "app": app, "app_version": app_version,
        "renderer": renderer, "layer": layer, "image_output": image_output,
        "seq_start": seq_start, "seq_end": seq_end, "seq_step": seq_step,
        "priority": priority, "division": division, "user_name": user_name,
        "project": project, "custom_seq": custom_seq, "custom_shot": custom_shot,
        "custom_version": custom_version, "extra_vars": extra_vars,
        "required_licenses": required_licenses, "pre_id": pre_id,
        "wait_for_pre_ids": wait_for_pre_ids, "submitter_params": submitter_params,
    }

    def fn(tcp):
        rrLib, rrJob = rr_modules()
        # The XML export functions only exist once the submit module has loaded.
        rr_submit_module()

        job = _build_job(rrJob, spec)

        now = datetime.now()
        tag = "dryrun" if dry_run else "submit"
        xml_path = os.path.join(
            tempfile.gettempdir(),
            "rrMCP_%s_%s.xml" % (tag, now.strftime("%m%d%H%M%S")),
        )
        rrJob.exportJobAsXml_MultiStart()
        rrJob.exportJobAsXml_MultiAdd(job, False)
        if not rrJob.exportJobAsXml_MultiEnd(xml_path, False, False):
            raise RuntimeError("Unable to export job as XML: " + xml_path)

        if dry_run:
            return {"status": "dry_run", "xml": xml_path}

        exe = _console_path()
        if not os.path.isfile(exe):
            raise RuntimeError(
                "rrSubmitterconsole not found at %s (is RR_ROOT set and the "
                "install complete?)" % exe
            )
        proc = subprocess.run(
            [exe, xml_path],
            capture_output=True,
            text=True,
            timeout=_CONSOLE_TIMEOUT_S,
        )
        out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        sent = proc.returncode == 0 and "No jobs send" not in out
        if not sent:
            # The interesting line is usually the submitter-plugin rejection near
            # the top (e.g. an unknown project); return a bounded tail of output.
            result = {
                "status": "rejected",
                "exit_code": proc.returncode,
                "output": out[-2000:],
                "xml": xml_path,
            }
            if "Scene File does not exist" in out:
                # The XML round-trip can collapse a UNC prefix on paths that
                # appear in the farm's OS path-conversion config (observed:
                # //host/share/... exported as /host/share/...). A mapped-drive
                # path for the same location survives and is converted for the
                # nodes by RR's own path map.
                result["hint"] = (
                    "If the reported path is missing its leading UNC separator, "
                    "resubmit using the mapped-drive form of the same path (e.g. "
                    "X:/share/...) and let RR's path conversion handle the rest."
                )
            return result
        # The console's output format for sent ids is not stable enough to scrape
        # (verified: a successful send yielded no parseable id). Look the job up
        # on the queue instead: filter by the scene's basename and keep jobs
        # submitted in the last few minutes. Deterministic, and it doubles as
        # confirmation that the job actually reached the server.
        ids = _find_recent_ids(
            tcp, rrJob, str(spec.get("scene_file") or "").replace("\\", "/"))
        return {
            "status": "ok",
            "job_ids": ids,
            "note": ("submitted; job id(s) resolved from the queue"
                     if ids else
                     "submitted (console exit 0), but no matching job found on "
                     "the queue yet - query list_jobs for the scene name"),
            "output_tail": out[-400:],
        }

    return client.call(fn)


def _find_recent_ids(tcp, rrJob, scene, window_s=300, settle_tries=3):
    """Ids of queue jobs matching ``scene``'s basename, submitted recently."""
    from .jobs import _set_filter  # local import to avoid a module cycle

    base = ntpath.basename(scene.replace("/", "\\"))
    for attempt in range(settle_tries):
        _set_filter(tcp, contains=base)
        if tcp.jobList_GetInfo():
            jobs = tcp.jobs
            found = []
            now = time.time()
            for i in range(jobs.getMaxJobsFiltered()):
                mi = jobs.getJobMinInfo_filterQueue(i)
                info = jobs.getJobInfo(mi.ID)
                sub_dt = getattr(info, "dateSubmitted", None) if info else None
                try:
                    age = now - sub_dt.timestamp() if sub_dt else None
                except Exception:
                    age = None
                # No parseable date still counts: the scene filter already
                # narrowed to this submission's basename.
                if age is None or age <= window_s:
                    found.append(mi.IDstr())
            if found:
                return found
        time.sleep(2 * (attempt + 1))  # server registers the job asynchronously
    return []


def submit_jobs(client, jobs, dry_run=False):
    """Submit several jobs as ONE submission, so they can depend on each other.

    ``jobs`` is a list of specs using the same keys as :func:`submit_job`.
    Dependencies are expressed with ``pre_id`` on the job being waited FOR and
    ``wait_for_pre_ids`` on the job that waits: those ids are scoped to this one
    submission, which is exactly why dependent passes have to go in together
    rather than as separate calls.

    Returns the same shape as submit_job, with ``job_ids`` covering every job
    the farm accepted.
    """
    specs = list(jobs or [])
    if not specs:
        return {"error": "No jobs given."}

    def fn(tcp):
        rrLib, rrJob = rr_modules()
        rr_submit_module()

        built = [_build_job(rrJob, sp) for sp in specs]
        now = datetime.now()
        tag = "dryrun" if dry_run else "submit"
        xml_path = os.path.join(
            tempfile.gettempdir(),
            "rrMCP_multi_%s_%s.xml" % (tag, now.strftime("%m%d%H%M%S")),
        )
        rrJob.exportJobAsXml_MultiStart()
        for job in built:
            rrJob.exportJobAsXml_MultiAdd(job, False)
        if not rrJob.exportJobAsXml_MultiEnd(xml_path, False, False):
            raise RuntimeError("Unable to export jobs as XML: " + xml_path)

        if dry_run:
            return {"status": "dry_run", "jobs": len(built), "xml": xml_path}

        exe = _console_path()
        if not os.path.isfile(exe):
            raise RuntimeError(
                "rrSubmitterconsole not found at %s (is RR_ROOT set and the "
                "install complete?)" % exe)
        proc = subprocess.run([exe, xml_path], capture_output=True, text=True,
                              timeout=_CONSOLE_TIMEOUT_S)
        out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        if proc.returncode != 0 or "No jobs send" in out:
            # The whole submission is rejected as a unit, so no partial chain is
            # left half-created on the queue.
            return {"status": "rejected", "exit_code": proc.returncode,
                    "output": out[-2000:], "xml": xml_path}

        ids = []
        for s in specs:
            scene = str(s.get("scene_file") or "").replace("\\", "/")
            for jid in _find_recent_ids(tcp, rrJob, scene):
                if jid not in ids:
                    ids.append(jid)
        return {"status": "ok", "jobs": len(built), "job_ids": ids,
                "output_tail": out[-400:]}

    return client.call(fn)
