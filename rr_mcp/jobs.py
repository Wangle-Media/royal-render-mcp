"""Job query, control, and modification logic."""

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
