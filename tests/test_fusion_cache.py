"""Fusion farm-cache logic: naming, script flags, job XML, refusal rules.

The snapshot test runs the real snapshot.lua through fuscript and is skipped
where Fusion is not installed.
"""

import os
import shutil

import pytest

from rr_mcp import scripts as S
from rr_mcp.fusion import cache as C


def test_parse_lua_output():
    out = C.parse_lua_output(
        "DaVinci Resolve Script Interpreter\n"
        "INFO\tversion\tFusion Studio 20.3.2 build 5\n"
        "INFO\trange\t0\t826\n"
        "SAVER\tGRP.INNER\ttrue\tfalse\tE:/x/a_v001_0000.exr\r\n"
        "WROTE\tE:/x/snap.comp\n")
    assert out["version"] == "Fusion Studio 20.3.2 build 5"
    assert out["range"] == (0, 826)
    assert out["savers"] == [{"path": "GRP.INNER", "passthrough": True,
                              "selected": False, "filename": "E:/x/a_v001_0000.exr"}]
    assert out["wrote"] == "E:/x/snap.comp" and out["error"] is None
    assert C.parse_lua_output("ERR\tno tool named 'X'")["error"] == "no tool named 'X'"


def test_rr_image_name():
    assert C.rr_image_name("E:/a/sh_v017_0000.exr") == ("E:/a/sh_v017_.exr", 4)
    assert C.rr_image_name("E:/a/sh.001001.exr") == ("E:/a/sh..exr", 6)
    assert C.rr_image_name("E:/a/plain.exr") == ("E:/a/plain.exr", 4)


def test_version_and_shot_fields(monkeypatch):
    monkeypatch.delenv("RR_SHOT_PATTERN", raising=False)
    assert C.fusion_version("Fusion Studio 20.3.2 build 5") == "20.3.2"
    assert C.fusion_version("") == ""
    p = r"E:\p\sequences\SQ0100\SQ0100_SH0050\CMP\work\fusion\SQ0100_SH0050_CMP_scene.v017.comp"
    assert C.shot_fields(p) == ("SQ0100", "SQ0100_SH0050")
    assert C.shot_fields("E:/p/asset/thing.comp") == ("", "")
    monkeypatch.setenv("RR_SHOT_PATTERN", r"(?P<seq>ep\d+)/(?P<shot>ep\d+_\d+)")
    assert C.shot_fields("X:/ep01/ep01_010/c.comp") == ("ep01", "ep01_010")
    assert C.version_name("E:/a/sh_cache_v017_.exr") == "017"
    assert C.version_name("E:/a/sh.v003.comp") == "003"
    assert C.version_name("E:/a/none.exr") == ""


def test_snapshot_path_sits_next_to_comp():
    p = C.snapshot_path(os.path.join("E:", "w", "sh.v017.comp"), "Grp.Cache 1", "S")
    assert os.path.dirname(p) == os.path.join("E:", "w")
    assert os.path.basename(p) == "_farm_sh.v017__Grp.Cache_1_S.comp"


def test_script_keys_are_cut_to_rr_length():
    assert C.script_key("Shotgun - Publish Sequence") == "Shotgun-PublishSeque"
    assert C.script_key("PPCreate Previews (v2)") == "CreatePreviews(v2)"
    flags = C.scripts_off_params(
        ["Shotgun - Publish Sequence", "Sequence Check", "Create Previews (v2)",
         "Shotgun - Publish Sequence (old)"], keep=["sequence check"])
    assert flags == ["PPShotgun-PublishSeque=0~0", "PPCreatePreviews(v2)=0~0"]
    # set_job_scripts must match the job's cut names from full names too
    assert S._norm("Shotgun - Publish Sequence") == S._norm("PPShotgun-PublishSeque")


def test_script_names_skip_the_env_prelude(tmp_path):
    d = tmp_path / "render_apps" / "_prepost_scripts"
    d.mkdir(parents=True)
    (d / "AllExecuteFirst.cfg").write_text("Name= AllExecuteFirst\nPrePostType=all\n")
    (d / "post10__x.cfg").write_text("# c\nName= Create Previews (v2)\nPrePostType=post\n")
    (d / "Finished_x.cfg").write_text("Name= Shotgun - Publish Movie\nPrePostType=Finished\n")
    assert C.script_names(str(tmp_path)) == ["Shotgun - Publish Movie", "Create Previews (v2)"]


def test_build_job_xml():
    xml = C.build_job_xml(
        scene="E:/w/_farm_a.comp", layer="CACHE", fusion_ver="20.3.2", start=0,
        end=9, step=2, image_filename="E:/i/a_v001_.exr", padding=4,
        project="Big & Co", user="artist", seq="SQ0100", shot="SQ0100_SH0030",
        version="001", priority=95, extra_params=["PPSequenceCheck=0~0"])
    assert "<SceneName>E:/w/_farm_a.comp</SceneName>" in xml
    assert "<Layer>CACHE</Layer>" in xml and "<Software>Fusion</Software>" in xml
    assert "<SeqStep>2</SeqStep>" in xml and "<ImageFramePadding>4</ImageFramePadding>" in xml
    assert "<CustomSHotName>SQ0100_SH0030</CustomSHotName>" in xml
    assert '"CompanyProjectName=1~Big &amp; Co"' in xml  # quoted (space), escaped
    assert "Priority=1~95" in xml and "PPSequenceCheck=0~0" in xml


def _fake_inspect(savers, rng=(0, 9), version="Fusion Studio 20.3.2 build 5"):
    return lambda comp: {"savers": savers, "range": rng, "version": version,
                         "wrote": None, "error": None}


def test_plan_refuses_unknown_target_and_uses_comp_range(monkeypatch, tmp_path):
    img = str(tmp_path / "img" / "c_v002_0000.exr")
    monkeypatch.setattr(C, "inspect_comp", _fake_inspect(
        [{"path": "CACHE", "passthrough": False, "selected": False, "filename": img}]))
    monkeypatch.setattr(C, "script_names", lambda: ["Sequence Check"])
    with pytest.raises(C.CacheError):
        C.plan_cache_job(str(tmp_path / "SQ0100_SH0030_x.v002.comp"), "NOPE")
    p = C.plan_cache_job(str(tmp_path / "SQ0100_SH0030_x.v002.comp"), "CACHE", stamp="S")
    assert p["frames"] == [0, 9, 1] and p["version"] == "002"
    assert (p["seq"], p["shot"]) == ("SQ0100", "SQ0100_SH0030")
    assert "PPSequenceCheck=0~0" in p["xml_text"]
    assert p["existing_frames_in_range"] == 0 and not p["warnings"]


def test_submit_refuses_existing_frames(monkeypatch, tmp_path, make_client):
    d = tmp_path / "img"
    d.mkdir()
    for f in (3, 4):
        (d / ("c_v001_%04d.exr" % f)).write_bytes(b"x")
    monkeypatch.setattr(C, "inspect_comp", _fake_inspect(
        [{"path": "CACHE", "passthrough": False, "selected": False,
          "filename": str(d / "c_v001_0000.exr")}]))
    monkeypatch.setattr(C, "script_names", lambda: [])
    comp = str(tmp_path / "x.comp")
    r = C.submit_fusion_cache(make_client(), comp, "CACHE", seq="A", shot="B")
    assert r["status"] == "refused" and r["existing_frames_in_range"] == 2
    r = C.submit_fusion_cache(make_client(), comp, "CACHE", seq="A", shot="B",
                              start=5, end=9, dry_run=True)
    assert r["status"] == "dry_run"
    assert not any(n.startswith("_farm_") for n in os.listdir(tmp_path))


_FUSCRIPT = None
try:
    _FUSCRIPT = C.fuscript_path()
except C.CacheError:
    pass

_COMP = """Composition {
	RenderRange = { 0, 4 },
	Version = "Fusion Studio 20.3.2 build 5",
	Tools = ordered() {
		BG = Background { Inputs = { Width = Input { Value = 8, }, }, },
		CACHE = Saver { Inputs = {
			Clip = Input { Value = Clip { Filename = "X:/i/cache_v001_0000.exr", }, },
			Input = Input { SourceOp = "BG", Source = "Output", }, }, },
		OTHER = Saver { PassThrough = false, Inputs = {
			Clip = Input { Value = Clip { Filename = "X:/i/other_v001_0000.exr", }, },
			Input = Input { SourceOp = "BG", Source = "Output", }, }, },
		GRP = GroupOperator { PassThrough = true, Tools = ordered() {
			INNER = Saver { PassThrough = true, Inputs = {
				Clip = Input { Value = Clip { Filename = "X:/i/inner_v001_0000.exr", }, }, }, },
		}, },
	},
}
"""


@pytest.mark.skipif(not _FUSCRIPT or not shutil.which(_FUSCRIPT) and not os.path.isfile(_FUSCRIPT),
                    reason="fuscript not installed")
def test_snapshot_lua_end_to_end(tmp_path):
    comp = tmp_path / "t.comp"
    comp.write_text(_COMP)
    info = C.inspect_comp(str(comp))
    assert info["range"] == (0, 4)
    assert {s["path"] for s in info["savers"]} == {"CACHE", "OTHER", "GRP.INNER"}

    snap = tmp_path / "snap.comp"
    C.make_snapshot(str(comp), "GRP", str(snap))
    after = {s["path"]: s["passthrough"] for s in C.inspect_comp(str(snap))["savers"]}
    assert after == {"CACHE": True, "OTHER": True, "GRP.INNER": False}

    with pytest.raises(C.CacheError):
        C.make_snapshot(str(comp), "BG", str(tmp_path / "bad.comp"))
    assert not (tmp_path / "bad.comp").exists()
