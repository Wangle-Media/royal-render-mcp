"""Lazy, cached access to Royal Render's Python modules.

These imports only work after :class:`rr_mcp.rr_client.RRClient` has inserted
``%RR_ROOT%/SDK/External/Python`` into ``sys.path``. Importing them lazily (inside
tool calls) keeps the ~60s first-load binary sync off the import path of this package.
"""

_cache = {}


def rr_modules():
    """Return ``(rrLib, rrJob)`` - the core Royal Render modules."""
    if "lib" not in _cache:
        from rr_python_utils.load_rrlib import rrLib  # noqa: E402
        import rrJob  # noqa: E402

        _cache["lib"] = rrLib
        _cache["job"] = rrJob
    return _cache["lib"], _cache["job"]


def rr_submit_module():
    """Return the ``rrSubmitLib`` module used for job submission."""
    if "submit" not in _cache:
        from rr_python_utils.load_rrsubmit import rrSubmitLib  # noqa: E402

        _cache["submit"] = rrSubmitLib
    return _cache["submit"]
