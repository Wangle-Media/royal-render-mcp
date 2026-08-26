"""Run one ComfyUI generation as a Royal Render Execute job.

Talks to an ALREADY-RUNNING local ComfyUI server (http://127.0.0.1:8188 by
default). This script never starts or stops ComfyUI: a generative-AI server
takes real time to load its models into VRAM, so starting one per job would
make every job pay that cost and would fight itself if two jobs landed on the
same node at once. Keep ComfyUI running as its own persistent service on the
render node (a Scheduled Task at startup is the simplest form of that) and
let RR jobs be short-lived clients against it, the same relationship an
Execute job normally has with any always-on local service.

## The workflow file is a TEXT TEMPLATE, not a graph this script understands

This script does not know ComfyUI's node graph and does not try to. It takes
a workflow exported in API format (ComfyUI's UI: Save (API format), NOT the
plain "Save" which is a different schema) and treats it as TEXT: placeholders
like {seed}, {wedge}, {output_prefix} are substituted before the file is even
parsed as JSON. This works with any workflow, because the substitution has no
opinion about which nodes exist; it only has to produce valid JSON afterward,
which is checked before anything is sent to ComfyUI.

## Why judgment is by OUTPUT, never by the HTTP response or a bare timeout

POSTing to /prompt only proves ComfyUI accepted the job into ITS OWN queue,
not that it ran or finished; a 200 here is not a result. This script polls
/history/<prompt_id> until ComfyUI reports the prompt done, reads the actual
error out of a failed prompt's status messages, and then checks that every
output file the workflow was supposed to produce actually exists on disk and
is non-empty. A farm client that trusts the accept-response is trusting the
wrong signal at exactly the layer where it matters.

## A real freeze-detector hazard, not yet resolved

Royal Render's Execute app has its own freeze detector (Frozen_Minutes /
Frozen_MinCoreUsage in the client's render-app config), keyed on the CPU usage
of the LAUNCHED process, i.e. this script, not the separate long-running
ComfyUI server it talks to over localhost. This script's own CPU usage while
polling is negligible by design, so a generation that runs longer than the
farm's configured Frozen_Minutes window can look frozen to RR and be aborted
mid-generation even though ComfyUI is actively working. There is no code fix
for this on the script side; the farm-side fix is a render-app config with a
longer Frozen_Minutes tuned for generative jobs (see the studio-specific
deployment notes, not shipped here since farm config is not this repo's
business).

Usage (matches RR's Execute app convention: the "scene" IS this script,
called as `python comfyui_execute.py <seq_start> <seq_end> <seq_step> ...`):

    python comfyui_execute.py \
        --workflow path/to/workflow_api.json \
        --output-dir //server/share/project/shot/publish \
        --output-stem shot010_v001 \
        --wedge 0 \
        --seed-base 1000 \
        --comfy-host 127.0.0.1 --comfy-port 8188 \
        --expect-outputs 1 \
        --timeout 3600
"""

import argparse
import json
import os
import re
import sys
import time
import uuid

try:
    import urllib.request
    import urllib.error
    import urllib.parse
except ImportError:  # pragma: no cover - py2 fallback, unused on this farm
    urllib = None

# Hosts for which "the output directory" and "the machine running this script"
# are the same filesystem. Anything else is a REMOTE server, and a path-based
# check would be inspecting the wrong disk. See verify_outputs().
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1", "")


def log(msg):
    print(msg, flush=True)


def _http_json(url, data=None, timeout=15):
    body = None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    if data is not None:
        body = json.dumps(data).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_bytes(url, timeout=120):
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def wait_for_comfy(host, port, timeout=10):
    """Fail fast and loud if ComfyUI is not already up. Starting it is not
    this script's job (see the module docstring); a missing server here means
    the persistent service is down and someone needs to know that directly,
    not have this job silently hang waiting for something that will never
    start itself."""
    url = "http://%s:%s/system_stats" % (host, port)
    try:
        _http_json(url, timeout=timeout)
        return True
    except Exception as exc:
        log("FAIL: ComfyUI is not reachable at %s (%s). It must already be "
            "running as a persistent service; this script does not start it."
            % (url, exc))
        return False


def render_template(text, subs):
    for key, value in subs.items():
        text = text.replace("{%s}" % key, str(value))
    return text


def load_and_patch_workflow(path, subs):
    # An unreadable workflow is the single most likely operator error here (a
    # mistyped path, or a path that resolves on the submitting machine but not
    # on the render node). Left unguarded it surfaces as a raw traceback, which
    # in a farm log is a much worse signature than a one-line reason: it reads
    # as "the integration crashed" rather than "you gave me a bad path".
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except OSError as exc:
        raise SystemExit(
            "FAIL: cannot read the workflow file %r (%s). Check the path is "
            "correct AND that it resolves on the machine running this job, "
            "not just on the one that submitted it." % (path, exc))
    patched = render_template(raw, subs)

    # Name the unsubstituted placeholders BEFORE trying to parse. Left alone,
    # a leftover {width} makes the JSON invalid and the operator gets a parse
    # error pointing at a character offset, which says nothing about the real
    # cause: a --set they forgot to pass. The pattern deliberately matches only
    # bare {identifier}, so real JSON braces are not flagged.
    leftover = sorted(set(re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", patched)))
    if leftover:
        raise SystemExit(
            "FAIL: the workflow still contains unsubstituted placeholder(s): "
            "%s. Pass each one as --set NAME=VALUE. (This script only fills in "
            "{wedge}, {seed} and {output_prefix} by itself.)"
            % ", ".join("{%s}" % name for name in leftover))

    try:
        return json.loads(patched)
    except json.JSONDecodeError as exc:
        raise SystemExit(
            "FAIL: workflow is not valid JSON after substitution (%s). "
            "Check that every {placeholder} substitutes into a JSON-safe "
            "value (e.g. a string placeholder used as a bare number needs "
            "its own quotes in the template)." % exc)


def submit_prompt(host, port, workflow, client_id):
    url = "http://%s:%s/prompt" % (host, port)
    try:
        resp = _http_json(url, data={"prompt": workflow, "client_id": client_id})
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise SystemExit("FAIL: ComfyUI rejected the workflow (HTTP %s): %s"
                         % (exc.code, detail[:2000]))
    if "prompt_id" not in resp:
        raise SystemExit("FAIL: /prompt response had no prompt_id: %r" % resp)
    return resp["prompt_id"]


def wait_for_history(host, port, prompt_id, timeout, poll_every=5):
    """Poll until ComfyUI's history shows this prompt as finished, one way or
    the other. Returns the history entry. Raises SystemExit with the real
    ComfyUI-reported error on failure, never a bare 'timed out'."""
    url = "http://%s:%s/history/%s" % (host, port, prompt_id)
    deadline = time.time() + timeout
    last_status = None
    while time.time() < deadline:
        try:
            hist = _http_json(url, timeout=15)
        except Exception as exc:
            log("  (history poll failed, retrying: %s)" % exc)
            time.sleep(poll_every)
            continue
        entry = hist.get(prompt_id)
        if entry:
            status = entry.get("status", {})
            if status != last_status:
                log("  status: %s" % json.dumps(status)[:300])
                last_status = status
            if status.get("completed"):
                return entry
            if status.get("status_str") == "error":
                messages = status.get("messages", [])
                raise SystemExit("FAIL: ComfyUI reported an error: %s"
                                 % json.dumps(messages)[:2000])
        time.sleep(poll_every)
    raise SystemExit(
        "FAIL: prompt %s did not complete within %ss. This is either a "
        "genuinely slow generation (raise --timeout) or a hung ComfyUI "
        "process (check its own log on the node)." % (prompt_id, timeout))


def collect_output_items(history_entry):
    """Pull the output files ComfyUI itself claims it wrote out of the history
    entry. This is a CLAIM, not evidence; the verify_* functions below are what
    turn it into evidence."""
    items = []
    outputs = history_entry.get("outputs", {})
    for node_id, node_out in outputs.items():
        for key in ("images", "gifs", "videos", "audio"):
            for item in node_out.get(key, []) or []:
                filename = item.get("filename")
                if not filename:
                    continue
                items.append({
                    "filename": filename,
                    "subfolder": item.get("subfolder", "") or "",
                    "type": item.get("type", "output") or "output",
                })
    return items


def verify_outputs_disk(items, comfy_output_dir):
    """Confirm each claimed output is really on disk and non-empty. ComfyUI
    reporting 'completed' is not proof a file exists; only the filesystem is.

    Only valid when ComfyUI's output directory is visible to THIS machine.
    main() enforces that; see the guard there for why it is not optional."""
    missing, empty, ok = [], [], []
    for item in items:
        path = os.path.join(comfy_output_dir, item["subfolder"], item["filename"])
        if not os.path.isfile(path):
            missing.append(path)
        elif os.path.getsize(path) == 0:
            empty.append(path)
        else:
            ok.append(path)

    if missing:
        raise SystemExit("FAIL: ComfyUI reported completion but these output "
                         "files do not exist: %s" % missing)
    if empty:
        raise SystemExit("FAIL: these output files exist but are empty: %s" % empty)
    return ok


def verify_outputs_api(items, host, port, timeout=120):
    """Confirm each claimed output by FETCHING IT BACK from ComfyUI's /view
    endpoint and checking real bytes came out.

    This exists for the remote-host case, where the generating machine's disk
    is not visible here. It is deliberately a byte-level fetch rather than a
    HEAD or an existence probe: /view returning 200 with a zero-length body is
    exactly the silent-empty-output failure the disk check was written to
    catch, so checking the status code alone would reintroduce it."""
    missing, empty, ok = [], [], []
    for item in items:
        query = urllib.parse.urlencode({
            "filename": item["filename"],
            "subfolder": item["subfolder"],
            "type": item["type"],
        })
        url = "http://%s:%s/view?%s" % (host, port, query)
        label = "%s/%s" % (item["subfolder"], item["filename"]) if item["subfolder"] \
            else item["filename"]
        try:
            blob = _http_bytes(url, timeout=timeout)
        except Exception as exc:
            missing.append("%s (%s)" % (label, exc))
            continue
        if not blob:
            empty.append(label)
        else:
            ok.append("%s [%d bytes]" % (label, len(blob)))

    if missing:
        raise SystemExit("FAIL: ComfyUI reported completion but these outputs "
                         "could not be fetched back from /view: %s" % missing)
    if empty:
        raise SystemExit("FAIL: these outputs fetched back as zero bytes: %s" % empty)
    return ok


def verify_outputs(history_entry, comfy_output_dir, expect_outputs,
                   mode="disk", host="127.0.0.1", port="8188"):
    """Turn ComfyUI's completion claim into verified evidence, by whichever
    route can actually see the files."""
    items = collect_output_items(history_entry)

    if mode == "api":
        ok = verify_outputs_api(items, host, port)
    else:
        ok = verify_outputs_disk(items, comfy_output_dir)

    if expect_outputs is not None and len(ok) != expect_outputs:
        raise SystemExit(
            "FAIL: expected %d output file(s), history reports %d: %s"
            % (expect_outputs, len(ok), ok))
    if not ok:
        raise SystemExit("FAIL: ComfyUI reported completion with zero output "
                         "files found in the history entry. Check the "
                         "workflow has a Save node the history API reports.")
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    # RR's Execute app calls the scene with three positional args:
    # <SeqStart> <SeqEnd> <SeqStep>, in that order, ahead of anything else.
    ap.add_argument("seq_start", type=int)
    ap.add_argument("seq_end", type=int)
    ap.add_argument("seq_step", type=int, default=1, nargs="?")
    ap.add_argument("--workflow", required=True,
                    help="Path to a ComfyUI workflow exported in API format.")
    ap.add_argument("--comfy-host", default="127.0.0.1")
    ap.add_argument("--comfy-port", default="8188")
    ap.add_argument("--comfy-output-dir", default=None,
                    help="ComfyUI's own output/ folder as seen from THIS "
                         "machine, used to verify files it reports actually "
                         "landed. Required for --verify-mode disk; ignored by "
                         "--verify-mode api.")
    ap.add_argument("--verify-mode", choices=("disk", "api"), default="disk",
                    help="How to prove the outputs are real. 'disk' stats the "
                         "files (correct when ComfyUI is local, or when its "
                         "output dir is on a share this machine also mounts). "
                         "'api' fetches each output back from ComfyUI's /view "
                         "endpoint, which is the only route that works when "
                         "ComfyUI runs on another machine.")
    ap.add_argument("--seed-base", type=int, default=0)
    ap.add_argument("--output-prefix", default="rr_comfyui")
    ap.add_argument("--set", action="append", default=[], dest="extra_subs",
                    metavar="NAME=VALUE",
                    help="Substitute {NAME} in the workflow with VALUE. "
                         "Repeatable. This is how a workflow gets its prompt, "
                         "resolution, step count and anything else that varies "
                         "per job, without this script knowing what any of "
                         "them mean. VALUE is inserted verbatim, so a value "
                         "used where JSON expects a string needs quotes IN "
                         "the template, not here.")
    ap.add_argument("--expect-outputs", type=int, default=None,
                    help="Fail if the workflow does not produce exactly this "
                         "many output files. Omit to skip that check.")
    ap.add_argument("--timeout", type=int, default=3600,
                    help="Max seconds to wait for ONE generation. See the "
                         "module docstring: this is independent of, and can "
                         "be shorter than, the farm's own freeze timeout.")
    args = ap.parse_args()

    if urllib is None:
        log("FAIL: urllib is unavailable in this Python.")
        return 1

    # Parse --set NAME=VALUE pairs. The per-wedge substitutions below are
    # generated by this script and MUST win: letting --set override {seed} or
    # {output_prefix} would give every wedge in a range the same seed and the
    # same output name, so a multi-wedge job would silently overwrite its own
    # results and look like it succeeded. Refuse rather than quietly ignore.
    RESERVED = ("wedge", "seed", "output_prefix")
    extra_subs = {}
    for pair in args.extra_subs:
        if "=" not in pair:
            log("FAIL: --set expects NAME=VALUE, got %r" % pair)
            return 1
        name, value = pair.split("=", 1)
        name = name.strip()
        if name in RESERVED:
            log("FAIL: --set %s is not allowed. This script generates {%s} "
                "per wedge; overriding it would make every wedge in a range "
                "produce identical output." % (name, name))
            return 1
        extra_subs[name] = value

    if args.verify_mode == "disk" and not args.comfy_output_dir:
        log("FAIL: --verify-mode disk needs --comfy-output-dir. Pass it, or "
            "use --verify-mode api to verify over HTTP instead.")
        return 1

    # A remote ComfyUI with a disk check is the dangerous combination: the
    # script would stat a path on the WRONG MACHINE. That fails closed rather
    # than passing a broken job, but it fails with "these output files do not
    # exist", which reads as "generation is broken" when the truth is
    # "verification is looking at the wrong disk". Someone would then debug the
    # workflow for an hour. Name it at startup instead.
    #
    # It is a WARNING and not a hard error because one legitimate case exists:
    # ComfyUI's output dir pointed at a share that both machines mount, where
    # the path really is visible from here. Only the operator knows that, so
    # this checks whether the directory is actually readable and decides on the
    # evidence rather than on the hostname alone.
    if args.verify_mode == "disk" and args.comfy_host not in LOOPBACK_HOSTS:
        if os.path.isdir(args.comfy_output_dir):
            log("NOTE: ComfyUI is remote (%s) but --comfy-output-dir exists "
                "here, so it is presumably a shared path. Disk verification "
                "will check THAT copy." % args.comfy_host)
        else:
            log("FAIL: ComfyUI is remote (%s) and --comfy-output-dir (%s) is "
                "not readable from this machine, so a disk check would be "
                "inspecting the wrong filesystem and would report missing "
                "files for a generation that actually succeeded. Use "
                "--verify-mode api, or point --comfy-output-dir at a share "
                "both machines mount."
                % (args.comfy_host, args.comfy_output_dir))
            return 1

    if not wait_for_comfy(args.comfy_host, args.comfy_port):
        return 1

    # RR frames map onto WEDGES (independent variations), not literal video
    # frames: seq_start..seq_end with seq_step defines which wedge indices
    # this job instance covers. Each wedge gets its own seed and output name
    # so a multi-wedge job never overwrites its own outputs.
    exit_code = 0
    for wedge in range(args.seq_start, args.seq_end + 1, max(1, args.seq_step)):
        log("=== wedge %d ===" % wedge)
        subs = dict(extra_subs)
        subs.update({
            "wedge": wedge,
            "seed": args.seed_base + wedge,
            "output_prefix": "%s_w%03d" % (args.output_prefix, wedge),
        })
        workflow = load_and_patch_workflow(args.workflow, subs)
        client_id = str(uuid.uuid4())
        prompt_id = submit_prompt(args.comfy_host, args.comfy_port, workflow, client_id)
        log("  submitted prompt_id=%s" % prompt_id)
        try:
            entry = wait_for_history(args.comfy_host, args.comfy_port,
                                     prompt_id, args.timeout)
            ok = verify_outputs(entry, args.comfy_output_dir,
                                args.expect_outputs, mode=args.verify_mode,
                                host=args.comfy_host, port=args.comfy_port)
            log("  PASS: %d output file(s) verified: %s" % (len(ok), ok))
        except SystemExit as exc:
            log(str(exc))
            exit_code = 1

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
