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
        "clients": clients,
    }


def _resolve_client_indices(tcp, names):
    """Map client names to their position index in the current client list."""
    idx, resolved = [], []
    clients = tcp.clients
    for i in range(clients.count()):
        c = clients.at(i)
        try:
            cname = c.name()
        except Exception:
            continue
        if cname in names:
            idx.append(i)
            resolved.append(cname)
    return idx, resolved


def client_command(client, client_names, action, confirm=False):
    action = action.lower()

    def fn(tcp):
        rrLib, rrJob = rr_modules()
        cmds = client_command_map(rrLib)
        if action not in cmds:
            return {"error": f"Unknown action {action!r}. Valid: {sorted(cmds)}"}

        if not tcp.clientGetList():
            raise RuntimeError("clientGetList failed: " + tcp.errorMessage())
        idx, resolved = _resolve_client_indices(tcp, set(client_names))
        if not idx:
            return {"error": f"None of the given clients were found: {client_names}"}

        if action in DESTRUCTIVE_CLIENT and not confirm:
            return {
                "status": "preview_only",
                "action": action,
                "would_affect": resolved,
                "note": "Disruptive action. Re-call with confirm=true to execute.",
            }

        if not tcp.clientSendCommand(idx, cmds[action], ""):
            raise RuntimeError("clientSendCommand failed: " + tcp.errorMessage())
        return {"status": "ok", "action": action, "affected": resolved}

    return client.call(fn)
