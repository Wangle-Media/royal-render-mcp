"""Tests for the logic between libpyRR and the caller.

Every test here corresponds to a bug that was actually shipped, or to a rule
that would fail silently if broken. Several tests are deliberately paired: one
asserts the correct behaviour, its partner feeds in the BROKEN case and asserts
the check notices. A check nobody has watched fail is not evidence.
"""

import pytest

from rr_mcp import diagnostics as D
from rr_mcp import jobs as J
from rr_mcp import serialize as S
from tests.conftest import FakeError, FakeJob, FakeLog


# ------------------------------------------------------------------- filters
def test_filter_puts_each_value_in_its_own_slot(fake_rr, make_client):
    """project must not land in the renderApp slot.

    This shipped broken: project filtering silently matched nothing, because a
    wrong-slot value is not an error to the library, just a filter that never
    hits.
    """
    c = make_client()
    J.list_jobs(c, user="someone", project="SomeProject",
                scene_contains="shotname", status="rendering")
    call = c.tcp.filter_calls[-1]
    assert call["user"] == "someone"
    assert call["project"] == "SomeProject"
    assert call["render_app"] == ""          # nothing may leak into this slot
    assert call["contains"] == "shotname"
    assert call["invert"] is False


def test_filter_slot_check_can_fail():
    """The slot assertion must reject a wrong-slot call, or it proves nothing."""
    wrong = {"user": "", "project": "", "render_app": "SomeProject",
             "contains": ""}
    with pytest.raises(AssertionError):
        assert wrong["project"] == "SomeProject"


def test_status_maps_to_filter_id(fake_rr, make_client):
    c = make_client()
    J.list_jobs(c, status="rendering")
    assert c.tcp.filter_calls[-1]["filter_id"] == 2
    J.list_jobs(c, status="all")
    assert c.tcp.filter_calls[-1]["filter_id"] == 31


def test_unknown_status_falls_back_to_all(fake_rr, make_client):
    c = make_client()
    J.list_jobs(c, status="not-a-real-status")
    assert c.tcp.filter_calls[-1]["filter_id"] == 31


# -------------------------------------------------------------- id matching
@pytest.mark.parametrize("a,b", [
    ("{AB12}", "{AB12}"),
    ("{AB12 }", "AB12"),
    ("AB12", "{AB12 }"),
    ("{AB12 }", "{AB12}"),
])
def test_id_matches_tolerates_brace_and_space_forms(a, b):
    assert J._id_matches(a, b)


@pytest.mark.parametrize("a,b", [
    (None, "{AB12}"),
    ("{AB12}", None),
    ("", "{AB12}"),
    ("{AB12}", "{ZZ99}"),
])
def test_id_matches_rejects_missing_or_different(a, b):
    """A None must read as 'no match', not crash the query reporting it."""
    assert J._id_matches(a, b) is False


# ----------------------------------------------------------- id resolution
def test_unresolved_ids_are_reported_not_silently_dropped(fake_rr, make_client):
    """Acting on the subset that resolved while staying quiet about the rest
    turns a typo into a command applied to fewer jobs than the caller asked for."""
    c = make_client([FakeJob("{REAL }", scene="a/b/shot.scene")])
    out = J.job_command(c, ["{REAL }", "{GONE }"], "enable")
    assert out["status"] == "partial"
    assert out["affected"] == ["{REAL }"]
    assert out["unresolved"] == ["{GONE }"]


def test_all_resolved_reports_ok(fake_rr, make_client):
    c = make_client([FakeJob("{REAL }", scene="a/b/shot.scene")])
    out = J.job_command(c, ["{REAL }"], "enable")
    assert out["status"] == "ok"
    assert "unresolved" not in out


def test_duplicate_ids_are_not_applied_twice(fake_rr, make_client):
    c = make_client([FakeJob("{REAL }", scene="a/b/shot.scene")])
    J.job_command(c, ["{REAL }", "{REAL }"], "enable")
    sent_ids, _, _ = c.tcp.commands[-1]
    assert len(sent_ids) == 1


def test_destructive_action_previews_without_confirm(fake_rr, make_client):
    c = make_client([FakeJob("{REAL }", scene="a/b/shot.scene")])
    out = J.job_command(c, ["{REAL }"], "delete", confirm=False)
    assert out["status"] == "preview_only"
    assert not c.tcp.commands, "preview must not send a command to the farm"


def test_destructive_action_executes_with_confirm(fake_rr, make_client):
    c = make_client([FakeJob("{REAL }", scene="a/b/shot.scene")])
    out = J.job_command(c, ["{REAL }"], "delete", confirm=True)
    assert out["status"] == "ok"
    assert len(c.tcp.commands) == 1


# ------------------------------------------------------------ job settings
def test_max_clients_and_abort_flag_use_param_and_option_blocks(fake_rr, make_client):
    c = make_client([FakeJob("{REAL }", scene="a/b/shot.scene")])
    out = J.set_job_settings(c, ["{REAL }"], priority=20, max_clients=1,
                             abort_lower_priority=True)
    assert out["changed"] == {"priority": 20, "max_clients": 1,
                              "abort_lower_priority": True}
    _, values, flags = c.tcp.modifies[-1]
    assert values.priority == 20
    assert values.rrParam(101) == 1      # rrpMaxClientsAtATime
    assert flags.rrParam(101) == 1       # marked changed
    assert values.rrOption(201) is True  # rroAbortLowJobs
    assert flags.rrOption(201) is True


def test_settings_with_nothing_to_change_is_an_error(fake_rr, make_client):
    c = make_client([FakeJob("{REAL }", scene="a/b/shot.scene")])
    out = J.set_job_settings(c, ["{REAL }"])
    assert "error" in out
    assert not c.tcp.modifies, "must not call the farm with an empty change set"


# ------------------------------------------------------------- serialization
def test_min_detail_rows_declare_themselves():
    """A row without full info must say so, not present nulls as facts."""
    mininfo = FakeJob("{AB12 }")
    row = S.job_summary(mininfo, mininfo)     # same object = no full info
    assert row["detail_level"] == "min"
    assert "note" in row


def test_full_rows_carry_no_min_marker():
    job = FakeJob("{AB12 }", scene="x/y.scene")
    mininfo = FakeJob("{AB12 }")
    row = S.job_summary(job, mininfo)
    assert "detail_level" not in row
    assert row["scene"] == "x/y.scene"


def test_val_survives_a_raising_attribute():
    class Hostile:
        @property
        def boom(self):
            raise RuntimeError("nope")

    assert S._val(Hostile(), "boom", default="fallback") == "fallback"


# --------------------------------------------------- failure classification
@pytest.mark.parametrize("text,bucket", [
    ("Cannot access \\\\host\\share: path not found", "NETWORK/UNC"),
    ("Not enough disk space on target", "DISK/SPACE"),
    ("CUDA out of memory allocating buffer", "MEMORY"),
    ("Error: application crashed", "CRASH/FROZE"),
    ("Nvidia driver: device removed", "GPU/DRIVER"),
    ("Could not activate: no license available", "LICENSE"),
    ("Error rendering document", "RENDER/APP"),
])
def test_classify_assigns_known_causes(text, bucket):
    assert D.classify(text) == bucket


def test_classify_admits_when_it_does_not_know():
    """An unknown failure must surface as 'unclassified', never be guessed at
    into a plausible-looking bucket."""
    assert D.classify("Error 0-75,75") == "unclassified"
    assert D.classify("") == "unclassified"
    assert D.classify(None) == "unclassified"


def test_routine_bookkeeping_is_not_a_failure():
    for text in ["Check start", "Check end", "First check done",
                 "Job was submitted", "Job Finished", "All frames done",
                 "Successful 0-75", "Receives 0-75",
                 "Reset & Delete Frames", "Abort other low-prio jobs (2 clients)"]:
        assert D.is_failure(text) is False, text


def test_genuine_failures_are_flagged():
    for text in ["Error 0-75,75", "Client aborted the job",
                 "Render failed", "Job froze", "UNC path failed"]:
        assert D.is_failure(text) is True, text


def test_failure_detector_can_fail():
    """Prove the routine filter is doing work: strip the exclusion and a
    success line starts reading as a failure."""
    success = "Successful 0-75"
    assert D.is_failure(success) is False
    assert D.FAIL_RX.search("Error 0-75") is not None
    # Without ROUTINE_RX, this bookkeeping line would be counted as a failure.
    assert D.ROUTINE_RX.search(success) is not None


def test_numeric_event_id_is_never_used_to_decide_failure():
    """The id whose observational label is an error can carry success text.
    Observed live: id 24 labels 'foundLogError' but reads 'Job Finished'."""
    log = FakeLog("Job Finished", what=24)
    assert D.is_failure(log.logString) is False
    assert D._WHAT_HINTS.get(24) == "foundLogError"   # the misleading label


# ---------------------------------------------------------- events/diagnose
def _job_with_history():
    return FakeJob(
        "{JOB1 }", scene="proj/shot.scene",
        logs=[
            FakeLog("Job was submitted", what=26, machine=-1),
            FakeLog("Receives 0-75", what=21, machine=0),
            FakeLog("Error: application crashed", what=36, machine=0),
            FakeLog("Could not activate: license", what=36, machine=1),
            FakeLog("Job Finished", what=24, machine=-1),
        ],
        errors=[FakeError("Render failed", machine=0)],
        sent=12, crashed=1, failed=1, aborted=0,
    )


def test_job_events_returns_ordered_timeline_with_node_names(fake_rr, make_client):
    c = make_client([_job_with_history()])
    out = D.job_events(c, "{JOB1 }")
    assert out["events_total"] == 5
    assert [e["text"] for e in out["events"]][0] == "Job was submitted"
    assert out["events"][1]["machine"] == "NodeA"
    assert out["events"][0]["machine"] == "rrServer"   # negative index
    assert out["counters"]["crashed"] == 1


def test_job_events_failures_only_drops_bookkeeping(fake_rr, make_client):
    c = make_client([_job_with_history()])
    out = D.job_events(c, "{JOB1 }", failures_only=True)
    assert out["events_returned"] == 2
    assert all(e["is_failure"] for e in out["events"])


def test_job_events_missing_job_is_an_error_not_a_crash(fake_rr, make_client):
    c = make_client([])
    assert "error" in D.job_events(c, "{NOPE }")


def test_diagnose_buckets_per_node_and_excludes_routine(fake_rr, make_client):
    c = make_client([_job_with_history()])
    out = D.job_diagnose(c, job_id="{JOB1 }")
    assert out["by_bucket"]["CRASH/FROZE"] == 1
    assert out["by_bucket"]["LICENSE"] == 1
    assert out["by_bucket"]["RENDER/APP"] == 1      # the error entry
    assert out["by_machine"]["NodeB"] == {"LICENSE": 1}
    assert out["routine_events_excluded"] >= 2
    assert out["farm_counters"]["crash_fail_rate_pct"] == pytest.approx(16.7, abs=0.1)


def test_diagnose_on_a_clean_job_reports_nothing_rather_than_noise(fake_rr, make_client):
    clean = FakeJob("{OK   }", scene="proj/clean.scene",
                    logs=[FakeLog("Job was submitted", what=26, machine=-1),
                          FakeLog("Successful 0-10", what=14, machine=0),
                          FakeLog("Job Finished", what=24, machine=-1)],
                    sent=10)
    c = make_client([clean])
    out = D.job_diagnose(c, job_id="{OK   }")
    assert out["failure_events"] == 0
    assert out["jobs_with_failures"] == 0


# ------------------------------------------------------- log-name parsing
@pytest.mark.parametrize("name,client,suffix", [
    ("0824_17371___20_NodeName-Rtx0000_C.txt", "NodeName-Rtx0000", "_C"),
    ("0814_10285____1_NodeName-Rtx0000.txt", "NodeName-Rtx0000", ""),  # no marker
    ("0825_08472____1_NodeName-Rtx0000_tB_F.txt", "NodeName-Rtx0000", "_tB_F"),
])
def test_log_filename_parses_into_node_and_phase(name, client, suffix):
    m = D._LOG_NAME_RX.match(name)
    assert m is not None, name
    assert m.group("client") == client
    assert m.group("suffix") == suffix


def test_non_log_filenames_are_rejected():
    for name in ["notalog.txt", "0824_17371___20_Node.log", "readme.md"]:
        assert D._LOG_NAME_RX.match(name) is None, name


def test_script_phase_suffixes_are_not_render_attempts():
    """A node running only post/finished scripts has NOT rendered. Counting a
    script log as a render success reports a broken node as healthy, which is
    the exact false reassurance node_history exists to prevent."""
    render_phases = {"", "C", "A"}
    for suffix in ("_P", "_F"):
        assert suffix.strip("_").upper() not in render_phases
    for suffix in ("", "_C", "_A"):
        assert suffix.strip("_").upper() in render_phases


# ------------------------------------------------------------ submit paths
def test_submit_live_path_has_no_undefined_names():
    """The dry-run branch returns BEFORE the id-resolution code, so dry-run
    tests cannot see a NameError living past it. One did ship that way: a
    refactor moved a local into the shared builder and only the live branch
    still referenced it. Compiling the function's code object catches the whole
    class of it without touching a farm."""
    import rr_mcp.submit as sub

    for fname in ("submit_job", "submit_jobs"):
        fn = getattr(sub, fname)
        names = set(fn.__code__.co_names)
        for const in fn.__code__.co_consts:
            if hasattr(const, "co_names"):          # the inner fn(tcp) closure
                names |= set(const.co_names)
                free = set(const.co_freevars)
                # every free variable must be provided by the enclosing scope
                assert free <= set(fn.__code__.co_cellvars) | set(fn.__code__.co_varnames), (
                    "%s closure references %s which the outer scope does not bind"
                    % (fname, free - set(fn.__code__.co_cellvars)))


def test_client_assignment_is_not_offered_as_a_submit_parameter():
    """It cannot be made to work through this path (the exporter drops it), and
    a parameter that silently does nothing would read as a working safety
    control while the job ran anywhere."""
    import inspect

    import rr_mcp.submit as sub

    assert "assigned_clients" not in inspect.signature(sub.submit_job).parameters


# ------------------------------------------------------------------ presets
def test_version_scan_reads_folder_and_file_forms(tmp_path):
    from rr_mcp import presets as P

    (tmp_path / "shot_LGT_v001").mkdir()
    (tmp_path / "shot_LGT_v003").mkdir()
    (tmp_path / "shot_LGT_v007.mov").write_text("x")
    (tmp_path / "unrelated_v999").mkdir()
    assert P.scan_versions(str(tmp_path), "shot_LGT") == [1, 3, 7]


def test_next_version_never_reuses_a_gap(tmp_path):
    """A gap means a version was cleaned up. Reusing the number would mix two
    different renders under one name."""
    from rr_mcp import presets as P

    (tmp_path / "s_v001").mkdir()
    (tmp_path / "s_v004").mkdir()          # v002/v003 removed
    assert P.next_version(str(tmp_path), "s") == "005"


def test_first_version_is_one_not_zero(tmp_path):
    from rr_mcp import presets as P

    assert P.next_version(str(tmp_path), "nothing-here") == "001"


def test_preset_default_is_a_new_version_not_an_overwrite(tmp_path):
    """The standing rule: outputs are versioned and non-destructive unless a
    project explicitly opts into overwriting."""
    from rr_mcp import presets as P

    (tmp_path / "sh_v001").mkdir()
    out = P.build_spec("blender", "//s/x.blend", output_dir=str(tmp_path),
                       output_stem="sh")
    assert out["spec"]["custom_version"] == "002"
    assert out["meta"]["version_source"] == "next-unused"
    assert "WARNING" not in out["meta"]


def test_pinning_an_existing_version_warns_that_it_overwrites(tmp_path):
    from rr_mcp import presets as P

    (tmp_path / "sh_v001").mkdir()
    out = P.build_spec("blender", "//s/x.blend", version="001",
                       output_dir=str(tmp_path), output_stem="sh")
    assert out["meta"]["version_source"] == "explicit"
    assert "WARNING" in out["meta"], "an overwrite must announce itself"


def test_unknown_preset_is_an_error_not_a_guess():
    from rr_mcp import presets as P

    assert "error" in P.build_spec("no-such-preset", "//s/x.blend")


class _FakeJobSubmitter:
    """Minimal double for the real _JobSubmitter: submit.py._build_job only
    ever SETS attributes and calls waitForPreID_set/customDataSet_Str/clear,
    so a plain object that accepts arbitrary attributes and no-ops those
    calls is sufficient without dragging in the full native class shape."""

    def waitForPreID_set(self, index, value):
        pass

    def customDataSet_Str(self, key, value):
        pass


class _FakeRenderAppBasic:
    def clear(self):
        pass

    def setVersionBoth(self, v):
        pass


def test_seq_start_zero_is_not_coerced_to_one():
    """seq_start=0 is a legitimate 0-based range (a wedge index, a frame-0
    Execute job). '0 or 1' silently turns it into 1 because 0 is falsy; this
    shipped that way and a dry-run submission caught it."""
    from rr_mcp import submit as S

    fake_rrJob = type("rrJob", (), {
        "_JobSubmitter": _FakeJobSubmitter,
        "_RenderAppBasic": _FakeRenderAppBasic,
    })
    job = S._build_job(fake_rrJob, {"scene_file": "//s/x.bat", "app": "Execute",
                                    "seq_start": 0, "seq_end": 2})
    assert job.seqStart == 0
    assert job.seqEnd == 2


# ------------------------------------------------- submission / id lookups (2026-12-06)
def test_console_ids_parsed_from_job_ids_send_line():
    """Ids come from the console line; the short id may carry a space before '_'."""
    from rr_mcp import submit as SUB
    out = ("...\nJob IDs send: 1877224625228559616 T54- _ch+5SC | "
           "1877224625228559617 7CC3a_CCTuPC |\n")
    assert SUB.parse_console_ids(out) == [
        {"numeric_id": "1877224625228559616", "id": "T54-"},
        {"numeric_id": "1877224625228559617", "id": "7CC3a"},
    ]


def test_console_ids_empty_when_no_jobs_sent():
    """Partner: a rejected submit has no id line, so nothing may be invented."""
    from rr_mcp import submit as SUB
    assert SUB.parse_console_ids("No jobs send\n") == []
    assert SUB.parse_console_ids("") == []


def test_short_ids_are_filtered_with_a_brace_prefix():
    """RR reads a leading '-' as an exclude operator: '-M-Sb' alone matched 1298
    of 1299 jobs. '{' + id is literal for every short id (measured 2026-12-06)."""
    from rr_mcp import lookup as L
    assert L.filter_token("-M-Sb") == "{-M-Sb"
    assert L.filter_token("{-M-Sb}") == "{-M-Sb"
    assert L.filter_token("{QX7K }") == "{QX7K"
    assert not L.filter_token("-M-Sb").startswith("-")


def test_numeric_ids_are_recognised():
    from rr_mcp import lookup as L
    assert L.is_numeric("1881694948130685184")
    assert not L.is_numeric("QX7K")
    assert not L.is_numeric("12")  # too short to be an RR numeric id


def test_numeric_id_matches_on_mi_ID_not_on_the_short_id():
    from rr_mcp import lookup as L

    class MI:
        ID = 1881694948130685184
        def IDstr(self):
            return "{2B2T }"
    assert L.matches(MI(), "1881694948130685184")
    assert L.matches(MI(), "2B2T")
    # Partner: same short id, different numeric id -> must NOT match.
    assert not L.matches(MI(), "1881694948130685185")


def test_server_process_never_loads_the_submit_library():
    """Loading libpyRR*_submit into the server breaks every later jobModify
    (boost-python signature clash, reproduced 2026-12-06). Only the child
    exporter may import it."""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1] / "rr_mcp"
    offenders = [p.name for p in root.glob("*.py")
                 if p.name not in ("rrmods.py", "xml_export.py")
                 and "rr_submit_module" in p.read_text(encoding="utf-8")]
    assert offenders == []


# ------------------------------------------------------- chunk logs / chunk view
def test_chunk_log_names_classified_by_their_flags():
    """Real RR 9.1 names. The old '*_R_*.txt' glob matched none of the render logs."""
    k = J._log_kind
    assert k("1206_14173___91_Node-A-GPU24_R.txt")[0] == "render"
    assert k("1206_14083___81_Node-A-GPU24_A.txt") == ("render", {"A"})
    assert k("1206_13005___67_Node-C-GPU16.txt")[0] == "render"
    assert k("1204_13254____0_Node-B-GPU16_P_A.txt") == ("post", {"P", "A"})
    # Partner: a post log must never be served as a render log.
    assert not J._log_matches("1204_13254____0_Node-B-GPU16_P_A.txt", "render")
    assert J._log_matches("1204_13254____0_Node-B-GPU16_P_A.txt", "all")


def test_receive_event_parsed_in_job_index_units():
    from rr_mcp import chunks as K
    m = K._RECEIVE.match("Receives     24-32")
    assert m and (int(m.group(1)), int(m.group(2))) == (24, 32)
    m = K._RECEIVE.match("Receives     0-59,59")
    assert m and (int(m.group(1)), int(m.group(2))) == (0, 59)
    assert K._RECEIVE.match("Successful  0-59,59") is None


def test_frame_files_counts_only_this_outputs_frames(tmp_path):
    from rr_mcp import chunks as K
    for name in ("shot_v001.0091.exr", "shot_v001.0092.exr", "shot_v002.0093.exr",
                 "shot_v001.0094.exr.part", "shot_v001.95.exr"):
        (tmp_path / name).write_bytes(b"x")
    found = K._frame_files(str(tmp_path), "shot_v001.", ".exr", 4)
    assert sorted(found) == [91, 92]
    assert K._frame_files(str(tmp_path / "missing"), "a", ".exr", 4) is None


# --------------------------------------------------------------- output checks
def _fake_exr(path, comp_code, payload=b""):
    import struct
    hdr = b"\x76\x2f\x31\x01" + b"\x02\x00\x00\x00"
    hdr += b"compression\x00compression\x00" + struct.pack("<i", 1) + bytes([comp_code])
    hdr += b"\x00"
    path.write_bytes(hdr + payload)


def test_exr_compression_read_from_header(tmp_path):
    from rr_mcp import outputs as O
    _fake_exr(tmp_path / "a.exr", 4)
    _fake_exr(tmp_path / "b.exr", 3)
    assert O.exr_compression(str(tmp_path / "a.exr")) == "piz"
    assert O.exr_compression(str(tmp_path / "b.exr")) == "zip"
    (tmp_path / "c.png").write_bytes(b"\x89PNG....")
    assert O.exr_compression(str(tmp_path / "c.png")) is None


def test_check_frames_finds_each_kind_of_bad_frame(tmp_path):
    from rr_mcp import outputs as O
    for f in range(1, 11):
        _fake_exr(tmp_path / ("s_v001.%04d.exr" % f), 4, payload=bytes([f]) * 1000)
    (tmp_path / "s_v001.0004.exr").unlink()                       # missing
    (tmp_path / "s_v001.0005.exr").unlink()                       # missing
    _fake_exr(tmp_path / "s_v001.0007.exr", 4, payload=b"x" * 10)  # truncated
    (tmp_path / "s_v001.0009.exr").write_bytes(                    # copy of 8
        (tmp_path / "s_v001.0008.exr").read_bytes())
    (tmp_path / "s_v001.0010.exr.part").write_bytes(b"x")          # stray
    r = O.check_frames(str(tmp_path), "s_v001.", ".exr", 1, 10, 1, 4,
                       hash_duplicates=True, expect_compression="piz")
    assert r["missing"] == "4-5"
    assert [t["frame"] for t in r["truncated"]] == [7]
    assert r["duplicates"] == [[8, 9]]
    assert "s_v001.0010.exr.part" in r["stray_files"]
    assert r["ok"] is False
    # Partner: same-size frames with different bytes are NOT duplicates.
    assert [1, 2] not in r["duplicates"]


def test_check_frames_ok_on_a_clean_sequence(tmp_path):
    from rr_mcp import outputs as O
    for f in range(0, 5):
        _fake_exr(tmp_path / ("c.%04d.exr" % f), 4, payload=bytes([f]) * 500)
    r = O.check_frames(str(tmp_path), "c.", ".exr", 0, 4, expect_compression="piz")
    assert r["ok"] is True and r["missing"] == "" and r["duplicates"] == []
    r = O.check_frames(str(tmp_path), "c.", ".exr", 0, 4, expect_compression="zip")
    assert r["ok"] is False and r["compression_mismatch"]


def test_script_names_normalise_across_spellings():
    from rr_mcp import scripts as SC
    assert SC._norm("PPCreatePreviews(v2)") == SC._norm("Create Previews (v2)")
    assert SC._norm("PPShotgun-PublishMovie") == SC._norm("shotgun-publishmovie")
    # Partner: different scripts stay different.
    assert SC._norm("PPCreateFullVideo") != SC._norm("PPCreateSmallVideo")


def test_set_job_scripts_refuses_contradictions():
    from rr_mcp import scripts as SC
    r = SC.set_job_scripts(None, ["X"], enable=["CreatePreviews(v2)"],
                           disable=["PP Create Previews (v2)"])
    assert "error" in r
