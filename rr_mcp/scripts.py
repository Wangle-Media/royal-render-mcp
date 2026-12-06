"""Read and switch a job's pre/post/preview/finished scripts AFTER submission.

Verified on RR 9.1.13 (2026-12-06): a job's script list is in its 'send'
settings (``prePostCommand(i)`` -> name/enabled/type/paramA/paramB), and
``jobModify`` with ``prePostCommand_Set`` on both the values and the change-flags
object flips exactly that entry (enable then disable read back correctly, the
other 20 entries unchanged).

Why it matters: a job's flags do NOT follow the farm-wide cfg defaults
(``PrePostChecked`` in _prepost_scripts). A job submitted on 4 Dec had the v2
previews ON, the old preview scripts OFF and even Sequence Check OFF, while the
cfg defaults say the opposite. Read the job, don't infer from the cfg.
"""

from . import lookup as L
from .rrmods import rr_modules

# PrePostCommand.type as observed: 0 pre-render, 1 post-render, 2 finished,
# 3 preview (e.g. 'Shotgun -pre- update Stats' = 0, 'Sequence Check' = 1,
# 'Shotgun - Publish Movie' = 2, 'Shotgun - Add Preview' = 3).
_TYPES = {0: "pre", 1: "post", 2: "finished", 3: "preview"}


def _norm(name):
    """'PPCreatePreviews(v2)', 'Create Previews (v2)', 'createpreviews(v2)' -> same key.

    Cut to 20 characters after the PP prefix, as RR stores them: the job lists
    'Shotgun - Publish Sequence' as 'PPShotgun-PublishSeque'.
    """
    s = str(name or "").replace(" ", "").casefold()
    s = s[2:] if s.startswith("pp") else s
    return s[:20]


def _entries(send):
    out = []
    for i in range(int(send.prePostCommandCount)):
        p = send.prePostCommand(i)
        out.append({"index": i, "name": p.name, "enabled": bool(p.enabled),
                    "type": _TYPES.get(int(p.type), str(p.type))})
    return out


def job_scripts(client, job_id):
    sid = L.short_id(client, job_id)
    if not sid:
        return {"error": "No job found with id %r" % job_id}

    def fn(tcp):
        mi, send = L.find(tcp, sid, "send")
        if mi is None:
            return {"error": "No job found with id %r" % job_id}
        if send is None:
            return {"error": "Job settings not served; retry."}
        ents = _entries(send)
        return {"job_id": mi.IDstr(), "scripts": ents,
                "enabled": [e["name"] for e in ents if e["enabled"]]}

    return client.call(fn)


def set_job_scripts(client, job_ids, enable=None, disable=None):
    """Enable/disable scripts by name on submitted jobs (names as job_scripts
    lists them; 'PP' prefix, spaces and case are ignored)."""
    enable = [_norm(n) for n in (enable or [])]
    disable = [_norm(n) for n in (disable or [])]
    both = set(enable) & set(disable)
    if both:
        return {"error": "Both enabled and disabled: %s" % sorted(both)}
    if not enable and not disable:
        return {"error": "Nothing to change: give enable and/or disable."}
    want = {n: True for n in enable}
    want.update({n: False for n in disable})

    sids = []
    for j in job_ids:
        s = L.short_id(client, j)
        sids.append(s or j)

    def fn(tcp):
        _lib, rrJob = rr_modules()
        results, unresolved = [], []
        for sid in sids:
            mi, send = L.find(tcp, sid, "send")
            if mi is None or send is None:
                unresolved.append(sid)
                continue
            values = rrJob.getClass_SettingsOnly()
            flags = rrJob.getClass_SettingsOnly()
            changed, unknown = {}, set(want)
            for i in range(int(send.prePostCommandCount)):
                cmd = send.prePostCommand(i)
                key = _norm(cmd.name)
                if key not in want:
                    continue
                unknown.discard(key)
                if bool(cmd.enabled) == want[key]:
                    continue
                cmd.enabled = want[key]
                values.prePostCommand_Set(i, cmd)
                f = send.prePostCommand(i)
                f.enabled = True  # change-flag: "apply this entry"
                flags.prePostCommand_Set(i, f)
                changed[cmd.name] = want[key]
            row = {"job_id": mi.IDstr(), "changed": changed}
            if unknown:
                row["not_on_job"] = sorted(unknown)
            if changed and not tcp.jobModify([mi.ID], values, flags):
                row["error"] = "jobModify failed: " + tcp.errorMessage()
            results.append(row)
        out = {"status": "ok", "jobs": results,
               "note": "Takes effect server-side in ~5-10 s; job_scripts to re-read."}
        if unresolved:
            out["status"] = "partial"
            out["unresolved"] = unresolved
        return out

    return client.call(fn)
