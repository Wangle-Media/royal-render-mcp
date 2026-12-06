"""Render-node (client) query and control logic."""

from .enums import DESTRUCTIVE_CLIENT, client_command_map
from .rrmods import rr_modules
from .serialize import client_info


def list_clients(client, include_threads=True):
    def fn(tcp):
        rrLib, rrJob = rr_modules()
        if not tcp.clientGetList():
            raise RuntimeError("clientGetList failed: " + tcp.errorMessage())
        clients = tcp.clients
        n = clients.count()
        out = [client_info(clients.at(i), rrJob, include_threads) for i in range(n)]
        return {"count": n, "clients": out}

    return client.call(fn)


def farm_status(client):
    """Aggregate one-glance summary of the farm."""
    data = list_clients(client, include_threads=True)
    clients = data["clients"]
    rendering = sum(
        1
        for c in clients
        for t in c.get("threads", [])
        if t.get("is_rendering")
    )
    online = sum(1 for c in clients if c.get("enabled"))
    total_cores = sum(int(c.get("cores") or 0) for c in clients)
    avg_cpu = (
        round(sum(float(c.get("cpu_usage") or 0) for c in clients) / len(clients), 1)
        if clients
        else 0
    )
    return {
        "clients_total": data["count"],
        "clients_enabled": online,
        "threads_rendering": rendering,
        "total_cores": total_cores,
        "avg_cpu_usage": avg_cpu,
        # One line per node. The full per-thread dump is list_clients' job;
        # a "one-glance" summary that repeats it just bloats every status check.
        "clients": [
            {
                "name": c.get("name"),
                "enabled": c.get("enabled"),
                "rendering": sum(1 for t in c.get("threads", []) if t.get("is_rendering")),
                "rendering_jobs": sorted({t.get("job_id") for t in c.get("threads", [])
                                          if t.get("is_rendering") and t.get("job_id")}),
                "cpu_usage": c.get("cpu_usage"),
                "gpu_usage": c.get("gpu_usage"),
            }
            for c in clients
        ],
    }


def _resolve_client_indices(tcp, names):
    """Map client names to their position index in the current client list.

    Case-insensitive: node names are usually capitalised in the farm's own
    listing but typed lowercase by people. Returns ``(idx, resolved,
    unresolved)``; callers surface ``unresolved`` rather than silently acting on
    the subset that matched.
    """
    wanted = {str(n).casefold(): str(n) for n in names}
    idx, resolved = [], []
    clients = tcp.clients
    for i in range(clients.count()):
        c = clients.at(i)
        try:
            cname = c.name()
        except Exception:
            continue
        if cname.casefold() in wanted:
            idx.append(i)
            resolved.append(cname)
            wanted.pop(cname.casefold())
    return idx, resolved, list(wanted.values())


def client_command(client, client_names, action, confirm=False, verify_s=90):
    """Send a client command. enable/disable are then CONFIRMED by polling.

    Measured 2026-12-06 on an idle node: the server answers ok at once, but the
    node shows the new state only when it next checks in - disable after
    ~38-45 s, enable after ~10-30 s. Reading state straight after the ok made a
    working disable look like a no-op. ``verify_s`` (0 = don't wait) polls on
    fresh connections, releasing the RR lock between reads.
    """
    res = _client_command(client, client_names, action, confirm)
    want = {"enable": True, "disable": False}.get(action.lower())
    if want is None or not verify_s or res.get("status") not in ("ok", "partial"):
        return res
    import time
    t0 = time.time()
    pending = set(res.get("affected", []))
    while pending and time.time() - t0 < verify_s:
        time.sleep(5)
        for c in list_clients(client, include_threads=False)["clients"]:
            if c["name"] in pending and bool(c["enabled"]) == want:
                pending.discard(c["name"])
    res["confirmed"] = sorted(set(res.get("affected", [])) - pending)
    res["confirmed_after_s"] = round(time.time() - t0)
    if pending:
        res["not_confirmed"] = sorted(pending)
        res["note"] = ("Server accepted the command but these nodes did not show "
                       "the new state within %d s (node offline or not polling)."
                       % verify_s)
    return res


def _client_command(client, client_names, action, confirm=False):
    action = action.lower()

    def fn(tcp):
        rrLib, rrJob = rr_modules()
        cmds = client_command_map(rrLib)
        if action not in cmds:
            return {"error": f"Unknown action {action!r}. Valid: {sorted(cmds)}"}

        if not tcp.clientGetList():
            raise RuntimeError("clientGetList failed: " + tcp.errorMessage())
        idx, resolved, unresolved = _resolve_client_indices(tcp, set(client_names))
        if not idx:
            return {"error": f"None of the given clients were found: {client_names}"}

        if action in DESTRUCTIVE_CLIENT and not confirm:
            out = {
                "status": "preview_only",
                "action": action,
                "would_affect": resolved,
                "note": "Disruptive action. Re-call with confirm=true to execute.",
            }
            if unresolved:
                out["unresolved"] = unresolved
            return out

        if not tcp.clientSendCommand(idx, cmds[action], ""):
            raise RuntimeError("clientSendCommand failed: " + tcp.errorMessage())
        out = {"status": "ok", "action": action, "affected": resolved}
        if unresolved:
            out["status"] = "partial"
            out["unresolved"] = unresolved
            out["note"] = "Some client names were not found; the action was NOT applied to those."
        return out

    return client.call(fn)


# Client assignment is a SUBMIT-TIME property, not a modifiable one.
#
# Verified against libpyRR 9.1.13: only the submitter job class carries
# clientAssigned/clientAssigned_Set. The settings object that jobModify accepts
# has no assignment field at all, so there is no supported way to re-point an
# ALREADY-QUEUED job at different nodes through this API. Rather than ship a
# function that appears to work and silently changes nothing, assignment is
# exposed where it can actually be set (submit_job / submit_jobs, via
# assigned_clients) and read back here for any job.


def job_assignment(client, job_id):
    """Read back which nodes a job is actually allowed to run on."""
    from . import lookup as L
    sid = L.short_id(client, job_id)
    if not sid:
        return {"error": "No job found with id %r" % job_id}

    def fn(tcp):
        if not tcp.clientGetList():
            raise RuntimeError("clientGetList failed: " + tcp.errorMessage())
        order = []
        for i in range(tcp.clients.count()):
            try:
                order.append(str(tcp.clients.at(i).name()))
            except Exception:
                order.append("")
        mi, send = L.find(tcp, sid, "send")
        if mi is not None:
            if send is None:
                return {"error": "Job found but its settings were not readable; "
                                 "retry (the server serves these lazily)."}
            allowed, denied = [], []
            for idx, name in enumerate(order):
                if not name:
                    continue
                try:
                    (allowed if send.clientAssigned(idx) else denied).append(name)
                except Exception:
                    pass
            return {"job_id": mi.IDstr(), "allowed": allowed, "denied": denied,
                    "restricted": bool(denied)}
        return {"error": "No job found with id %r" % job_id}

    return client.call(fn)
