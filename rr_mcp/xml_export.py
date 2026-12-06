"""Export job specs to an RR job XML in a SEPARATE process.

Run as ``python -m rr_mcp.xml_export <specs.json> <out.xml>``.

Why a child process: the XML exporter only exists once ``libpyRR<ver>_submit``
is loaded, and loading that library into the server process breaks every later
``tcp.jobModify`` call with a boost-python "did not match C++ signature" error
(reproduced 2026-12-06: the same no-op priority change succeeded, then failed
right after ``rr_submit_module()``). The submit build registers its own
``rrJ::_SettingsOnly``/``_JobSubmitter`` converters, and the core library's
objects stop matching. Keeping the submit library out of the long-lived server
process fixes set_job_settings, and the export itself runs in a process where
only the submit build's classes matter.
"""

import json
import sys


def main(argv):
    if len(argv) != 3:
        print("usage: python -m rr_mcp.xml_export <specs.json> <out.xml>", file=sys.stderr)
        return 2
    specs_path, xml_path = argv[1], argv[2]
    with open(specs_path, "r", encoding="utf-8") as f:
        specs = json.load(f)

    from .rr_client import RRClient

    RRClient._bootstrap_path()
    from .rrmods import rr_modules, rr_submit_module
    from .submit import _build_job

    # libpyRR prints diagnostics on stdout; keep stdout for our one result line.
    real_stdout = sys.stdout
    sys.stdout = sys.stderr
    try:
        _rrLib, rrJob = rr_modules()
        rr_submit_module()
        built = [_build_job(rrJob, sp) for sp in specs]
        rrJob.exportJobAsXml_MultiStart()
        for job in built:
            rrJob.exportJobAsXml_MultiAdd(job, False)
        ok = rrJob.exportJobAsXml_MultiEnd(xml_path, False, False)
    finally:
        sys.stdout = real_stdout
    if not ok:
        print("EXPORT_FAILED " + xml_path)
        return 1
    print("EXPORTED %d %s" % (len(built), xml_path))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
