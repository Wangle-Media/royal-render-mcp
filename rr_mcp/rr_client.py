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
    def _find_rr_root():
        """Locate the RR install.

        Prefer the ``RR_ROOT`` env var, but MCP clients frequently launch servers
        with a stripped environment, so fall back to the Windows registry where
        rrWorkstationInstaller stores the value.
        """
        root = os.environ.get("RR_ROOT")
        if root:
            return root
        if sys.platform == "win32":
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
                                os.environ["RR_ROOT"] = val  # RR modules read this too
                                return val
                    except OSError:
                        continue
            except Exception:
                pass
        return None

    @classmethod
    def _bootstrap_path(cls):
        rr_root = cls._find_rr_root()
        if not rr_root:
            raise RuntimeError(
                "RR_ROOT could not be found (env var and registry). Royal Render "
                "must be installed on this machine (rrWorkstationInstaller sets "
                "RR_ROOT), or set RR_ROOT in the MCP server 'env' config."
            )
        sdk = os.path.join(rr_root, "SDK", "External", "Python")
        if not os.path.isdir(sdk):
            raise RuntimeError(f"RR SDK python folder not found: {sdk}")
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
