"""Test doubles for the Royal Render libpyRR layer.

These tests never touch a farm. The point is the logic that sits BETWEEN the
native library and the caller: filter argument order, id resolution,
serialization, and log classification. Every real bug this server has had lived
there, not in libpyRR.
"""

import sys
import types

import pytest


# --------------------------------------------------------------- native stubs
class FakeRenderType:
    stUnset = 0


class FakeFilterIDs:
    isAll = 31
    isIdle = 1
    isRendering = 2
    isDisabled = 4
    isWaitFor = 8
    isFinished = 16


class FakeLogMessage:
    lEnable = 1
    lDisable = 2
    lReset = 3
    lClearErrormessages = 4
    lApproveMain = 5
    lDisApproveMain = 6
    lDelete = 7
    lAbort = 8
    lResetNDeleteFrames = 9
    lSetStatePostRenderScript = 10
    lSetStateFinishedScript = 11
    lClearErrormessagesEnable = 12
    lReassignDeassigned = 13
    lIgnoreWaitFor = 14
    lDisableAbort = 15


class FakeRRParams:
    rrpMaxClientsAtATime = 101
    rrpMaxCrashes = 102


class FakeRROptions:
    rroAbortLowJobs = 201


class FakeSettings:
    """Stands in for rrJob.getClass_SettingsOnly()."""

    def __init__(self):
        self.priority = 0
        self.seqStart = 0
        self.seqEnd = 0
        self.seqStep = 0
        self.division = ""
        self._params = {}
        self._options = {}

    def rrParam_Set(self, pid, value):
        self._params[pid] = value

    def rrParam(self, pid):
        return self._params.get(pid, 0)

    def rrOption_Set(self, oid, value):
        self._options[oid] = value

    def rrOption(self, oid):
        return self._options.get(oid, False)


class FakeLog:
    def __init__(self, text, what=0, machine=-1, when="2026-01-01 00:00:00",
                 f_missing=0, seq_start=0, seq_end=0):
        self.logString = text
        self.what = what
        self.whichMachine = machine
        self.when = when
        self.fMissing = f_missing
        self.seqStart = seq_start
        self.seqEnd = seq_end


class FakeError:
    def __init__(self, message, machine=0):
        self._message = message
        self.whichMachine = machine

    def errorString(self):
        return self._message


class FakeMinInfo:
    def __init__(self, jid, id_str):
        self.ID = jid
        self._id_str = id_str

    def IDstr(self):
        return self._id_str


class FakeJob:
    """A job as getJobInfo returns it."""

    def __init__(self, id_str, scene="", logs=(), errors=(), **kw):
        self._id_str = id_str
        self.sceneName = scene
        self._logs = list(logs)
        self._errors = list(errors)
        self.layer = kw.get("layer", "Main")
        self.framesTotal = kw.get("frames_total", 10)
        self.framesDone = kw.get("frames_done", 10)
        self.framesLeft = kw.get("frames_left", 0)
        self.errorCount = len(self._errors)
        self.logCount = len(self._logs)
        self.priority = kw.get("priority", 50)
        self.disabled = kw.get("disabled", False)
        self.isRendering = kw.get("is_rendering", False)
        self.clientsRenderingCount = kw.get("clients_rendering", 0)
        self.rendererName = kw.get("renderer", "SomeRenderer")
        self.companyProjectName = kw.get("project", "SomeProject")
        self.infoTotalSend = kw.get("sent", 0)
        self.infoTotalCrashed = kw.get("crashed", 0)
        self.infoTotalFailed = kw.get("failed", 0)
        self.infoTotalAborted = kw.get("aborted", 0)
        self.infoTotal_FramesReturned = kw.get("returned", 0)
        self.infoAverageFrameTime = kw.get("avg_frame", 0)
        self.infoAverageFrameTime_FramesReturned = kw.get("avg_frame_returned", 0)
        self.dateRenderStart = kw.get("render_start", "")
        self.dateFinished = kw.get("finished", "")
        self.renderApp = types.SimpleNamespace(name=kw.get("app", "SomeApp"),
                                               versionName="1.0")

    def IDstr(self):
        return self._id_str

    def statusAsString(self):
        return "Finished"

    def getLog(self, k):
        return self._logs[k]

    def getError(self, k):
        return self._errors[k]


class FakeClient:
    def __init__(self, name):
        self._name = name

    def name(self):
        return self._name


class FakeClientList:
    def __init__(self, names):
        self._clients = [FakeClient(n) for n in names]

    def count(self):
        return len(self._clients)

    def at(self, i):
        return self._clients[i]


class FakeJobList:
    def __init__(self, jobs):
        self._jobs = jobs
        self.filtered = list(jobs)

    def getMaxJobs(self):
        return len(self._jobs)

    def getMaxJobsFiltered(self):
        return len(self.filtered)

    def getJobMinInfo_filterQueue(self, i):
        j = self.filtered[i]
        return FakeMinInfo(id(j), j.IDstr())

    def getJobInfo(self, jid):
        for j in self._jobs:
            if id(j) == jid:
                return j
        return None


class FakeTcp:
    """Records every filter call so argument ORDER can be asserted.

    Argument order is not a stylistic detail here: passing a value into the
    wrong positional slot is a bug this server actually shipped, and it fails
    silently by matching nothing rather than raising.
    """

    def __init__(self, jobs=(), clients=("NodeA", "NodeB")):
        self._all = list(jobs)
        self.jobs = FakeJobList(self._all)
        self.clients = FakeClientList(clients)
        self.filter_calls = []
        self.commands = []
        self.modifies = []

    def jobList_SetFilter4(self, user, project, render_app, render_type,
                           age_hours, contains, invert, filter_id):
        self.filter_calls.append({
            "user": user, "project": project, "render_app": render_app,
            "render_type": render_type, "age_hours": age_hours,
            "contains": contains, "invert": invert, "filter_id": filter_id,
        })
        sel = self._all
        if contains:
            sel = [j for j in sel
                   if contains.strip("{} ").lower() in
                   (j.IDstr() + " " + (j.sceneName or "")).lower()]
        if project:
            sel = [j for j in sel if j.companyProjectName == project]
        self.jobs.filtered = sel

    def jobList_GetInfo(self):
        return True

    def jobList_GetBasic(self):
        return True

    def clientGetList(self):
        return True

    def errorMessage(self):
        return "fake error"

    def jobSendCommand(self, ids, cmd, flag):
        self.commands.append((list(ids), cmd, flag))
        return True

    def jobModify(self, ids, values, flags):
        self.modifies.append((list(ids), values, flags))
        return True


class FakeClientWrapper:
    """Stands in for RRClient: runs fn(tcp) without any connection."""

    def __init__(self, tcp):
        self.tcp = tcp

    def call(self, fn):
        return fn(self.tcp)


@pytest.fixture
def fake_rr(monkeypatch):
    """Patch rr_modules() so the modules under test see the stubs."""
    rrJob = types.SimpleNamespace(
        _renderType=FakeRenderType, _LogMessage=FakeLogMessage,
        _RRParams=FakeRRParams, _RROptions=FakeRROptions,
        getClass_SettingsOnly=FakeSettings,
        jID2Str=lambda x: str(x),
    )
    rrLib = types.SimpleNamespace(_filterIDs=FakeFilterIDs)

    # Stub at the source: rr_modules() reads this cache, so every module that
    # calls it - including ones added later - sees the stubs.
    from rr_mcp import rrmods
    monkeypatch.setitem(rrmods._cache, "lib", rrLib)
    monkeypatch.setitem(rrmods._cache, "job", rrJob)
    for mod in ("rr_mcp.jobs", "rr_mcp.diagnostics", "rr_mcp.clients", "rr_mcp.submit",
                "rr_mcp.lookup"):
        if mod in sys.modules:
            monkeypatch.setattr(sys.modules[mod], "rr_modules",
                                lambda: (rrLib, rrJob), raising=False)
    return rrLib, rrJob


@pytest.fixture
def make_client():
    def _make(jobs=(), clients=("NodeA", "NodeB")):
        return FakeClientWrapper(FakeTcp(jobs, clients))
    return _make
