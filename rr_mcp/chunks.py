"""Per-chunk view of a running job: who renders what, since when, and is it alive.

Why this exists: a job-level "frames_done is rising" hides ONE hung chunk that
blocks the end of the job. In practice that cost hours (a node missing a plugin
sat at 0 CPU for ~50 min per chunk while the job looked healthy). Watching per
chunk means, for every node currently on the job:

* the chunk range it holds (live client thread: jobSeqStart..jobSeqEnd),
* when it received that chunk (the job log's ``Receives a-b`` event),
* how long that is against the job's own average frame time,
* its CPU/GPU right now,
* how many of the chunk's frames have landed in the output folder, and when the
  newest one landed.

A chunk is flagged ``suspect`` when it has run more than 2x its expected time,
or when no frame has landed for more than 3x the average frame time while the
node shows (near) zero CPU and GPU. The flag is a prompt to read that node's
log (get_job_log(job, kind="render", node=...)), not a verdict.
"""

import os
import re
from datetime import datetime

from . import lookup as L
from .rrmods import rr_modules

_RECEIVE = re.compile(r"^\s*Receives\s+(\d+)\s*-\s*(\d+)")
_IDLE_PCT = 5.0


def _when(lg):
    w = getattr(lg, "when", None)
    if callable(w):
        w = w()
    return w if isinstance(w, datetime) else None


def _frame_files(out_dir, prefix, ext, padding):
    """{frame: mtime} for files in out_dir named <prefix><frame><ext>."""
    if not out_dir or not os.path.isdir(out_dir):
        return None
    rx = re.compile(r"^%s(\d{%d,})%s$" % (re.escape(prefix), max(1, padding or 1),
                                          re.escape(ext or "")), re.I)
    found = {}
    with os.scandir(out_dir) as it:
        for e in it:
            m = rx.match(e.name)
            if m:
                try:
                    found[int(m.group(1))] = e.stat().st_mtime
                except OSError:
                    pass
    return found


def job_chunks(client, job_id, check_output=True):
    from .diagnostics import _client_names, _iter_logs, _machine, _attr

    sid = L.short_id(client, job_id)
    if not sid:
        return {"error": "No job found with id %r" % job_id}

    def fn(tcp):
        _rrLib, rrJob = rr_modules()
        # Clients first, on a fresh list: which threads hold this job right now.
        if not tcp.clientGetList():
            raise RuntimeError("clientGetList failed: " + tcp.errorMessage())
        live = []
        for i in range(tcp.clients.count()):
            cl = tcp.clients.at(i)
            st = cl.status
            try:
                nthreads = int(st.maxJobThreads or 0)
            except Exception:
                nthreads = 0
            for t in range(nthreads):
                jt = cl.jobThread(t)
                if not jt.isRendering:
                    continue
                try:
                    jstr = rrJob.jID2Str(jt.jobID)
                except Exception:
                    continue
                if L.core(jstr) != L.core(sid):
                    continue
                live.append({
                    "node": cl.name(), "thread": t,
                    "chunk": [int(jt.jobSeqStart), int(jt.jobSeqEnd)],
                    # The job log counts in job-frame INDICES ("Receives 24-32"),
                    # the thread in frame numbers (91-99): keep both to match.
                    "_nr": (int(jt.jobSeqStartJobNr), int(jt.jobSeqEndJobNr)),
                    "step": int(jt.jobSeqStep or 1),
                    "thread_cpu": round(float(jt.jobCPU_Usage or 0), 1),
                    "node_cpu": round(float(st.CPU_Usage or 0), 1),
                    "node_gpu": round(float(st.GPU_Usage or 0), 1),
                    "memory_mb": int(jt.jobMemoryUsageMB or 0),
                    "net_in": _attr(st, "netTrafficSystem_IN"),
                })

        names = _client_names(tcp)
        mi, job = L.find(tcp, sid, "info")
        if mi is None:
            return {"error": "No job found with id %r" % job_id}
        if job is None:
            return {"job_id": mi.IDstr(), "error": "rrServer served no jobInfo for "
                    "this job; chunk view unavailable.", "live_chunks": live}

        # Latest 'Receives a-b' per node from the job log.
        received = {}
        for lg in _iter_logs(job):
            m = _RECEIVE.match(str(_attr(lg, "logString", "") or ""))
            if not m:
                continue
            node = _machine(_attr(lg, "whichMachine", -4), names)
            received[(node, int(m.group(1)), int(m.group(2)))] = _when(lg)

        avg = float(_attr(job, "infoAverageFrameTime", 0) or 0)
        frames = None
        out_dir = str(_attr(job, "imageDir", "") or "")
        if check_output:
            try:
                frames = _frame_files(out_dir, str(_attr(job, "imageFileName", "") or ""),
                                      str(_attr(job, "imageExtension", "") or ""),
                                      int(_attr(job, "imageFramePadding", 4) or 4))
            except OSError:
                frames = None

        now = datetime.now()
        chunks = []
        for c in live:
            a, b = c["chunk"]
            nframes = len(range(a, b + 1, max(1, c["step"])))
            nr = c.pop("_nr", None)
            started = received.get((c["node"],) + nr) if nr else None
            if started is None:
                started = received.get((c["node"], a, b))
            elapsed = (now - started).total_seconds() if started else None
            expected = avg * nframes if avg > 0 else None
            row = {k: v for k, v in c.items() if not k.startswith("_")}
            row["frames_in_chunk"] = nframes
            row["received_at"] = started.strftime("%Y-%m-%d %H:%M:%S") if started else None
            row["elapsed_min"] = round(elapsed / 60, 1) if elapsed is not None else None
            row["expected_min"] = round(expected / 60, 1) if expected else None
            last_landed_age = None
            if frames is not None:
                landed = {f: t for f, t in frames.items()
                          if a <= f <= b and (not started or t >= started.timestamp() - 5)}
                row["frames_landed"] = len(landed)
                if landed:
                    newest = max(landed.values())
                    last_landed_age = now.timestamp() - newest
                    row["last_frame_landed_min_ago"] = round(last_landed_age / 60, 1)
            reasons = []
            if expected and elapsed and elapsed > 2 * expected:
                reasons.append("running %.0fx its expected time" % (elapsed / expected))
            idle = c["node_cpu"] < _IDLE_PCT and c["node_gpu"] < _IDLE_PCT
            quiet = (last_landed_age if last_landed_age is not None else elapsed)
            if idle and avg > 0 and quiet is not None and quiet > 3 * avg:
                reasons.append("node CPU+GPU under %d%% and no frame for %.0f min"
                               % (_IDLE_PCT, quiet / 60))
            row["suspect"] = bool(reasons)
            if reasons:
                row["why"] = "; ".join(reasons)
                row["next"] = ("read the node's log: get_job_log(%r, kind='render', "
                               "node=%r)" % (L.core(mi.IDstr()), c["node"]))
            chunks.append(row)

        return {
            "job_id": mi.IDstr(),
            "numeric_id": str(mi.ID),
            "status": _attr(job, "statusAsString"),
            "frames_done": _attr(job, "framesDone"),
            "frames_total": _attr(job, "framesTotal"),
            "avg_frame_time_s": round(avg, 1),
            "render_time_remaining_s": _attr(job, "renderTime_remaining_seconds"),
            "output_dir": out_dir,
            "output_readable": frames is not None if check_output else None,
            "chunks": chunks,
            "suspect_count": sum(1 for r in chunks if r["suspect"]),
            "note": ("CPU/GPU are one sample taken now. Frames landed are counted "
                     "in output_dir as this machine sees it (a synced copy can lag)."),
        }

    return client.call(fn)
