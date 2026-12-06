"""Convert Royal Render native job/client objects into plain JSON-safe dicts."""

_PRIMITIVE = (int, float, str, bool)


def _prim(v):
    if v is None or isinstance(v, _PRIMITIVE):
        return v
    return str(v)


def _val(obj, attr, default=None):
    """Read ``obj.attr``; call it if it's a method; coerce to a JSON-safe primitive."""
    try:
        v = getattr(obj, attr)
    except Exception:
        return default
    if callable(v):
        try:
            v = v()
        except Exception:
            return default
    return _prim(v)


def _app_name(job):
    app = getattr(job, "renderApp", None)
    if app is None:
        return None
    name = getattr(app, "name", None)
    if callable(name):
        try:
            name = name()
        except Exception:
            name = None
    if isinstance(name, str) and name:
        return name
    return _prim(app)


def job_summary(job, mininfo=None):
    """Compact view for list results.

    ``job`` may be the same object as ``mininfo`` when full info was not
    available for this row. In that case only the minInfo-backed fields carry
    data; the row says so explicitly via ``detail_level`` instead of presenting
    a null-stuffed record that reads like a job with no scene and no status.
    """
    src = mininfo if mininfo is not None else job
    full = job is not src
    numeric = _val(src, "ID")
    d = {
        "id": _val(src, "IDstr"),
        # The unique id. Short ids derive from the submit second and collide;
        # a string because 64-bit ints lose precision in JSON/JS clients.
        "numeric_id": str(numeric) if numeric is not None else None,
        "detail": "full" if full else "minimal",
        "user": _val(src, "userName"),
        "app": _app_name(job) or _val(src, "renderApp"),
        "renderer": _val(job, "rendererName") or _val(src, "rendererName"),
        "project": _val(job, "companyProjectName") or _val(src, "companyProjectName"),
        "scene": _val(job, "sceneName"),
        "layer": _val(job, "layer"),
        "status": _val(job, "statusAsString"),
        "is_rendering": _val(job, "isRendering"),
        "disabled": _val(job, "disabled"),
        "priority": _val(job, "priority"),
        "frames_total": _val(job, "framesTotal"),
        "frames_done": _val(job, "framesDone"),
        "frames_left": _val(job, "framesLeft"),
        "error_count": _val(job, "errorCount"),
        "clients_rendering": _val(job, "clientsRenderingCount"),
    }
    if not full:
        d["detail_level"] = "min"
        d["note"] = "Full job info unavailable for this row; null fields are unknown, not empty."
    return d


def job_detail(job, mininfo=None):
    """Full view for a single job.

    CAVEAT (observed on a 570-job queue, 2026-09-29): rrServer does not return a
    jobInfo for every job -- older/finished jobs commonly come back as min-info only.
    Those records carry id/user/app/project and NOTHING else, and the same gap makes
    them invisible to the server-side ``scene_contains`` filter, so a scene search
    silently under-reports instead of erroring. Check ``detail`` before trusting a
    null, and treat a filtered list as a lower bound, never an inventory.

    To enumerate a project exhaustively, read the job-data folders instead:
        <RR_ROOT>/rrJobdata/<project>/<firstChar>/<JOBID>_<hash>_<App>__<scene>
    The folder name carries the job id and app, and log/*.txt inside holds the full
    scene path. That found 69 Fusion comp jobs where ``scene_contains`` found 4.
    """
    d = job_summary(job, mininfo)
    d.update(
        {
            "scene_display": _val(job, "sceneDisplayName"),
            "camera": _val(job, "camera"),
            "app_version": _val(getattr(job, "renderApp", None), "versionName"),
            "output_file": _val(job, "imageFileName"),
            "output_dir": _val(job, "imageDir"),
            "output_extension": _val(job, "imageExtension"),
            "frame_padding": _val(job, "imageFramePadding"),
            "image_width": _val(job, "imageWidth"),
            "image_height": _val(job, "imageHeight"),
            "seq_start": _val(job, "seqStart"),
            "seq_end": _val(job, "seqEnd"),
            "seq_step": _val(job, "seqStep"),
            # "project" already set by job_summary, with a minInfo fallback.
            "division": _val(job, "division"),
            "submit_machine": _val(job, "submitMachine"),
            "date_submitted": _val(job, "dateSubmitted"),
            "date_render_start": _val(job, "dateRenderStart"),
            "render_time_remaining_seconds": _val(job, "renderTime_remaining_seconds"),
            "avg_frame_time": _val(job, "infoAverageFrameTime"),
            "error_count_server": _val(job, "errorCountServer"),
            "disabled_because_of_errors": _val(job, "disabledBecausOfErrors"),
            "approved_main": _val(job, "userApprovedMain"),
            "wait_for_id": _val(job, "waitForID"),
            "seq_frameset": _val(job, "seqFrameSet"),
            "custom_seq": _val(job, "customSeqName"),
            "custom_shot": _val(job, "customShotName"),
            "custom_version": _val(job, "customVersionName"),
            "custom_job_type": _val(job, "customJobType"),
        }
    )
    return d


def thread_info(jt, rrJob):
    d = {
        "status": _val(jt, "clientStatusAsStringSingle"),
        "is_rendering": _val(jt, "isRendering"),
        "cpu_usage": _val(jt, "jobCPU_Usage"),
        "memory_mb": _val(jt, "jobMemoryUsageMB"),
        "max_cores": _val(jt, "maxCoresSetForJob"),
    }
    if _val(jt, "isRendering"):
        jid = getattr(jt, "jobID", None)
        try:
            d["job_id"] = rrJob.jID2Str(jid)
        except Exception:
            d["job_id"] = None
        d["seq_start"] = _val(jt, "jobSeqStart")
        d["seq_end"] = _val(jt, "jobSeqEnd")
    return d


def client_info(client, rrJob, include_threads=True):
    status = getattr(client, "status", None)
    hw = getattr(client, "hw", None)
    d = {
        "name": _val(client, "name"),
        "enabled": _val(status, "enabled"),
        "cpu_usage": _val(status, "CPU_Usage"),
        "gpu_usage": _val(status, "GPU_Usage"),
        "max_job_threads": _val(status, "maxJobThreads"),
        "logged_artist": _val(status, "loggedArtist"),
        "client_version": _val(status, "version"),
        "running_as_service": _val(status, "isRunningAsService"),
        "cores": _val(hw, "nrCores"),
        "memory_mb": _val(hw, "totalMemoryMB"),
        "gpu_count": _val(hw, "gpuCount"),
        "os": _val(hw, "OSasString"),
        "ghz_effective": _val(hw, "ghzEffective"),
    }
    if include_threads and status is not None:
        threads = []
        try:
            n = int(getattr(status, "maxJobThreads", 0) or 0)
        except Exception:
            n = 0
        for t in range(n):
            try:
                threads.append(thread_info(client.jobThread(t), rrJob))
            except Exception:
                pass
        d["threads"] = threads
    return d
