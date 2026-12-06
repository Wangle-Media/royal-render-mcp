"""Render ONE node of a Fusion comp on Royal Render, in the background.

The farm side of a Fusion "file cache" node (Houdini-filecache style): the
artist keeps working in the open comp while a Saver (or a group/macro holding
Savers) renders on the farm.

How it works, and why:

* RR's Fusion job runs ``Fusion.exe <comp> /render /start /end /step``: it
  renders EVERY enabled Saver of the comp it is given. So the job gets a
  snapshot comp in which only the target renders; every other Saver is passed
  through. The open comp is never touched.
* The snapshot is written by ``snapshot.lua`` through ``fuscript`` (no Fusion
  GUI). bmd.readfile/bmd.writefile round-trip a comp losslessly.
* The snapshot sits NEXT TO the comp, so ``Comp:``-relative paths still
  resolve, and has a unique name per submit, because nodes read the scene live
  off the share (a later snapshot must never change a running job's input).
* Post-render scripts (preview movies, tracker uploads) are OFF unless asked:
  a cache is an intermediate, not a version for review.
"""

import glob
import os
import re
import subprocess
import tempfile
from datetime import datetime
from xml.sax.saxutils import escape

_LUA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "snapshot.lua")
_FUSCRIPT_DEFAULTS = (
    r"C:\Program Files\Blackmagic Design\Fusion 20\fuscript.exe",
    r"C:\Program Files\Blackmagic Design\Fusion 19\fuscript.exe",
    "/opt/BlackmagicDesign/Fusion20/fuscript",
    "/Applications/Blackmagic Fusion 20/Fusion.app/Contents/Libraries/fuscript",
)
# Shot fields for the farm's on-submit tracker hook, parsed from the comp path.
# Override with RR_SHOT_PATTERN (named groups seq and shot).
_SHOT_PATTERN = r"(?P<shot>(?P<seq>SQ\d+)_SH\d+)"
_FUSCRIPT_TIMEOUT_S = 180


class CacheError(RuntimeError):
    pass


# ------------------------------------------------------------------ fuscript
def fuscript_path():
    p = os.environ.get("FUSION_FUSCRIPT")
    if p:
        return p
    for c in _FUSCRIPT_DEFAULTS:
        if os.path.isfile(c):
            return c
    raise CacheError("fuscript not found: set FUSION_FUSCRIPT")


def _run_lua(*args):
    """Run snapshot.lua; return its parsed lines. fuscript always exits 0,
    so failure is the script's ERR line, not the exit code."""
    proc = subprocess.run([fuscript_path(), "-l", "lua", _LUA] + [str(a) for a in args],
                          capture_output=True, text=True, timeout=_FUSCRIPT_TIMEOUT_S)
    return parse_lua_output((proc.stdout or "") + (proc.stderr or ""))


def parse_lua_output(text):
    """snapshot.lua stdout -> {savers, version, range, wrote, error}."""
    out = {"savers": [], "version": "", "range": None, "wrote": None, "error": None}
    for line in (text or "").splitlines():
        f = line.rstrip("\r").split("\t")
        if f[0] == "SAVER" and len(f) >= 5:
            out["savers"].append({"path": f[1], "passthrough": f[2] == "true",
                                  "selected": f[3] == "true", "filename": f[4]})
        elif f[0] == "INFO" and len(f) >= 3:
            if f[1] == "version":
                out["version"] = f[2]
            elif f[1] == "range" and len(f) >= 4:
                out["range"] = (int(f[2]), int(f[3]))
        elif f[0] == "WROTE" and len(f) >= 2:
            out["wrote"] = f[1]
        elif f[0] == "ERR":
            out["error"] = f[1] if len(f) > 1 else "unknown error"
    return out


def inspect_comp(comp_path):
    """Savers (incl. inside groups/macros), Fusion version, render range."""
    if not os.path.isfile(comp_path):
        raise CacheError("comp not found: %s" % comp_path)
    res = _run_lua(comp_path, "-")
    if res["error"]:
        raise CacheError(res["error"])
    return res


def make_snapshot(comp_path, target, out_path):
    res = _run_lua(comp_path, out_path, target)
    if res["error"]:
        raise CacheError(res["error"])
    if not res["wrote"] or not os.path.isfile(out_path):
        raise CacheError("snapshot not written: %s" % out_path)
    return res


# ------------------------------------------------------------- naming rules
def snapshot_path(comp_path, target, stamp=None):
    """``<comp dir>/_farm_<comp stem>__<target>_<stamp>.comp`` (same folder:
    Comp:-relative paths keep working; unique: running jobs keep their input)."""
    stamp = stamp or datetime.now().strftime("%Y%m%d_%H%M%S")
    d, base = os.path.split(comp_path)
    stem = os.path.splitext(base)[0]
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", target)
    return os.path.join(d, "_farm_%s__%s_%s.comp" % (stem, safe, stamp))


def rr_image_name(saver_filename):
    """Saver clip name -> (RR image filename, padding).

    Fusion stores the first frame's name (``..._v017_0000.exr``); RR wants the
    name without the frame number (``..._v017_.exr``) plus the padding. A name
    without a number gets Fusion's default 4-digit padding appended.
    """
    m = re.match(r"^(.*?)(\d+)(\.[^.\\/]+)$", saver_filename)
    if m:
        return m.group(1) + m.group(3), len(m.group(2))
    return saver_filename, 4


def fusion_version(version_string):
    """'Fusion Studio 20.3.2 build 5' -> '20.3.2' (what RR's First Check matches)."""
    m = re.search(r"(\d+(?:\.\d+)+)", version_string or "")
    return m.group(1) if m else ""


def shot_fields(path, pattern=None):
    """Seq/shot for the tracker hook from a path, or ('', '')."""
    rx = re.compile(pattern or os.environ.get("RR_SHOT_PATTERN") or _SHOT_PATTERN)
    m = None
    for m in rx.finditer(path.replace("\\", "/")):
        pass
    if not m:
        return "", ""
    g = m.groupdict()
    return g.get("seq") or "", g.get("shot") or ""


def version_name(path):
    """Last ``v###`` in a path ('…_v017_.exr' -> '017'), or ''."""
    found = re.findall(r"[._]v(\d+)", os.path.basename(path), flags=re.I)
    return found[-1] if found else ""


def existing_frames(image_filename, padding):
    """Frames already on disk for an RR image name (prefix + digits + ext)."""
    prefix, ext = os.path.splitext(image_filename)
    pat = re.compile(re.escape(os.path.basename(prefix)) + r"(\d{%d,})" % padding
                     + re.escape(ext) + "$", re.I)
    return sorted(int(pat.match(os.path.basename(f)).group(1))
                  for f in glob.glob(glob.escape(prefix) + "*" + ext)
                  if pat.match(os.path.basename(f)))


# ---------------------------------------------------------- post scripts off
RR_SCRIPT_KEY_LEN = 20


def script_key(name):
    """'Shotgun - Publish Sequence' -> 'Shotgun-PublishSeque' (RR's own key)."""
    s = str(name or "").replace(" ", "")
    if s[:2].upper() == "PP":
        s = s[2:]
    return s[:RR_SCRIPT_KEY_LEN]

def script_names(rr_root=None):
    """Names of the farm's pre/post/finished/preview scripts (from their cfgs).

    ``PrePostType=all`` cfgs (RR's shared environment prelude) are not
    switchable scripts and are left out.
    """
    root = rr_root or os.environ.get("RR_ROOT") or ""
    names = []
    for cfg in sorted(glob.glob(os.path.join(root, "render_apps", "_prepost_scripts", "*.cfg"))):
        name, kind = None, ""
        try:
            with open(cfg, encoding="utf-8", errors="replace") as f:
                for line in f:
                    m = re.match(r"\s*(Name|PrePostType)\s*=\s*(.+?)\s*$", line)
                    if m and m.group(1) == "Name" and name is None:
                        name = m.group(2)
                    elif m and m.group(1) == "PrePostType":
                        kind = m.group(2).casefold()
        except OSError:
            continue
        if name and kind != "all":
            names.append(name)
    return names


def scripts_off_params(names, keep=()):
    """SubmitterParameter tokens that switch scripts off at submit time
    (``PP<key>=0~0``), except the ones in ``keep``.

    The key is the name without spaces CUT TO 20 CHARACTERS: RR stores
    'Shotgun - Publish Sequence' as 'PPShotgun-PublishSeque', and a full-length
    key is silently ignored (seen 6 Dec 2026: that script stayed on).
    """
    keep_n = {script_key(k).casefold() for k in keep}
    out = []
    for n in names:
        key = script_key(n)
        if key.casefold() not in keep_n and key not in [o[2:-4] for o in out]:
            out.append("PP%s=0~0" % key)
    return out


# ---------------------------------------------------------------- job XML
def _param(key, value):
    tok = "%s=1~%s" % (key, value)
    return '"%s"' % tok if " " in tok else tok


def build_job_xml(scene, layer, fusion_ver, start, end, step, image_filename,
                  padding, project="", user="", seq="", shot="", version="",
                  priority=None, extra_params=()):
    """RR job XML for a Fusion comp, in the form RR's own Fusion jobs use."""
    tags = [
        ("IsActive", "true"),
        ("SceneName", scene),
        ("SceneDatabaseDir", scene),
        ("Layer", layer),
        ("Software", "Fusion"),
        ("Version", fusion_ver),
        ("rrSubmitterPluginVersion", "py+rrMCP fusion_cache"),
        ("SeqStart", start), ("SeqEnd", end), ("SeqStep", step),
        ("ImageDir", ""),
        ("ImageFilename", image_filename),
        ("ImageFramePadding", padding),
        ("ImageSingleOutputFile", "false"),
        ("sceneOS", "All/Unknown"),
        ("rrJobOS", "Windows" if os.name == "nt" else "Linux"),
    ]
    if seq:
        tags.append(("CustomSeQName", seq))
    if shot:
        tags.append(("CustomSHotName", shot))
    if version:
        tags.append(("CustomVersionName", version))

    params = []
    if project:
        params.append(_param("CompanyProjectName", project))
    if seq:
        params.append(_param("CustomSeQName", seq))
    if shot:
        params.append(_param("CustomSHotName", shot))
    if version:
        params.append(_param("CustomVersionName", version))
    if priority is not None:
        params.append(_param("Priority", int(priority)))
    if user:
        params.append(_param("UserName", user))
    params.extend(extra_params)

    lines = ['<rrJob_submitFile syntax_version="6.0">', "<Job>"]
    lines += ["    <%s>%s</%s>" % (k, escape(str(v)), k) for k, v in tags]
    # Several short SubmitterParameter lines, like RR's own submitters write.
    for i in range(0, len(params), 10):
        lines.append("    <SubmitterParameter>%s</SubmitterParameter>"
                     % escape(" ".join(params[i:i + 10])))
    lines += ["</Job>", "</rrJob_submitFile>", ""]
    return "\n".join(lines)


# ----------------------------------------------------------------- submit
def plan_cache_job(comp_path, target, start=None, end=None, step=1, project="",
                   user="", seq=None, shot=None, version=None, priority=None,
                   post_scripts=False, keep_scripts=(), overwrite=False,
                   stamp=None):
    """Everything a submit would do, without writing or sending anything."""
    info = inspect_comp(comp_path)
    picked = [s for s in info["savers"] if s["path"] == target
              or s["path"].startswith(target + ".")]
    if not picked:
        names = [s["path"] for s in info["savers"]]
        raise CacheError("no Saver '%s' in the comp (Savers: %s)" % (target, names))
    if not picked[0]["filename"]:
        raise CacheError("Saver '%s' has no output filename" % picked[0]["path"])

    image, padding = rr_image_name(picked[0]["filename"])
    rng = info["range"] or (None, None)
    start = rng[0] if start is None else int(start)
    end = rng[1] if end is None else int(end)
    if start is None or end is None:
        raise CacheError("no frame range given and none in the comp")
    if start > end:
        raise CacheError("start %s > end %s" % (start, end))
    user = user or os.environ.get("RR_USER", "")
    auto_seq, auto_shot = shot_fields(comp_path)
    seq = auto_seq if seq is None else seq
    shot = auto_shot if shot is None else shot
    version = version_name(image) if version is None else version

    extra = [] if post_scripts else scripts_off_params(script_names(), keep_scripts)
    snap = snapshot_path(comp_path, target, stamp)
    xml = build_job_xml(
        scene=snap.replace("\\", "/"), layer=target,
        fusion_ver=fusion_version(info["version"]), start=start, end=end,
        step=int(step), image_filename=image.replace("\\", "/"), padding=padding,
        project=project, user=user, seq=seq, shot=shot, version=version,
        priority=priority, extra_params=extra)

    wanted = set(range(start, end + 1, int(step)))
    clash = sorted(wanted & set(existing_frames(image, padding)))
    warnings = []
    if len(picked) > 1:
        warnings.append("%d Savers render under '%s'; RR tracks only %s"
                        % (len(picked), target, picked[0]["path"]))
    if not (seq and shot):
        warnings.append("no seq/shot found in the comp path: the farm's tracker "
                        "hook may reject the job; pass seq and shot")
    return {
        "comp": comp_path, "target": target, "snapshot": snap,
        "savers": [s["path"] for s in picked],
        "image": image, "padding": padding, "frames": [start, end, int(step)],
        "fusion_version": fusion_version(info["version"]),
        "seq": seq, "shot": shot, "version": version, "post_scripts": bool(post_scripts),
        "existing_frames_in_range": len(clash), "overwrite": bool(overwrite),
        "warnings": warnings, "xml_text": xml,
    }


def submit_fusion_cache(client, comp_path, target, dry_run=False, **kw):
    """Snapshot the comp with only ``target`` rendering and submit it to RR.

    Refuses to render over frames already on disk unless ``overwrite=True``:
    a cache version is written once; a change gets a new version.
    """
    from ..submit import _submit_and_resolve

    plan = plan_cache_job(comp_path, target, **kw)
    if plan["existing_frames_in_range"] and not plan["overwrite"]:
        plan["status"] = "refused"
        plan["error"] = ("%d frames of this range already exist at %s: version up "
                         "the cache, or pass overwrite=true"
                         % (plan["existing_frames_in_range"], plan["image"]))
        return plan
    if dry_run:
        plan["status"] = "dry_run"
        return plan

    os.makedirs(os.path.dirname(plan["image"]), exist_ok=True)
    make_snapshot(comp_path, target, plan["snapshot"])
    fd, xml_path = tempfile.mkstemp(prefix="rrMCP_fusioncache_", suffix=".xml")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(plan["xml_text"])
    res = _submit_and_resolve(client, xml_path, [plan["snapshot"]])
    res.update({k: plan[k] for k in ("snapshot", "image", "frames", "savers",
                                     "post_scripts", "warnings")})
    if res.get("status") == "rejected":
        # nothing renders from it; don't leave a stray comp next to the work file
        # (on a timeout the job may still have gone out, so the snapshot stays)
        try:
            os.remove(plan["snapshot"])
        except OSError:
            pass
    return res
