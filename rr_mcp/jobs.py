"""Job query, control, and modification logic."""

import glob
import os

from .enums import DESTRUCTIVE_JOB, filter_map, job_command_map
from .rrmods import rr_modules
from .serialize import job_detail, job_summary


def _set_filter(tcp, user="", project="", contains="", status="all"):
    rrLib, rrJob = rr_modules()
    fid = filter_map(rrLib).get(status, rrLib._filterIDs.isAll)
    tcp.jobList_SetFilter4(
        user or "", "", project or "", rrJob._renderType.stUnset, 0,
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
        for i in range(min(matched, max(0, limit))):
            mi = jobs.getJobMinInfo_filterQueue(i)
            info = jobs.getJobInfo(mi.ID)
            out.append(job_summary(info if info is not None else mi, mi))
        return {
            "total_in_queue": total,
            "matched": matched,
            "returned": len(out),
            "jobs": out,
        }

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
                return job_detail(info if info is not None else mi, mi)
        return {"error": f"No job found with id {job_id!r}"}

    return client.call(fn)


def _id_matches(idstr, wanted):
    return idstr == wanted or idstr.strip("{}") == wanted.strip("{}")


def _resolve_ids(tcp, id_strs):
    """Map RR short-id strings (e.g. '{85Ob}') to numeric IDs."""
    numeric, resolved = [], []
    for s in id_strs:
        _set_filter(tcp, contains=s)
        if not tcp.jobList_GetBasic():
            continue
        jobs = tcp.jobs
        for i in range(jobs.getMaxJobsFiltered()):
            mi = jobs.getJobMinInfo_filterQueue(i)
            if _id_matches(mi.IDstr(), s):
                numeric.append(mi.ID)
                resolved.append(mi.IDstr())
    return numeric, resolved


def job_command(client, job_ids, action, confirm=False):
    action = action.lower()

    def fn(tcp):
        rrLib, rrJob = rr_modules()
        cmds = job_command_map(rrJob)
        if action not in cmds:
            return {"error": f"Unknown action {action!r}. Valid: {sorted(cmds)}"}

        numeric, resolved = _resolve_ids(tcp, job_ids)
        if not numeric:
            return {"error": f"None of the given job ids resolved: {job_ids}"}

        if action in DESTRUCTIVE_JOB and not confirm:
            return {
                "status": "preview_only",
                "action": action,
                "would_affect": resolved,
                "note": "Destructive action. Re-call with confirm=true to execute.",
            }

        if not tcp.jobSendCommand(numeric, cmds[action], 0):
            raise RuntimeError("jobSendCommand failed: " + tcp.errorMessage())
        return {"status": "ok", "action": action, "affected": resolved}

    return client.call(fn)


def set_job_settings(client, job_ids, priority=None, seq_start=None, seq_end=None,
                     seq_step=None, division=None):
    def fn(tcp):
        rrLib, rrJob = rr_modules()
        numeric, resolved = _resolve_ids(tcp, job_ids)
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

        if not changed:
            return {"error": "No settings provided to change."}
        if not tcp.jobModify(numeric, values, flags):
            raise RuntimeError("jobModify failed: " + tcp.errorMessage())
        return {"status": "ok", "affected": resolved, "changed": changed}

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


_LOG_PATTERNS = {"post": "*_P_*.txt", "finished": "*_F_*.txt", "all": "*.txt"}


def get_job_log(client, job_id, kind="post", tail=200, contains=""):
    r"""Read a job's RR render/script log from `%RR_ROOT%\rrJobdata\<folder>\log\`.

    kind: post (post-render/finished scripts — holds the previews stdout) | all.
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
        with open(newest, "r", errors="replace") as fh:
            lines = fh.readlines()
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
        numeric, resolved = _resolve_ids(tcp, job_ids)
        if not numeric:
            return {"error": f"None of the given job ids resolved: {job_ids}"}
        if not tcp.jobSendCommand(numeric, cmd, 0):
            raise RuntimeError("jobSendCommand failed: " + tcp.errorMessage())
        return {
            "status": "ok",
            "kind": kind,
            "affected": resolved,
            "note": "Re-runs ALL post/finished scripts for these jobs "
                    "(previews AND any ShotGrid upload etc.).",
        }

    return client.call(fn)
