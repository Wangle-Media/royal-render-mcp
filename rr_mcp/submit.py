"""New-job submission, following RR/SDK/External/Python/submit_job.py."""

import os
import tempfile
from datetime import datetime

from .rrmods import rr_modules, rr_submit_module

_SCRIPT_VERSION = "rrMCP 0.1.0"


def submit_job(
    client,
    scene_file,
    app,
    app_version="",
    renderer="",
    layer="",
    image_output="",
    seq_start=1,
    seq_end=1,
    seq_step=1,
    priority=None,
    division="",
    extra_vars=None,
    dry_run=False,
):
    """Submit a render job to Royal Render.

    :param app: RR render-app name, e.g. "Houdini", "Maya", "Nuke", "Blender",
        or "Execute" for a command-line job.
    :param dry_run: if True, export the job to an XML file and return its path
        instead of submitting (safe for testing).
    """

    def fn(tcp):
        rrLib, rrJob = rr_modules()
        rrSubmitLib = rr_submit_module()

        submitter = rrSubmitLib.Submitter()
        submitter.deleteAllJobs()

        render_app = rrJob._RenderAppBasic()
        render_app.clear()
        render_app.name = app
        if app_version:
            render_app.setVersionBoth(str(app_version))
        render_app.rendererName = renderer or ""

        job = rrSubmitLib.createEmptyJob2(scene_file, _SCRIPT_VERSION)
        job.renderApp = render_app
        if layer:
            job.layer = layer
        if image_output:
            job.imageFileName = image_output
        job.seqStart = int(seq_start)
        job.seqEnd = int(seq_end)
        job.seqStep = int(seq_step)
        if priority is not None:
            job.priority = int(priority)
        if division:
            job.division = division

        for key, value in (extra_vars or {}).items():
            job.customDataSet_Str(str(key), str(value))

        submitter.addJob(job)

        if dry_run:
            now = datetime.now()
            xml_path = os.path.join(
                tempfile.gettempdir(),
                "rrMCP_dryrun_" + now.strftime("%m%d%H%M%S") + ".xml",
            )
            rrJob.exportJobAsXml_MultiStart()
            for j in range(submitter.getJobCount()):
                rrJob.exportJobAsXml_MultiAdd(submitter.getJob(j), False)
            if not rrJob.exportJobAsXml_MultiEnd(xml_path, False, False):
                raise RuntimeError("Unable to export job as XML: " + xml_path)
            return {"status": "dry_run", "xml": xml_path}

        if not submitter.submitJobs():
            raise RuntimeError("Unable to submit jobs (submitJobs returned False).")

        ids = []
        for j in range(submitter.getJobCount()):
            ids.append(rrJob.jID2Str(submitter.jobsSendID(j)))
        return {"status": "ok", "submitted": len(ids), "job_ids": ids}

    return client.call(fn)
