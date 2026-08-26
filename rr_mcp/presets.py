"""Submission presets: the per-app boilerplate, with versioned outputs.

A preset carries the render-app and renderer names, the licenses that app needs,
and sensible submitter defaults, so a caller supplies the scene and the tracking
metadata rather than remembering a farm's naming for each DCC.

VERSIONING IS THE POINT OF THE DEFAULTS. Output versions are resolved per
submission and never overwrite a previous render. Pinning a fixed version so
re-renders overwrite in place is a per-project decision, taken explicitly by
passing ``version``; it is never inherited from a preset, because a pipeline
that silently overwrites its own history is very hard to notice and impossible
to undo.
"""

import os
import re

PRESETS = {
    "cinema4d_gpu": {
        "app": "Cinema 4D",
        "renderer": "",            # set per studio, e.g. a GPU renderer name
        "required_licenses": "",
        "submitter_params": {},
        "note": "Cinema 4D with a GPU renderer. Set renderer to the farm's name for it.",
    },
    "cinema4d": {
        "app": "Cinema 4D",
        "renderer": "",
        "required_licenses": "",
        "submitter_params": {},
        "note": "Cinema 4D with its built-in renderers.",
    },
    "fusion": {
        "app": "Fusion",
        "renderer": "",
        "required_licenses": "",
        "submitter_params": {},
        "note": "Fusion comp. Saver outputs come from the comp itself.",
    },
    "blender": {
        "app": "Blender",
        "renderer": "Cycles",
        "required_licenses": "",
        "submitter_params": {},
        "note": "Blender, Cycles by default.",
    },
    "comfyui": {
        "app": "Execute",
        # "Renderer" doubles as the client-group auto-match key: Royal
        # Render's rrSubmitter auto-assigns a job to a client group named
        # "<App>_<Renderer>" if one exists (e.g. "Execute_ComfyUI"). Creating
        # that group, with only the ComfyUI-capable node(s) as members, is
        # what keeps a ComfyUI job off machines that do not have it installed
        # -- see integrations/comfyui/README.md. Until that group exists, a
        # job submitted with this preset runs unrestricted like any other
        # Execute job (graceful degradation, not a hard dependency).
        "renderer": "ComfyUI",
        "required_licenses": "",
        "submitter_params": {},
        "note": ("Run integrations/comfyui/comfyui_execute.bat as the scene. "
                "See integrations/comfyui/README.md for the client-group "
                "prerequisite and the frame-range-as-wedges convention."),
    },
    "execute": {
        "app": "Execute",
        "renderer": "Once",
        "required_licenses": "",
        "submitter_params": {},
        "note": "Run a command or script on the farm rather than a render.",
    },
}

_VERSION_RX = re.compile(r"[._]?v(?P<num>\d{2,4})(?:[._]|$)", re.I)


def list_presets():
    """Available presets and what each one is for."""
    return {
        "presets": {k: {kk: vv for kk, vv in v.items()} for k, v in PRESETS.items()},
        "note": ("Renderer and license names vary per farm; set them per studio "
                 "rather than assuming these defaults match your install."),
    }


def scan_versions(output_dir, stem=""):
    """Existing version numbers under ``output_dir`` for outputs named ``stem``.

    Looks at directory AND file names, because farms differ on whether a version
    is a folder or part of a filename.
    """
    found = set()
    if not output_dir or not os.path.isdir(output_dir):
        return []
    try:
        entries = os.listdir(output_dir)
    except OSError:
        return []
    for name in entries:
        if stem and stem.lower() not in name.lower():
            continue
        m = _VERSION_RX.search(name)
        if m:
            try:
                found.add(int(m.group("num")))
            except ValueError:
                pass
    return sorted(found)


def next_version(output_dir, stem="", pad=3):
    """The next unused version for this output, as a zero-padded string.

    Returns v001 (or the configured padding) when nothing exists yet, and one
    past the HIGHEST existing version otherwise, never reusing a number even if
    there are gaps: a gap usually means a version was cleaned up, and reusing it
    would silently mix two renders under one name.
    """
    existing = scan_versions(output_dir, stem)
    nxt = (existing[-1] + 1) if existing else 1
    return str(nxt).zfill(pad)


def build_spec(preset, scene_file, version=None, output_dir="", output_stem="",
               version_pad=3, **overrides):
    """Turn a preset plus a scene into a submission spec.

    :param version: pin the output version explicitly. OPT-IN ONLY: passing a
        version that already exists means the render overwrites the previous
        one, which is occasionally what a project wants and must never be the
        default. Leave it unset to take the next unused version.
    :param output_dir / output_stem: where to look when resolving that version.
    """
    if preset not in PRESETS:
        return {"error": "Unknown preset %r. Known: %s"
                         % (preset, sorted(PRESETS))}
    base = PRESETS[preset]
    resolved_version = version
    overwriting = False
    if resolved_version is None:
        resolved_version = next_version(output_dir, output_stem, version_pad)
    else:
        resolved_version = str(resolved_version)
        overwriting = int(re.sub(r"\D", "", resolved_version) or 0) in scan_versions(
            output_dir, output_stem)

    spec = {
        "scene_file": scene_file,
        "app": base["app"],
        "renderer": base["renderer"],
        "required_licenses": base["required_licenses"],
        "submitter_params": dict(base["submitter_params"]),
        "custom_version": resolved_version,
    }
    for k, v in overrides.items():
        if v is not None and v != "":
            if k == "submitter_params" and isinstance(v, dict):
                spec["submitter_params"].update(v)
            else:
                spec[k] = v
    meta = {
        "preset": preset,
        "version": resolved_version,
        "version_source": "explicit" if version is not None else "next-unused",
        "existing_versions": scan_versions(output_dir, output_stem),
    }
    if overwriting:
        meta["WARNING"] = (
            "This version already exists, so the render will OVERWRITE it. "
            "That is only ever intentional; omit `version` to take the next "
            "unused one instead.")
    return {"spec": spec, "meta": meta}
