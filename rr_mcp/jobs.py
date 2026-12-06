"""Job query, control, and modification logic."""

import glob
import os
import re

from .enums import DESTRUCTIVE_JOB, filter_map, job_command_map
from . import lookup as L
from .rrmods import rr_modules
from .serialize import job_detail, job_summary


# Back-compat names: the logic lives in lookup.py.
_set_filter = L.set_filter
_id_matches = L.id_matches
_resolve_ids = L.resolve_many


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
    sid = L.short_id(client, job_id)
    if not sid:
        return {"error": f"No job found with id {job_id!r}"}

    def fn(tcp):
        mi, info = L.find(tcp, sid, "info")
        if mi is None:
            return {"error": f"No job found with id {job_id!r}"}
        d = job_detail(info if info is not None else mi, mi)
        if info is None:
            d["warning"] = (
                "rrServer returned no jobInfo for this job: every field beyond "
                "id/user/app/project is absent, not null. Read the job's record "
                "under <RR_ROOT>/rrJobdata/<project>/<firstChar>/ for its scene "
                "path and logs."
            )
        return d

    return client.call(fn)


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
                     required_memory_gb=None, max_frame_time=None,
                     no_freeze_detection=None):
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
        if max_frame_time is not None:
            # RR's per-job "max frame time" parameter (raw value; 30 on the jobs
            # read 2026-12-06). The lever against the time-kill watchdog on a
            # live job, instead of resubmitting stuck frames.
            pid = rrJob._RRParams.rrpMaxFrameTime
            values.rrParam_Set(pid, int(max_frame_time)); flags.rrParam_Set(pid, 1)
            changed["max_frame_time"] = max_frame_time
        if no_freeze_detection is not None:
            oid = rrJob._RROptions.rroNoFreezeDetection
            values.rrOption_Set(oid, bool(no_freeze_detection)); flags.rrOption_Set(oid, True)
            changed["no_freeze_detection"] = bool(no_freeze_detection)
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
    """Return (numeric_id, jobFilesFolderName_Resolved) for a SHORT id."""
    mi, info = L.find(tcp, job_id, "info")
    if mi is None:
        return None, None
    folder = None
    if info is not None:
        try:
            v = info.jobFilesFolderName_Resolved
            folder = v() if callable(v) else v
        except Exception:
            folder = None
    return mi.ID, folder


# Chunk log names, as written by RR 9.1 (observed 2026-12-06):
#   <MMDD>_<HHMMs>___<startframe>_<Node>[_<FLAGS>].txt
#   e.g. 1206_14173___91_Node-A-GPU24_R.txt   (R = rendering now)
#        1206_14083___81_Node-A-GPU24_A.txt   (A = aborted/failed chunk)
#        1204_13254____0_Node-B-GPU16_P_A.txt (P = post-script run)
# The old glob '*_R_*.txt' for render logs matched none of these.
_LOG_NAME = re.compile(r"^(\d{4})_(\d+)_+(-?\d+)_(.+?)((?:_[A-Z])*)\.txt$")


def _log_kind(name):
    m = _LOG_NAME.match(name)
    flags = set((m.group(5) or "").strip("_").split("_")) - {""} if m else set()
    if "P" in flags:
        return "post", flags
    if "F" in flags:
        return "finished", flags
    return "render", flags


def _log_matches(name, kind):
    return kind == "all" or _log_kind(name)[0] == kind

# A render log can grow without bound; cap what one call will pull off the share.
_LOG_MAX_BYTES = 2 * 1024 * 1024


def get_job_log(client, job_id, kind="post", tail=200, contains="", node=""):
    r"""Read a job's RR render/script log from `%RR_ROOT%\rrJobdata\<folder>\log\`.

    kind: post (post-render/finished scripts - holds the previews stdout) |
    render (the per-frame render log) | finished | all.
    Returns the tail of the newest matching log, optionally filtered by `contains`
    (e.g. "OIIO" to see just the previews colour/timing lines). `node` keeps only
    that node's chunk logs (the newest is returned).
    """
    sid = L.short_id(client, job_id)
    if not sid:
        return {"error": f"No job found with id {job_id!r}"}

    def fn(tcp):
        _, folder = _resolve_job_folder(tcp, sid)
        if not folder:
            return {"error": f"No job / job folder for {job_id!r}"}
        rr_root = os.environ.get("RR_ROOT")
        logdir = os.path.join(rr_root, "rrJobdata", folder.strip("\\/"), "log")
        if not os.path.isdir(logdir):
            return {"error": f"No log dir: {logdir}"}
        files = sorted((f for f in glob.glob(os.path.join(logdir, "*.txt"))
                        if _log_matches(os.path.basename(f), kind)), key=os.path.getmtime)
        if node:
            # Chunk logs carry the node name: <date>_<time>____<n>_<Node>_<kind>_<x>.txt
            files = [f for f in files if node.casefold() in os.path.basename(f).casefold()]
        if not files:
            avail = [os.path.basename(f) for f in glob.glob(os.path.join(logdir, "*.txt"))]
            return {"error": f"No {kind!r} logs" + (f" for node {node!r}" if node else ""),
                    "logdir": logdir, "available": avail}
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
