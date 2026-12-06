"""Job query, control, and modification logic."""

import glob
import os

from .enums import DESTRUCTIVE_JOB, filter_map, job_command_map
from .rrmods import rr_modules
from .serialize import job_detail, job_summary


def _set_filter(tcp, user="", project="", contains="", status="all", render_app=""):
    """Apply the server-side job filter.

    jobList_SetFilter4's real signature is
    ``(user, project, renderApp, rendertype, ageHours, contains, invert, filter)``
    - an earlier version of this function passed ``project`` into the renderApp
    slot, so project filtering silently matched nothing. ``user`` and ``project``
    are EXACT matches (RR-side); ``contains`` is substring word-match over the
    scene, with include/exclude words like ``'shot34 beauty -background'``.
    """
    rrLib, rrJob = rr_modules()
    fid = filter_map(rrLib).get(status, rrLib._filterIDs.isAll)
    tcp.jobList_SetFilter4(
        user or "", project or "", render_app or "", rrJob._renderType.stUnset, 0,
        contains or "", False, fid,
    )


def list_jobs(client, user="", project="", scene_contains="", status="all", limit=50):
    def fn(tcp):
        _set_filter(tcp, user, project, scene_contains, status)
        if not tcp.jobList_GetInfo():
            raise RuntimeError("jobList_GetInfo failed: " + tcp.errorMessage())
        jobs = tcp.jobs
        total = jobs.getMaxJobs()
        matched = jobs.getMaxJobsFiltered()
        out = []
        minimal = 0
        for i in range(min(matched, max(0, limit))):
            mi = jobs.getJobMinInfo_filterQueue(i)
            info = jobs.getJobInfo(mi.ID)
            if info is None:
                minimal += 1
            out.append(job_summary(info if info is not None else mi, mi))
        res = {
            "total_in_queue": total,
            "matched": matched,
            "returned": len(out),
            "minimal_detail": minimal,
            "jobs": out,
        }
        if minimal:
            res["warning"] = (
                f"{minimal} of {len(out)} returned jobs have no jobInfo from rrServer: "
                "their scene/status/output fields are absent, not empty. The same gap "
                "hides them from the server-side scene_contains filter, so a scene "
                "search under-reports silently -- treat filtered results as a lower "
                "bound. To enumerate exhaustively, list "
                "<RR_ROOT>/rrJobdata/<project>/<firstChar>/ instead."
            )
        return res

    return client.call(fn)


def get_job(client, job_id):
    def fn(tcp):
        _set_filter(tcp, contains=job_id)
        if not tcp.jobList_GetInfo():
            raise RuntimeError("jobList_GetInfo failed: " + tcp.errorMessage())
        jobs = tcp.jobs
        for i in range(jobs.getMaxJobsFiltered()):
            mi = jobs.getJobMinInfo_filterQueue(i)
            if _id_matches(mi.IDstr(), job_id):
                info = jobs.getJobInfo(mi.ID)
                d = job_detail(info if info is not None else mi, mi)
                if info is None:
                    d["warning"] = (
                        "rrServer returned no jobInfo for this job: every field beyond "
                        "id/user/app/project is absent, not null. Read the job's record "
                        "under <RR_ROOT>/rrJobdata/<project>/<firstChar>/ for its scene "
                        "path and logs."
                    )
                return d
        return {"error": f"No job found with id {job_id!r}"}

    return client.call(fn)


def _id_matches(idstr, wanted):
    # Both sides are caller/network input; a None must read as "no match",
    # not crash the query that was trying to report a job as missing.
    if not idstr or not wanted:
        return False
    idstr, wanted = str(idstr), str(wanted)
    return idstr == wanted or idstr.strip("{} ") == wanted.strip("{} ")


def _resolve_ids(tcp, id_strs):
    """Map RR short-id strings (e.g. '{85Ob}') to numeric IDs.

    Returns ``(numeric, resolved, unresolved)``. Callers must surface
    ``unresolved`` - acting on the subset that resolved while staying silent
    about the rest turns a typo into a command quietly applied to fewer jobs
    than the caller asked for.
    """
    numeric, resolved, unresolved = [], [], []
    for s in id_strs:
        found = False
        _set_filter(tcp, contains=s)
        if tcp.jobList_GetBasic():
            jobs = tcp.jobs
            for i in range(jobs.getMaxJobsFiltered()):
                mi = jobs.getJobMinInfo_filterQueue(i)
                if _id_matches(mi.IDstr(), s) and mi.ID not in numeric:
                    numeric.append(mi.ID)
                    resolved.append(mi.IDstr())
                    found = True
        if not found:
            unresolved.append(s)
    return numeric, resolved, unresolved


def job_command(client, job_ids, action, confirm=False):
    action = action.lower()

    def fn(tcp):
        rrLib, rrJob = rr_modules()
        cmds = job_command_map(rrJob)
        if action not in cmds:
            return {"error": f"Unknown action {action!r}. Valid: {sorted(cmds)}"}

        numeric, resolved, unresolved = _resolve_ids(tcp, job_ids)
        if not numeric:
            return {"error": f"None of the given job ids resolved: {job_ids}"}

        if action in DESTRUCTIVE_JOB and not confirm:
            out = {
                "status": "preview_only",
                "action": action,
                "would_affect": resolved,
                "note": "Destructive action. Re-call with confirm=true to execute.",
            }
            if unresolved:
                out["unresolved"] = unresolved
            return out

        if not tcp.jobSendCommand(numeric, cmds[action], 0):
            raise RuntimeError("jobSendCommand failed: " + tcp.errorMessage())
        out = {"status": "ok", "action": action, "affected": resolved}
        if unresolved:
            out["status"] = "partial"
            out["unresolved"] = unresolved
            out["note"] = "Some job ids did not resolve; the action was NOT applied to those."
        return out

    return client.call(fn)


def set_job_settings(client, job_ids, priority=None, seq_start=None, seq_end=None,
                     seq_step=None, division=None, max_clients=None,
                     abort_lower_priority=None, required_gpu_memory_gb=None,
                     required_memory_gb=None):
    def fn(tcp):
        rrLib, rrJob = rr_modules()
        numeric, resolved, unresolved = _resolve_ids(tcp, job_ids)
        if not numeric:
            return {"error": f"None of the given job ids resolved: {job_ids}"}

        values = rrJob.getClass_SettingsOnly()
        flags = rrJob.getClass_SettingsOnly()
        changed = {}

        # Any non-zero / non-empty flag field tells RR to apply that value.
        if priority is not None:
            values.priority = int(priority); flags.priority = 1; changed["priority"] = priority
        if seq_start is not None:
            values.seqStart = int(seq_start); flags.seqStart = 1; changed["seq_start"] = seq_start
        if seq_end is not None:
            values.seqEnd = int(seq_end); flags.seqEnd = 1; changed["seq_end"] = seq_end
        if seq_step is not None:
            values.seqStep = int(seq_step); flags.seqStep = 1; changed["seq_step"] = seq_step
        if division is not None:
            values.division = str(division); flags.division = "x"; changed["division"] = division
        if max_clients is not None:
            # "Maximum clients at a time" lives in the rrParam block, addressed by
            # enum id, not as a plain field. The flags struct marks it changed the
            # same way (non-zero at the same id).
            pid = rrJob._RRParams.rrpMaxClientsAtATime
            values.rrParam_Set(pid, int(max_clients))
            flags.rrParam_Set(pid, 1)
            changed["max_clients"] = max_clients
        if required_gpu_memory_gb is not None:
            # Minimum GPU memory a client must have to take this job. RR then
            # excludes smaller cards by itself, which is the supported way to keep
            # an 8 GB card off a job that needs more (client assignment itself is
            # submit-time only). 0 clears the requirement.
            pid = rrJob._RRParams.rrpRequiredGPUMemoryGB
            values.rrParam_Set(pid, int(required_gpu_memory_gb)); flags.rrParam_Set(pid, 1)
            changed["required_gpu_memory_gb"] = required_gpu_memory_gb
        if required_memory_gb is not None:
            pid = rrJob._RRParams.rrpRequiredMemoryGB
            values.rrParam_Set(pid, int(required_memory_gb)); flags.rrParam_Set(pid, 1)
            changed["required_memory_gb"] = required_memory_gb
        if abort_lower_priority is not None:
            # "Abort jobs with lower priority": boolean rrOption. Combined with a
            # high priority this PREEMPTS running lower-priority jobs on the
            # clients this job can use - their in-flight frames are aborted and
            # re-rendered later.
            oid = rrJob._RROptions.rroAbortLowJobs
            values.rrOption_Set(oid, bool(abort_lower_priority))
            flags.rrOption_Set(oid, True)
            changed["abort_lower_priority"] = bool(abort_lower_priority)

        if not changed:
            return {"error": "No settings provided to change."}
        if not tcp.jobModify(numeric, values, flags):
            raise RuntimeError("jobModify failed: " + tcp.errorMessage())
        out = {"status": "ok", "affected": resolved, "changed": changed}
        if unresolved:
            out["status"] = "partial"
            out["unresolved"] = unresolved
            out["note"] = "Some job ids did not resolve; settings were NOT applied to those."
        return out

    return client.call(fn)


def _resolve_job_folder(tcp, job_id):
    """Return (numeric_id, jobFilesFolderName_Resolved) for a job id string."""
    _set_filter(tcp, contains=job_id)
    if not tcp.jobList_GetInfo():
        return None, None
    jobs = tcp.jobs
    for i in range(jobs.getMaxJobsFiltered()):
        mi = jobs.getJobMinInfo_filterQueue(i)
        if _id_matches(mi.IDstr(), job_id):
            info = jobs.getJobInfo(mi.ID)
            folder = None
            if info is not None:
                try:
                    v = info.jobFilesFolderName_Resolved
                    folder = v() if callable(v) else v
                except Exception:
                    folder = None
            return mi.ID, folder
    return None, None


_LOG_PATTERNS = {
    "post": "*_P_*.txt",
    "finished": "*_F_*.txt",
    "render": "*_R_*.txt",
    "all": "*.txt",
}

# A render log can grow without bound; cap what one call will pull off the share.
_LOG_MAX_BYTES = 2 * 1024 * 1024


def get_job_log(client, job_id, kind="post", tail=200, contains=""):
    r"""Read a job's RR render/script log from `%RR_ROOT%\rrJobdata\<folder>\log\`.

    kind: post (post-render/finished scripts - holds the previews stdout) |
    render (the per-frame render log) | finished | all.
    Returns the tail of the newest matching log, optionally filtered by `contains`
    (e.g. "OIIO" to see just the previews colour/timing lines).
    """
    def fn(tcp):
        _, folder = _resolve_job_folder(tcp, job_id)
        if not folder:
            return {"error": f"No job / job folder for {job_id!r}"}
        rr_root = os.environ.get("RR_ROOT")
        logdir = os.path.join(rr_root, "rrJobdata", folder.strip("\\/"), "log")
        if not os.path.isdir(logdir):
            return {"error": f"No log dir: {logdir}"}
        pat = _LOG_PATTERNS.get(kind, "*.txt")
        files = sorted(glob.glob(os.path.join(logdir, pat)), key=os.path.getmtime)
        if not files:
            avail = [os.path.basename(f) for f in glob.glob(os.path.join(logdir, "*.txt"))]
            return {"error": f"No logs matching {pat}", "logdir": logdir, "available": avail}
        newest = files[-1]
        # Tail the file by bytes before splitting lines: render logs live on the
        # share and can be arbitrarily large, and this is a farm query tool, not
        # a log archiver.
        with open(newest, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - _LOG_MAX_BYTES))
            data = fh.read()
        text = data.decode("utf-8", errors="replace")
        if size > _LOG_MAX_BYTES and "\n" in text:
            text = text.split("\n", 1)[1]  # drop the partial first line
        lines = text.splitlines(keepends=True)
        if contains:
            c = contains.lower()
            lines = [ln for ln in lines if c in ln.lower()]
        return {
            "log_file": os.path.basename(newest),
            "logdir": logdir,
            "matched_lines": len(lines),
            "text": "".join(lines[-max(1, tail):]),
        }

    return client.call(fn)


def rerun_scripts(client, job_ids, kind="post"):
    """Re-run a finished job's post-render (or finished) scripts.

    kind: post -> lSetStatePostRenderScript | finished -> lSetStateFinishedScript.
    Re-runs ALL scripts of that phase (e.g. the previews AND any ShotGrid upload),
    useful for regenerating previews / A/B-testing a post-script change.
    """
    def fn(tcp):
        rrLib, rrJob = rr_modules()
        cmd = {
            "post": rrJob._LogMessage.lSetStatePostRenderScript,
            "finished": rrJob._LogMessage.lSetStateFinishedScript,
        }.get(kind)
        if cmd is None:
            return {"error": "kind must be 'post' or 'finished'"}
        numeric, resolved, unresolved = _resolve_ids(tcp, job_ids)
        if not numeric:
            return {"error": f"None of the given job ids resolved: {job_ids}"}
        if not tcp.jobSendCommand(numeric, cmd, 0):
            raise RuntimeError("jobSendCommand failed: " + tcp.errorMessage())
        out = {
            "status": "ok",
            "kind": kind,
            "affected": resolved,
            "note": "Re-runs ALL post/finished scripts for these jobs "
                    "(previews AND any publish/upload steps etc.).",
        }
        if unresolved:
            out["status"] = "partial"
            out["unresolved"] = unresolved
        return out

    return client.call(fn)
