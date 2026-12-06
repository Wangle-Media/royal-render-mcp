"""Check a render's output frames: missing, truncated, duplicated, wrong codec.

Every check here replaced a hand-written script during a deadline:

* missing frames - RR's own "frames_missing" lags ~15 min after the last chunk;
* truncated frames - a partial write is a valid-looking file at a fraction of
  the normal size (flagged under 20% of the median);
* duplicates - a re-rendered stale first frame of a chunk (old Blender bug) or
  a frame patched with a neighbour copy has the SAME bytes as another frame:
  same size is the cheap hint, a content hash the proof;
* compression - delivered EXRs must be PIZ; three comps drifted to ZIP. Read
  from the EXR header directly (no oiiotool needed).

Works on a job (its output pattern and range) or on any folder + pattern.
"""

import hashlib
import os
import re
import statistics
import struct

_EXR_COMPRESSION = {0: "none", 1: "rle", 2: "zips", 3: "zip", 4: "piz", 5: "pxr24",
                    6: "b44", 7: "b44a", 8: "dwaa", 9: "dwab", 10: "htj2k"}


# The farm's own preview outputs sit next to the frames; they are not strays.
_PREVIEW_EXTS = (".mp4", ".mov")


def exr_compression(path):
    """Compression name from an OpenEXR header, or None if not an EXR."""
    with open(path, "rb") as f:
        if f.read(4) != b"\x76\x2f\x31\x01":
            return None
        f.read(4)  # version + flags
        for _ in range(200):  # attributes; the header ends with a null byte
            name = b""
            while True:
                c = f.read(1)
                if not c or c == b"\x00":
                    break
                name += c
            if not name:
                return None
            typ = b""
            while True:
                c = f.read(1)
                if not c or c == b"\x00":
                    break
                typ += c
            size = struct.unpack("<i", f.read(4))[0]
            data = f.read(size)
            if name == b"compression":
                return _EXR_COMPRESSION.get(data[0], "unknown(%d)" % data[0])
    return None


def _md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def check_frames(folder, prefix, ext, start, end, step=1, padding=4,
                 hash_duplicates=True, expect_compression=""):
    """Check frames ``<folder>/<prefix><frame:0padding><ext>`` for start..end.

    ``ext`` may be given with or without the dot ('exr' == '.exr'); without
    it every frame used to read as a stray and the whole range as missing.
    """
    if ext and not ext.startswith("."):
        ext = "." + ext
    if not os.path.isdir(folder):
        return {"error": "Folder not found: %s" % folder}
    rx = re.compile(r"^%s(\d+)%s$" % (re.escape(prefix), re.escape(ext)), re.I)
    sizes, paths, strays = {}, {}, []
    with os.scandir(folder) as it:
        for e in it:
            m = rx.match(e.name)
            if m:
                fr = int(m.group(1))
                sizes[fr] = e.stat().st_size
                paths[fr] = e.path
            elif (e.is_file() and e.name.startswith(prefix)
                  and not e.name.lower().endswith(_PREVIEW_EXTS)):
                strays.append(e.name)  # .part, conflicted copies, other padding
    wanted = list(range(int(start), int(end) + 1, max(1, int(step))))
    missing = [f for f in wanted if f not in sizes]
    present = [f for f in wanted if f in sizes]
    med = statistics.median([sizes[f] for f in present]) if present else 0
    small = [{"frame": f, "bytes": sizes[f]} for f in present
             if med and sizes[f] < 0.2 * med]
    zero = [f for f in present if sizes[f] == 0]

    # Duplicates: group by size, then prove with a hash.
    by_size = {}
    for f in present:
        by_size.setdefault(sizes[f], []).append(f)
    dup_groups = []
    for size, frames in by_size.items():
        if len(frames) < 2 or size == 0:
            continue
        if hash_duplicates:
            by_hash = {}
            for f in frames:
                by_hash.setdefault(_md5(paths[f]), []).append(f)
            dup_groups += [g for g in by_hash.values() if len(g) > 1]
        else:
            dup_groups.append(frames)

    res = {
        "folder": folder,
        "pattern": "%s%s%s" % (prefix, "#" * int(padding), ext),
        "range": [int(start), int(end), int(step)],
        "expected": len(wanted),
        "found": len(present),
        "missing": _ranges(missing),
        "missing_count": len(missing),
        "truncated": small,
        "zero_byte": zero,
        "duplicates": dup_groups,
        "duplicates_proven_by": "md5" if hash_duplicates else "size only (hint)",
        "median_bytes": int(med),
        "stray_files": strays[:50],
    }
    if present and ext.lower() == ".exr":
        comp = {}
        for f in (present[0], present[len(present) // 2], present[-1]):
            try:
                comp[f] = exr_compression(paths[f])
            except OSError:
                comp[f] = None
        res["compression_sampled"] = comp
        if expect_compression:
            bad = {f: c for f, c in comp.items() if c != expect_compression.lower()}
            if bad:
                res["compression_mismatch"] = bad
    res["ok"] = not (missing or small or zero or dup_groups or res.get("compression_mismatch"))
    return res


def _ranges(frames):
    """[1,2,3,7,9,10] -> '1-3, 7, 9-10'."""
    if not frames:
        return ""
    out, a, b = [], frames[0], frames[0]
    for f in frames[1:]:
        if f == b + 1:
            b = f
            continue
        out.append("%d-%d" % (a, b) if a != b else str(a))
        a = b = f
    out.append("%d-%d" % (a, b) if a != b else str(a))
    return ", ".join(out)


def check_job_output(client, job_id, hash_duplicates=True, expect_compression=""):
    """check_frames over a job's own output pattern and frame range."""
    from . import jobs as J
    d = J.get_job(client, job_id)
    if "error" in d:
        return d
    folder = d.get("output_dir") or ""
    prefix = d.get("output_file") or ""
    ext = d.get("output_extension") or ""
    if not folder or not ext:
        return {"error": "Job has no readable output pattern", "job": d.get("id")}
    res = check_frames(folder, prefix, ext, d.get("seq_start"), d.get("seq_end"),
                       d.get("seq_step") or 1, d.get("frame_padding") or 4,
                       hash_duplicates, expect_compression)
    res["job_id"] = d.get("id")
    res["job_status"] = d.get("status")
    res["note"] = ("Folder read as THIS machine sees it; a synced copy (Dropbox) can "
                   "lag the share - re-check on the share before re-rendering.")
    return res
