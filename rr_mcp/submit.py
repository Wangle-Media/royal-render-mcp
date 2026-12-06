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

import json
import ntpath
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime

from .rrmods import rr_modules

_SCRIPT_VERSION = "rrMCP 0.1.0"

# The console runs the farm's on-submission hooks (e.g. a ShotGrid registration)
# before it sends anything; over a VPN that alone has taken minutes. 300 s cut
# real submissions off mid-hook. Override with RR_SUBMIT_TIMEOUT (seconds).
_CONSOLE_TIMEOUT_S = int(os.environ.get("RR_SUBMIT_TIMEOUT") or 900)
_EXPORT_TIMEOUT_S = 300


def _console_path():
    """rrSubmitterconsole to run.

    ``RR_SUBMITTER_CONSOLE`` wins: point it at a LOCAL copy of the RR install
    (e.g. a synced Dropbox folder). Run from a UNC share over a VPN the console
    took ~4 min per submit against seconds locally.
    """
    override = os.environ.get("RR_SUBMITTER_CONSOLE")
    if override:
        return override
    rr_root = os.environ.get("RR_ROOT") or ""
    sub = {"win32": "win64", "darwin": "osx64"}.get(sys.platform, "lx64")
    exe = "rrSubmitterconsole.exe" if sys.platform == "win32" else "rrSubmitterconsole"
    return os.path.join(rr_root, "bin", sub, exe)


def parse_console_ids(out):
    """Job ids from the console's ``Job IDs send:`` line(s).

    ``'Job IDs send: 1877224625228559616 T54- _ch+5SC | 1877... 7CC3a_CCTuPC |'``
    -> ``[{'numeric_id': '1877224625228559616', 'id': 'T54-'}, ...]``

    The numeric id is the unique one; the short id comes from the submit time, so
    two jobs sent in the same second share it.
    """
    ids = []
    for m in re.finditer(r"Job IDs send:(.*)", out or ""):
        for entry in m.group(1).split("|"):
            parts = entry.strip().split(None, 1)
            if len(parts) == 2 and parts[0].isdigit():
                short = parts[1].split("_", 1)[0].strip()
                if short:
                    ids.append({"numeric_id": parts[0], "id": short})
    return ids


def _export_xml(specs, tag):
    """Build + export ``specs`` to an XML in a child process (see xml_export)."""
    stamp = datetime.now().strftime("%m%d%H%M%S%f")[:-3]
    tmp = tempfile.gettempdir()
    spec_path = os.path.join(tmp, "rrMCP_%s_%s.json" % (tag, stamp))
    xml_path = os.path.join(tmp, "rrMCP_%s_%s.xml" % (tag, stamp))
    with open(spec_path, "w", encoding="utf-8") as f:
        json.dump(specs, f)
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "rr_mcp.xml_export", spec_path, xml_path],
            capture_output=True, text=True, timeout=_EXPORT_TIMEOUT_S,
        )
    finally:
        try:
            os.remove(spec_path)
        except OSError:
            pass
    if proc.returncode != 0 or not os.path.isfile(xml_path):
        raise RuntimeError(
            "XML export failed (exit %s): %s" % (
                proc.returncode, ((proc.stdout or "") + (proc.stderr or ""))[-1500:]))
    return xml_path


def _run_console(xml_path):
    """Hand ``xml_path`` to rrSubmitterconsole. Returns (sent, output, exit_code)."""
    exe = _console_path()
    if not os.path.isfile(exe):
        raise RuntimeError(
            "rrSubmitterconsole not found at %s (set RR_SUBMITTER_CONSOLE or "
            "RR_ROOT to a local RR install)" % exe)
    try:
        proc = subprocess.run([exe, xml_path], capture_output=True, text=True,
                              timeout=_CONSOLE_TIMEOUT_S)
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or "") if isinstance(e.stdout, str) else ""
        return None, out + "\n[rrMCP] console still running after %d s; it was " \
            "killed. The job may still have been sent: check list_jobs before " \
            "resubmitting." % _CONSOLE_TIMEOUT_S, None
    out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    sent = proc.returncode == 0 and "No jobs send" not in out
    return sent, out, proc.returncode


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

    xml_path = _export_xml([spec], "dryrun" if dry_run else "submit")
    if dry_run:
        return {"status": "dry_run", "xml": xml_path}
    return _submit_and_resolve(client, xml_path, [spec.get("scene_file")])


def _submit_and_resolve(client, xml_path, scenes):
    """Run the console OUTSIDE the RR lock, then resolve the sent job ids.

    The console can take minutes (submit hooks); holding the RR lock meanwhile
    froze every other tool of this server.
    """
    sent, out, code = _run_console(xml_path)
    if not sent:
        # The interesting line is usually the submitter-plugin rejection near
        # the top (e.g. an unknown project); return a bounded tail of output.
        result = {
            "status": "rejected" if sent is False else "timeout",
            "exit_code": code,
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
    ids = parse_console_ids(out)
    note = "submitted; ids from the console's 'Job IDs send' line"
    if not ids:
        # Older consoles printed no id line: fall back to the queue, filtering by
        # the scene basename and keeping recent submissions.
        def fn(tcp):
            _rrLib, rrJob = rr_modules()
            found = []
            for scene in scenes:
                for jid in _find_recent_ids(tcp, rrJob, str(scene or "").replace("\\", "/")):
                    if jid not in found:
                        found.append(jid)
            return found
        ids = [{"id": s} for s in client.call(fn)]
        note = ("submitted; id(s) resolved from the queue" if ids else
                "submitted (console exit 0), but no id line and no matching job "
                "on the queue yet - query list_jobs for the scene name")
    return {"status": "ok", "job_ids": ids, "note": note,
            "output_tail": out[-400:], "xml": xml_path}


def submit_xml(client, xml_path):
    """Submit an existing RR job XML (hand-written or from a DCC submitter).

    The reliable route for real jobs: the XML carries exactly what the studio's
    submitters write (app version, GPU flags, SubmitterParameter post-script
    toggles, per-<Job> tracking fields), and nothing is rebuilt from a spec.
    """
    if not os.path.isfile(xml_path):
        return {"error": "XML not found: %s" % xml_path}
    scenes = re.findall(r"<SceneName>\s*(.*?)\s*</SceneName>",
                        open(xml_path, encoding="utf-8", errors="replace").read(),
                        flags=re.I)
    return _submit_and_resolve(client, xml_path, scenes)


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

    xml_path = _export_xml(specs, "multi_dryrun" if dry_run else "multi_submit")
    if dry_run:
        return {"status": "dry_run", "jobs": len(specs), "xml": xml_path}
    # The whole submission is rejected as a unit, so no partial chain is left
    # half-created on the queue.
    res = _submit_and_resolve(client, xml_path, [s.get("scene_file") for s in specs])
    res["jobs"] = len(specs)
    return res
