"""New-job submission.

Two-stage by design: build the job with libpyRR and export it as XML, then hand
the XML to ``rrSubmitterconsole`` for the actual submission.

Why not ``Submitter.submitJobs()``: on the installs this was tested against it
returns ``False`` with an empty ``errorString()``, and — more importantly — it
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
    :param dry_run: if True, export the job to an XML file and return its path
        instead of submitting (safe for testing).
    """

    def fn(tcp):
        rrLib, rrJob = rr_modules()
        rr_submit_module()  # ensures the submit module is loadable early

        render_app = rrJob._RenderAppBasic()
        render_app.clear()
        render_app.name = app
        if app_version:
            render_app.setVersionBoth(str(app_version))
        render_app.rendererName = renderer or ""

        # Build the job as a _JobSubmitter, not via createEmptyJob2 (which returns
        # a _JobBasics): exportJobAsXml_MultiAdd requires a _JobSubmitter, and the
        # Submitter's getJob() downcasts whatever it stored back to _JobBasics, so
        # the job must be exported from the object we constructed. Mirrors
        # createEmptyJob2's observable init: sceneName and sceneDatabaseDir both
        # carry the scene path, plus the submitter plugin version string.
        # Backslash paths do not survive the XML round-trip: the exporter writes
        # a UNC prefix's two backslashes as one, and the console then reports
        # "Scene File does not exist! \server\share\..." (observed live). Forward
        # slashes mean the same thing to Windows and RR and cannot be eaten.
        scene = str(scene_file).replace("\\", "/")
        job = rrJob._JobSubmitter()
        job.sceneName = scene
        job.sceneDatabaseDir = scene
        try:
            job.rrSubmitterPluginVersion = _SCRIPT_VERSION
        except AttributeError:
            pass  # read-only in some libpyRR builds; cosmetic either way
        job.renderApp = render_app
        if layer:
            job.layer = layer
        if image_output:
            job.imageFileName = str(image_output).replace("\\", "/")
        job.seqStart = int(seq_start)
        job.seqEnd = int(seq_end)
        job.seqStep = int(seq_step)
        if priority is not None:
            job.priority = int(priority)
        if division:
            job.division = division
        if user_name:
            job.userName = str(user_name)
        if project:
            job.companyProjectName = project
        if custom_seq:
            job.customSeqName = str(custom_seq)
        if custom_shot:
            job.customShotName = str(custom_shot)
        if custom_version:
            job.customVersionName = str(custom_version)

        for key, value in (extra_vars or {}).items():
            job.customDataSet_Str(str(key), str(value))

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
        ids = _find_recent_ids(tcp, rrJob, scene)
        return {
            "status": "ok",
            "job_ids": ids,
            "note": ("submitted; job id(s) resolved from the queue"
                     if ids else
                     "submitted (console exit 0), but no matching job found on "
                     "the queue yet — query list_jobs for the scene name"),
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
