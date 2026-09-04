"""Farm forensics: event timelines, failure classification, frame timing, node history.

These answer the questions a farm operator actually asks ("why is this shot late",
"is this node bad", "what should the freeze timeout be") and that otherwise get
rebuilt as one-off scripts on every show.

Two hard-won rules are encoded here, both from a delivered production:

1. **Classify failures by log TEXT, never by the log entry's numeric ``what`` id.**
   ``_Log.what`` has its OWN numbering, unrelated to the error-code enum. Mapping
   one onto the other turns routine job management and SUCCESSES into fabricated
   "disk space" and "froze" failures. The numeric id is reported as a hint only,
   and the same id is not even unique per message (id 9 is observed as both
   "Check start" and "Check end"), which is exactly why the text wins.

2. **Routine events must be excluded explicitly.** A job's log is mostly
   bookkeeping. Anything not matched as a genuine failure is either routine or
   reported as ``unclassified`` - never silently dropped, and never guessed at.
"""

import datetime
import os
import re
from collections import Counter, defaultdict

from .jobs import _id_matches, _set_filter
from .rrmods import rr_modules

# Failure taxonomy. Ordered: the first match wins, so the more specific and more
# operationally actionable causes are tested before the generic ones.
CATEGORIES = [
    ("NETWORK/UNC", re.compile(
        # The word boundary on "drive" is load-bearing: without it this matches
        # inside "driver" and files every GPU driver fault as a network problem.
        r"unc|network|share|\bdrive\b|disconnect|file ?server|"
        r"cannot (access|open|read|write)|no such file|path not found|"
        r"timed? out|timeout|connection|0x800", re.I)),
    ("DISK/SPACE", re.compile(r"disk|space|no room|full", re.I)),
    ("MEMORY", re.compile(r"memory|out of mem|oom|alloc|vram|gpu mem", re.I)),
    ("CRASH/FROZE", re.compile(
        r"crash|froze|frozen|hang|not respond|killed|terminat|abort", re.I)),
    ("GPU/DRIVER", re.compile(
        r"gpu|d3d|directx|nvidia|driver|device removed|dxgi|rhi|optix", re.I)),
    ("LICENSE", re.compile(r"licen|activat", re.I)),
    ("RENDER/APP", re.compile(
        r"unreal|moviepipeline|movie render|level sequence|assertion|ensure|"
        r"render failed|error rendering", re.I)),
]

# A log line is a genuine failure only if it matches FAIL_RX and does NOT match
# ROUTINE_RX. Order matters: routine wins, because bookkeeping text often contains
# failure-shaped words ("revert assignment", "reset & delete frames").
FAIL_RX = re.compile(
    r"\berror\b|\babort|crash|frozen|froze|unc|no .*space|out of mem|"
    r"assignment (lost|wrong)|failed|denied|"
    # A refused license reads "Could not activate" and contains none of the
    # words above, so without these a license failure was never even considered
    # for classification and vanished from every report.
    r"licen|could not|cannot |unable to", re.I)
ROUTINE_RX = re.compile(
    r"check (end|start)|first check|job (was )?(finished|submitted)|"
    r"all frames (done|deleted)|reset & delete|settings changed|"
    r"sequence (divide|changed)|receives|successful|client waits|"
    r"enable|disable|wait-for|revert .*assignment|"
    # Deliberate preemption by a higher-priority job is farm policy working as
    # configured, not a fault. Counting it as a failure makes every priority
    # bump look like an incident. A plain unexplained abort still counts.
    r"abort other low-?prio", re.I)

# Observational only: these ids were read off a live server and are NOT a
# documented enum. Never branch on them; they annotate, the text decides.
_WHAT_HINTS = {
    26: "submitted", 43: "firstCheck", 9: "check", 21: "receive",
    14: "successful", 63: "waitForDone", 36: "render-error", 24: "foundLogError",
    37: "wait", 35: "abortFrozen", 34: "abortLowMem", 55: "uncFailed",
    57: "assignLost", 15: "renderAborted", 10: "executeErr", 3: "disable",
    4: "disableAbort", 53: "disableNoFrames", 71: "successNoFrames",
    41: "segTooShort", 13: "changeClient",
}

# Negative machine indices are server-side actors, not render nodes.
_NEG_MACHINES = {
    -1: "rrServer", -2: "rrControl", -3: "rrWebsite", -4: "unknown",
    -5: "remote", -6: "jobAuth", -7: "rrClient", -8: "cloudMgr",
}


def classify(message):
    """Return the taxonomy bucket for a message, or 'unclassified'.

    'unclassified' is a real outcome, not a fallback to hide behind: an unknown
    failure the operator must look at with their own eyes is more useful than a
    confident wrong bucket.
    """
    text = message or ""
    for name, rx in CATEGORIES:
        if rx.search(text):
            return name
    return "unclassified"


def is_failure(text):
    """True only for genuine failure text. Routine bookkeeping is excluded."""
    s = text or ""
    return bool(FAIL_RX.search(s)) and not bool(ROUTINE_RX.search(s))


def _attr(obj, name, default=None):
    """Read obj.name, calling it if it is a bound method."""
    try:
        v = getattr(obj, name)
    except Exception:
        return default
    if callable(v):
        try:
            v = v()
        except Exception:
            return default
    return v


def _client_names(tcp):
    names = {}
    try:
        if tcp.clientGetList():
            for i in range(tcp.clients.count()):
                nm = _attr(tcp.clients.at(i), "name")
                if nm:
                    names[i] = str(nm)
    except Exception:
        pass
    return names


def _machine(idx, names):
    try:
        idx = int(idx)
    except Exception:
        return str(idx)
    if idx < 0:
        return _NEG_MACHINES.get(idx, "server%d" % idx)
    return names.get(idx, "client#%d" % idx)


def _resolve_job(tcp, job_id):
    """Return the job info object for a short id, or None."""
    _set_filter(tcp, contains=job_id)
    if not tcp.jobList_GetInfo():
        return None
    for i in range(tcp.jobs.getMaxJobsFiltered()):
        mi = tcp.jobs.getJobMinInfo_filterQueue(i)
        if _id_matches(mi.IDstr(), job_id):
            return tcp.jobs.getJobInfo(mi.ID)
    return None


def _iter_logs(job):
    for k in range(int(_attr(job, "logCount", 0) or 0)):
        try:
            yield job.getLog(k)
        except Exception:
            continue


def _iter_errors(job):
    for k in range(int(_attr(job, "errorCount", 0) or 0)):
        try:
            yield job.getError(k)
        except Exception:
            continue


# --------------------------------------------------------------------- events
def job_events(client, job_id, limit=200, failures_only=False):
    """Ordered event timeline for one job."""
    def fn(tcp):
        names = _client_names(tcp)
        job = _resolve_job(tcp, job_id)
        if job is None:
            return {"error": "No job found with id %r" % job_id}
        events = []
        for lg in _iter_logs(job):
            text = str(_attr(lg, "logString", "") or "").strip()
            if failures_only and not is_failure(text):
                continue
            what = _attr(lg, "what")
            events.append({
                "when": str(_attr(lg, "when", "")),
                "event": _WHAT_HINTS.get(what, "what#%s" % what),
                "machine": _machine(_attr(lg, "whichMachine", -4), names),
                "frames_missing": _attr(lg, "fMissing"),
                "seq_start": _attr(lg, "seqStart"),
                "seq_end": _attr(lg, "seqEnd"),
                "text": text,
                "is_failure": is_failure(text),
            })
        total = len(events)
        if limit and total > limit:
            events = events[-limit:]
        return {
            "job_id": str(_attr(job, "IDstr", job_id)),
            "status": _attr(job, "statusAsString"),
            "frames_done": _attr(job, "framesDone"),
            "frames_total": _attr(job, "framesTotal"),
            "date_render_start": str(_attr(job, "dateRenderStart", "")),
            "date_finished": str(_attr(job, "dateFinished", "")),
            "counters": {
                "sent": _attr(job, "infoTotalSend"),
                "crashed": _attr(job, "infoTotalCrashed"),
                "failed": _attr(job, "infoTotalFailed"),
                "aborted": _attr(job, "infoTotalAborted"),
                "frames_returned": _attr(job, "infoTotal_FramesReturned"),
            },
            "events_total": total,
            "events_returned": len(events),
            "events": events,
            "note": ("'event' is an observational label for the log entry's numeric "
                     "id and is not authoritative; 'text' is."),
        }

    return client.call(fn)


# ------------------------------------------------------------------- diagnose
def job_diagnose(client, job_id="", project="", scene_contains="", user="",
                 status="all", limit=200, samples_per_bucket=4):
    """Classify failures across one job or a filtered set of jobs."""
    def fn(tcp):
        names = _client_names(tcp)
        jobs = []
        if job_id:
            j = _resolve_job(tcp, job_id)
            if j is None:
                return {"error": "No job found with id %r" % job_id}
            jobs = [j]
        else:
            _set_filter(tcp, user=user, project=project,
                        contains=scene_contains, status=status)
            if not tcp.jobList_GetInfo():
                raise RuntimeError("jobList_GetInfo failed: " + tcp.errorMessage())
            n = min(tcp.jobs.getMaxJobsFiltered(), max(0, limit))
            for i in range(n):
                mi = tcp.jobs.getJobMinInfo_filterQueue(i)
                info = tcp.jobs.getJobInfo(mi.ID)
                if info is not None:
                    jobs.append(info)

        buckets = Counter()
        per_machine = defaultdict(Counter)
        samples = defaultdict(list)
        counters = Counter()
        jobs_with_failures = 0
        routine_seen = 0

        for job in jobs:
            had = False
            for f in ("infoTotalSend", "infoTotalCrashed", "infoTotalFailed",
                      "infoTotalAborted"):
                counters[f] += int(_attr(job, f, 0) or 0)
            # server-recorded error entries
            for e in _iter_errors(job):
                msg = str(_attr(e, "errorString", "") or "").strip()
                machine = _machine(_attr(e, "whichMachine", -4), names)
                bucket = classify(msg)
                buckets[bucket] += 1
                per_machine[machine][bucket] += 1
                had = True
                if msg and len(samples[bucket]) < samples_per_bucket:
                    samples[bucket].append({"machine": machine, "message": msg[:200]})
            # failure lines in the event log, by TEXT (see module docstring)
            for lg in _iter_logs(job):
                text = str(_attr(lg, "logString", "") or "").strip()
                if not text:
                    continue
                if ROUTINE_RX.search(text):
                    routine_seen += 1
                    continue
                if not is_failure(text):
                    continue
                machine = _machine(_attr(lg, "whichMachine", -4), names)
                bucket = classify(text)
                buckets[bucket] += 1
                per_machine[machine][bucket] += 1
                had = True
                if len(samples[bucket]) < samples_per_bucket:
                    samples[bucket].append({"machine": machine, "message": text[:200]})
            if had:
                jobs_with_failures += 1

        sent = counters["infoTotalSend"]
        bad = counters["infoTotalCrashed"] + counters["infoTotalFailed"]
        return {
            "jobs_examined": len(jobs),
            "jobs_with_failures": jobs_with_failures,
            "failure_events": sum(buckets.values()),
            "routine_events_excluded": routine_seen,
            "farm_counters": {
                "frames_sent": sent,
                "crashed": counters["infoTotalCrashed"],
                "failed": counters["infoTotalFailed"],
                "aborted": counters["infoTotalAborted"],
                "crash_fail_rate_pct": round(100.0 * bad / sent, 1) if sent else None,
            },
            "by_bucket": dict(buckets.most_common()),
            "by_machine": {m: dict(c.most_common()) for m, c in sorted(
                per_machine.items(), key=lambda kv: -sum(kv[1].values()))},
            "samples": {k: v for k, v in samples.items()},
            "note": ("Failures are classified by log TEXT; the numeric event id is "
                     "never used to decide. 'unclassified' means a real failure whose "
                     "cause is not in the taxonomy, not an absence of failures."),
        }

    return client.call(fn)


# ---------------------------------------------------------------- frame times
def job_frame_times(client, job_id="", project="", scene_contains="", user="",
                    status="all", limit=100):
    """Per-job average frame time and freeze events, for timeout sizing."""
    def fn(tcp):
        names = _client_names(tcp)
        rows, freezes = [], []
        if job_id:
            j = _resolve_job(tcp, job_id)
            if j is None:
                return {"error": "No job found with id %r" % job_id}
            jobs = [j]
        else:
            _set_filter(tcp, user=user, project=project,
                        contains=scene_contains, status=status)
            if not tcp.jobList_GetInfo():
                raise RuntimeError("jobList_GetInfo failed: " + tcp.errorMessage())
            n = min(tcp.jobs.getMaxJobsFiltered(), max(0, limit))
            jobs = []
            for i in range(n):
                mi = tcp.jobs.getJobMinInfo_filterQueue(i)
                info = tcp.jobs.getJobInfo(mi.ID)
                if info is not None:
                    jobs.append(info)

        for job in jobs:
            avg = float(_attr(job, "infoAverageFrameTime", 0) or 0)
            total = int(_attr(job, "framesTotal", 0) or 0)
            jid = str(_attr(job, "IDstr", ""))
            rows.append({
                "job_id": jid,
                "status": _attr(job, "statusAsString"),
                "frames_done": _attr(job, "framesDone"),
                "frames_total": total,
                "avg_frame_seconds": avg,
                "avg_frame_seconds_returned": float(
                    _attr(job, "infoAverageFrameTime_FramesReturned", 0) or 0),
                # Summed frame cost, NOT elapsed wall-clock: a job spread over N
                # nodes finishes in roughly this over N. Naming it "estimated
                # duration" would overstate every parallel job by that factor.
                "total_frame_minutes": round(avg * total / 60.0, 1) if (avg and total) else None,
                "crashed": _attr(job, "infoTotalCrashed"),
            })
            for lg in _iter_logs(job):
                text = str(_attr(lg, "logString", "") or "")
                low = text.lower()
                if "froze" in low or "frozen" in low:
                    freezes.append({
                        "job_id": jid,
                        "when": str(_attr(lg, "when", "")),
                        "machine": _machine(_attr(lg, "whichMachine", -4), names),
                        "text": text.strip()[:160],
                    })

        timed = sorted(r["avg_frame_seconds"] for r in rows if r["avg_frame_seconds"] > 0)
        rows.sort(key=lambda r: -(r["avg_frame_seconds"] or 0))
        summary = None
        if timed:
            summary = {
                "min": timed[0],
                "max": timed[-1],
                "median": timed[len(timed) // 2],
                "jobs_with_timing": len(timed),
                # A freeze timeout below the slowest observed frame aborts healthy
                # renders; this is the floor, not a recommendation.
                "freeze_timeout_floor_minutes": round(timed[-1] / 60.0, 1),
            }
        return {"jobs": rows, "timing_summary": summary,
                "freeze_events": freezes[:50], "freeze_event_count": len(freezes),
                "note": ("avg_frame_seconds is the server's own per-frame average. "
                         "total_frame_minutes is summed frame cost, not elapsed time: "
                         "divide by the number of nodes that worked the job for "
                         "wall-clock.")}

    return client.call(fn)


# --------------------------------------------------------------- node history
# Render logs are named like "MMDD_HHMMS___NN_<ClientName>[_suffix].txt"; the
# suffix marks a phase (crash/abort/pre/post/finished) rather than a render.
_LOG_NAME_RX = re.compile(
    r"^(?P<stamp>\d{4}_\d{5})_+\d*_?(?P<client>[A-Za-z0-9\-]+)"
    r"(?P<suffix>(?:_[A-Za-z0-9]+)*)\.txt$")
_SUCCESS_RX = re.compile(r"job task completed successfully", re.I)
_FAILED_RX = re.compile(
    r"application crashed|no new frame found|could not activate|"
    r"executable returned with an error|error: executable crashed", re.I)

# A silent alias for "no license granted", learned from job {TFS- } (Pandora 2020,
# Sh0044 LGT, 2026-09-04): Cinema 4D 2026 + Redshift crashed with a generic
# ACCESS_VIOLATION on two different GPU models (RTX 4090 and RTX 5070) at
# unrelated frame ranges. Two different GPUs failing identically pointed away
# from hardware. Root cause, confirmed outside these logs: the Redshift/C4D
# license was not assigned to those nodes and needed reassigning/refreshing in
# the Maxon licensing setup. The one place that showed it was this line, which
# C4D prints in every render log's startup header (not just crash reports):
#
#     LicenseFlags = ""
#
# Empty means no license flags were obtained for that render session at all -
# direct evidence from the app itself, independent of and more reliable than
# the crash text that follows minutes later. `classify()` in this module never
# sees it, because job_diagnose only reads RR's short internal event strings,
# never the render log body. This node_history scan does read the render log
# body, so that is where the check lives.
_LICENSE_FLAG_EMPTY_RX = re.compile(r'LicenseFlags\s*=\s*""')


def node_history(client, node="", app_contains="", max_logs=400, rr_root=None):
    """Per-node render outcomes read from the farm's retained job logs.

    Answers "when did this machine last successfully render an X job", which is
    the question behind every "is this node bad" investigation. Bounded by
    ``max_logs`` because the log tree lives on shared storage.
    """
    def fn(tcp):
        root = rr_root or os.environ.get("RR_ROOT") or ""
        base = os.path.join(root, "rrJobdata")
        if not os.path.isdir(base):
            return {"error": "job data folder not found: %s" % base}

        found = []
        for dirpath, dirnames, filenames in os.walk(base):
            if os.path.basename(dirpath).lower() != "log":
                continue
            for name in filenames:
                if not name.endswith(".txt"):
                    continue
                m = _LOG_NAME_RX.match(name)
                if not m:
                    continue
                cname = m.group("client")
                if node and node.lower() not in cname.lower():
                    continue
                path = os.path.join(dirpath, name)
                try:
                    mtime = os.path.getmtime(path)
                except OSError:
                    continue
                found.append((mtime, path, name, cname, m.group("suffix") or ""))
        found.sort(reverse=True)
        truncated = len(found) > max_logs
        found = found[:max_logs]

        per_node = defaultdict(
            lambda: {"success": [], "failure": [], "other": 0, "script_phase": 0,
                     "license_flag_empty": 0})
        scanned = 0
        for mtime, path, name, cname, suffix in found:
            # A node that only ever ran PRE/POST/FINISHED SCRIPT phases has not
            # rendered anything. Counting a script log as a render success is the
            # exact false reassurance this tool exists to prevent: it would report
            # a node as healthy at an app it has not actually rendered in weeks.
            # Observed suffixes: none/_C/_A are render attempts (plain, crash,
            # abort); _P/_F and _tB_* are script phases.
            # A node name carries no underscores, so every trailing "_X" is a
            # marker and real logs carry more than one ("_tB_F"). The PHASE is
            # the last marker; taking the whole suffix misreads those entirely.
            phase = (suffix.rsplit("_", 1)[-1] if suffix else "").upper()
            is_render = phase in ("", "C", "A")
            try:
                with open(path, "rb") as fh:
                    blob = fh.read(600000)
                text = blob.decode("utf-8", errors="replace")
            except OSError:
                continue
            scanned += 1
            app = ""
            am = re.search(r"Render config used:\s*(.+)", text)
            if am:
                app = am.group(1).strip()[:60]
            rm = re.search(r'rrJobRenderer\s*=\s*"([^"]*)"', text)
            renderer = rm.group(1) if rm else ""
            if app_contains and app_contains.lower() not in (app + " " + renderer).lower():
                continue
            when = datetime.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
            license_flag_empty = bool(_LICENSE_FLAG_EMPTY_RX.search(text))
            rec = {"when": when, "log": name, "app": app, "renderer": renderer,
                   "license_flag_empty": license_flag_empty}
            if not is_render:
                per_node[cname]["script_phase"] += 1
                continue
            if license_flag_empty:
                per_node[cname]["license_flag_empty"] += 1
            if _FAILED_RX.search(text):
                per_node[cname]["failure"].append(rec)
            elif _SUCCESS_RX.search(text):
                per_node[cname]["success"].append(rec)
            else:
                per_node[cname]["other"] += 1

        out = {}
        for cname, d in per_node.items():
            succ, fail = d["success"], d["failure"]
            out[cname] = {
                "render_successes": len(succ),
                "render_failures": len(fail),
                "inconclusive": d["other"],
                "script_phase_only_logs": d["script_phase"],
                "license_flag_empty_logs": d["license_flag_empty"],
                "last_success": succ[0] if succ else None,
                "last_failure": fail[0] if fail else None,
                "recent_successes": succ[:5],
                "recent_failures": fail[:5],
            }
        return {
            "logs_matched": len(found),
            "logs_scanned": scanned,
            "truncated": truncated,
            "nodes": out,
            "note": ("Read from RETAINED logs only: a node's older successes may have "
                     "been purged with their jobs, so absence here is not proof a node "
                     "never succeeded." + (" Raise max_logs: the scan hit its cap."
                                           if truncated else "") +
                     " license_flag_empty_logs counts render logs whose C4D startup "
                     "header showed LicenseFlags = \"\" (no license obtained for that "
                     "session) - if this is nonzero alongside crashes, suspect a "
                     "license not assigned/refreshed on that node before suspecting "
                     "hardware, see {TFS- } 2026-09-04."),
        }

    return client.call(fn)


def node_triage(client, project="", scene_contains="", user="", status="all",
                limit=200, max_logs=400, node=""):
    """Which nodes are healthy, and what is wrong with the ones that are not.

    Joins the two views that answer that question separately and misleadingly on
    their own: the queue's per-node failure buckets (what kind of fault, from the
    server's record) and the retained logs (whether the node is actually
    completing renders at all). A node can look busy and fault-free in one view
    while having rendered nothing successfully for days in the other.
    """
    diag = job_diagnose(client, project=project, scene_contains=scene_contains,
                        user=user, status=status, limit=limit)
    hist = node_history(client, node=node, max_logs=max_logs)
    if "error" in hist:
        hist = {"nodes": {}, "note": hist["error"]}

    nodes = {}
    for name in set(diag.get("by_machine", {})) | set(hist.get("nodes", {})):
        if name in _NEG_MACHINES.values():
            continue          # server-side actors are not render nodes
        buckets = diag.get("by_machine", {}).get(name, {})
        h = hist.get("nodes", {}).get(name, {})
        succ = h.get("render_successes", 0)
        fail = h.get("render_failures", 0)
        attempts = succ + fail
        verdict, reasons = "ok", []
        if attempts and succ == 0:
            verdict = "failing"
            reasons.append("no successful render in %d retained attempts" % attempts)
        elif attempts >= 5 and fail > succ:
            verdict = "degraded"
            reasons.append("more failures than successes (%d vs %d)" % (fail, succ))
        elif not attempts and h.get("script_phase_only_logs"):
            verdict = "script-only"
            reasons.append("only script phases in retained logs, no render attempts")
        elif not attempts:
            verdict = "unknown"
            reasons.append("no retained render logs for this node")
        dominant = max(buckets.items(), key=lambda kv: kv[1])[0] if buckets else None
        if dominant:
            reasons.append("queue failures mostly %s" % dominant)
        license_flag_empty = h.get("license_flag_empty_logs", 0)
        if license_flag_empty and fail:
            # See _LICENSE_FLAG_EMPTY_RX: this overrides the hardware-sounding
            # verdict above, because that verdict is inferred from failure COUNT
            # alone and cannot tell a bad GPU from a missing license.
            reasons.append(
                "%d of its render logs show LicenseFlags = \"\" (no license "
                "obtained) - check Redshift/C4D license assignment on this node "
                "before treating it as a hardware fault" % license_flag_empty)
        nodes[name] = {
            "verdict": verdict,
            "reasons": reasons,
            "render_successes": succ,
            "render_failures": fail,
            "license_flag_empty_logs": license_flag_empty,
            "last_success": h.get("last_success"),
            "last_failure": h.get("last_failure"),
            "queue_failure_buckets": buckets,
            "dominant_cause": dominant,
        }

    order = {"failing": 0, "degraded": 1, "script-only": 2, "unknown": 3, "ok": 4}
    ranked = dict(sorted(nodes.items(),
                         key=lambda kv: (order.get(kv[1]["verdict"], 9),
                                         -kv[1]["render_failures"])))
    return {
        "nodes": ranked,
        "summary": {v: sum(1 for n in nodes.values() if n["verdict"] == v)
                    for v in ("failing", "degraded", "script-only", "unknown", "ok")},
        "note": ("'failing' means retained logs show render ATTEMPTS but no "
                 "successes, which is the state that hides behind a node that "
                 "still looks online and still runs script phases. Retained logs "
                 "only, so a node with no history is 'unknown', never 'ok'."),
    }
