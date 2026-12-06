"""Job id lookup: the ONE place that turns a caller's job id into RR records.

Every tool that takes a job id goes through here. The rules, all measured on
RR 9.1.13 (2026-12-06), not assumed:

* Ids come in two forms. The SHORT id (``QX7K``, shown as ``{QX7K }``; 5-char
  ids such as ``{-M-Sb}`` carry no pad) is derived from the submit second, so
  two jobs sent in the same second share it. The NUMERIC id
  (``1883643642639941888``) is unique. Both are accepted everywhere.
* The server's ``contains`` filter is a word match with operators: a leading
  ``-`` EXCLUDES (``-M-Sb`` matched 1298 of 1299 jobs). ``{`` + id is taken
  literally and works for every short id (``{QX7K``, ``{-M-Sb``).
* Numeric ids are not searchable at all (a numeric ``contains`` matched 0), so
  they are mapped to the short id by scanning the basic list.
* That scan must run on its OWN connection. A connection that has fetched the
  full basic list returns no jobInfo for a later filtered ``jobList_GetInfo``
  (status etc. all null). ``short_id`` therefore takes the client, not a tcp.
"""

from .rrmods import rr_modules
from .enums import filter_map

NUMERIC_MIN_LEN = 10


def core(job_id):
    """``'{QX7K }'`` / ``' QX7K'`` -> ``'QX7K'``."""
    return str(job_id or "").strip("{} ")


def is_numeric(job_id):
    c = core(job_id)
    return c.isdigit() and len(c) >= NUMERIC_MIN_LEN


def set_filter(tcp, user="", project="", contains="", status="all", render_app=""):
    """Apply the server-side job filter.

    jobList_SetFilter4's real signature is
    ``(user, project, renderApp, rendertype, ageHours, contains, invert, filter)``
    - an earlier version passed ``project`` into the renderApp slot, so project
    filtering silently matched nothing. ``user`` and ``project`` are EXACT
    matches (RR-side); ``contains`` is a substring word match over the scene and
    id, with include/exclude words like ``'shot34 beauty -background'``.
    """
    rrLib, rrJob = rr_modules()
    fid = filter_map(rrLib).get(status, rrLib._filterIDs.isAll)
    tcp.jobList_SetFilter4(
        user or "", project or "", render_app or "", rrJob._renderType.stUnset, 0,
        contains or "", False, fid,
    )


def filter_token(job_id):
    """``contains`` token that finds a SHORT id literally (see module doc)."""
    return "{" + core(job_id)


def matches(mi, wanted):
    """Does minInfo ``mi`` belong to the id ``wanted`` (short or numeric)?"""
    if mi is None or not wanted:
        return False
    if is_numeric(wanted):
        try:
            return int(mi.ID) == int(core(wanted))
        except Exception:
            return False
    try:
        idstr = mi.IDstr()
    except Exception:
        return False
    return bool(idstr) and core(idstr) == core(wanted)


def id_matches(idstr, wanted):
    """String-only form of :func:`matches` for short ids."""
    if not idstr or not wanted:
        return False
    return str(idstr) == str(wanted) or core(idstr) == core(wanted)


def _scan_numeric(tcp, job_id):
    want = int(core(job_id))
    set_filter(tcp)
    if tcp.jobList_GetBasic():
        jobs = tcp.jobs
        for i in range(jobs.getMaxJobsFiltered()):
            mi = jobs.getJobMinInfo_filterQueue(i)
            if mi.ID == want:
                return mi.IDstr()
    return None


def short_id(client, job_id):
    """Short id for any id form, or None if a numeric id is not on the queue.

    Runs the numeric scan on its own connection (see module doc), so call it
    BEFORE ``client.call`` of the real query, never inside it.
    """
    if is_numeric(job_id):
        return client.call(lambda tcp: _scan_numeric(tcp, job_id))
    return job_id


_FETCH = {
    "basic": ("jobList_GetBasic", None),
    "info": ("jobList_GetInfo", "getJobInfo"),
    "send": ("jobList_GetSend", "getJobSend"),
}


def find(tcp, job_id, fetch="info"):
    """``(mi, record)`` for a SHORT id on this connection, or ``(None, None)``.

    ``fetch`` picks how much the server sends: basic (minInfo only), info
    (status/frames/paths) or send (submit-time settings such as assignment).
    ``record`` is None for basic, and can be None for info/send when the server
    did not serve it (old/finished jobs) - callers must say so, not emit nulls.
    """
    getter, accessor = _FETCH[fetch]
    set_filter(tcp, contains=filter_token(job_id))
    if not getattr(tcp, getter)():
        raise RuntimeError("%s failed: %s" % (getter, tcp.errorMessage()))
    jobs = tcp.jobs
    for i in range(jobs.getMaxJobsFiltered()):
        mi = jobs.getJobMinInfo_filterQueue(i)
        if matches(mi, job_id):
            rec = getattr(jobs, accessor)(mi.ID) if accessor else None
            return mi, rec
    return None, None


def resolve_many(tcp, id_strs):
    """Map ids (short or numeric) to numeric ids for job commands.

    Returns ``(numeric, resolved, unresolved)``. Basic-list only, so numeric ids
    can be matched on this same connection. Callers must surface
    ``unresolved``: acting on the subset that resolved while staying silent
    about the rest turns a typo into a command applied to fewer jobs than asked.
    """
    numeric, resolved, unresolved = [], [], []
    for s in id_strs:
        found = False
        set_filter(tcp, contains="" if is_numeric(s) else filter_token(s))
        if tcp.jobList_GetBasic():
            jobs = tcp.jobs
            for i in range(jobs.getMaxJobsFiltered()):
                mi = jobs.getJobMinInfo_filterQueue(i)
                if matches(mi, s) and mi.ID not in numeric:
                    numeric.append(mi.ID)
                    resolved.append(mi.IDstr())
                    found = True
        if not found:
            unresolved.append(s)
    return numeric, resolved, unresolved
