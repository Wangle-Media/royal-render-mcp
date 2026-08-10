"""Thread-serialized connection wrapper around Royal Render's ``libpyRR``.

Design constraints (learned from the RR SDK):

* ``libpyRR`` is a native, single-threaded module. Every RR call is funnelled through
  a single process-wide lock so we never touch the library concurrently.
* The ``tcp`` object does not hold an open socket; each command reconnects internally.
  We cache one ``tcp`` per process and drop it on error so the next call reconnects.
* RR modules can only be imported once ``%RR_ROOT%/SDK/External/Python`` is on
  ``sys.path`` — we do that in ``__init__``.
"""

import contextlib
import os
import sys
import threading


class RRClient:
    def __init__(self):
        self._tcp = None
        self._lock = threading.RLock()
        self._user = os.environ.get("RR_USER") or None
        self._password = os.environ.get("RR_PASSWORD") or None
        self._bootstrap_path()

    @staticmethod
    def _sdk_dir(root):
        return os.path.join(root, "SDK", "External", "Python")

    @classmethod
    def _usable(cls, root):
        """A root is only good if the SDK actually sits under it."""
        return bool(root) and os.path.isdir(cls._sdk_dir(root))

    @staticmethod
    def _repair_unc(root):
        r"""Restore a UNC prefix eaten by JSON escaping.

        MCP servers are configured in JSON, where a backslash is an escape
        character, so a UNC root needs FOUR backslashes in the file to survive
        decoding as two. Written with the two it visually "should" have, it
        decodes to ``\host\share`` -- a path Windows cannot resolve, and every
        tool on the server fails with a confusing "SDK python folder not found"
        naming a path that looks almost right.

        That is not a hypothetical: this studio's config carried
        ``"\\192.168.53.6\\dropbox\\..."`` and broke every RR tool.
        """
        if root and root[:1] == "\\" and root[:2] != "\\\\":
            return "\\" + root
        return root

    @staticmethod
    def _registry_rr_root():
        if sys.platform != "win32":
            return None
        try:
            import winreg

            targets = [
                (winreg.HKEY_CURRENT_USER, r"Environment"),
                (
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
                ),
            ]
            for hive, path in targets:
                try:
                    with winreg.OpenKey(hive, path) as key:
                        val, _ = winreg.QueryValueEx(key, "RR_ROOT")
                        if val:
                            return val
                except OSError:
                    continue
        except Exception:
            pass
        return None

    @classmethod
    def _find_rr_root(cls):
        """Locate the RR install, preferring a root that actually WORKS.

        Order: the ``RR_ROOT`` env var, that value with a repaired UNC prefix,
        then the Windows registry (where rrWorkstationInstaller stores it) and
        its repaired form -- MCP clients frequently launch servers with a
        stripped environment. Each candidate is checked against the SDK folder
        rather than trusted, so a mis-escaped env var no longer shadows a
        perfectly good registry entry.
        """
        env = os.environ.get("RR_ROOT")
        reg = cls._registry_rr_root()
        tried, seen = [], set()
        for cand in (env, cls._repair_unc(env), reg, cls._repair_unc(reg)):
            if cand and cand not in seen:
                seen.add(cand)
                tried.append(cand)
        for cand in tried:
            if cls._usable(cand):
                # RR's own modules and jobs.py read this env var directly, so the
                # repaired value has to be written back, not just returned.
                os.environ["RR_ROOT"] = cand
                return cand
        return None if not tried else tried[0]

    @classmethod
    def _bootstrap_path(cls):
        rr_root = cls._find_rr_root()
        if not rr_root:
            raise RuntimeError(
                "RR_ROOT could not be found (env var and registry). Royal Render "
                "must be installed on this machine (rrWorkstationInstaller sets "
                "RR_ROOT), or set RR_ROOT in the MCP server 'env' config."
            )
        sdk = cls._sdk_dir(rr_root)
        if not os.path.isdir(sdk):
            hint = ""
            if rr_root[:1] == "\\" and rr_root[:2] != "\\\\":
                hint = (
                    "\nRR_ROOT starts with a single backslash, so the UNC prefix "
                    "was probably lost to JSON escaping. A UNC path needs FOUR "
                    "backslashes in the MCP config: "
                    r'"RR_ROOT": "\\\\server\\share\\RR"'
                )
            raise RuntimeError(f"RR SDK python folder not found: {sdk}{hint}")
        if sdk not in sys.path:
            sys.path.insert(0, sdk)

    def _connect(self):
        import rr_python_utils.connection as rr_connect

        tcp = rr_connect.server_connect(self._user, self._password)
        if not tcp:
            raise RuntimeError("Failed to connect to rrServer (server_connect returned None).")
        # Required so job/path data and OS path conversion work correctly.
        tcp.configGetGlobal()
        return tcp

    def _ensure(self):
        if self._tcp is None:
            self._tcp = self._connect()
        return self._tcp

    def call(self, fn):
        """Run ``fn(tcp)`` under the global RR lock.

        On any exception the cached connection is dropped so the next call
        reconnects cleanly. The exception is re-raised rather than silently
        retried, to avoid double-executing mutating commands.

        libpyRR prints diagnostic chatter to stdout, which on a stdio MCP server
        is the JSON-RPC channel. We redirect stdout to stderr for the duration of
        every RR call so the protocol stream is never corrupted. (The MCP stdio
        transport captured the real stdout at startup, so this does not affect it.)
        """
        with self._lock:
            with contextlib.redirect_stdout(sys.stderr):
                tcp = self._ensure()
                try:
                    return fn(tcp)
                except Exception:
                    self._tcp = None
                    raise


# Process-wide singleton. Constructed on first import of the server module.
_client = None
_client_lock = threading.Lock()


def get_client():
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = RRClient()
    return _client
