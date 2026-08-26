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
import sys
import time
import uuid

try:
    import urllib.request
    import urllib.error
except ImportError:  # pragma: no cover - py2 fallback, unused on this farm
    urllib = None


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
    with open(path, "r", encoding="utf-8") as fh:
        raw = fh.read()
    patched = render_template(raw, subs)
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


def verify_outputs(history_entry, comfy_output_dir, expect_outputs):
    """Extract output file paths from the history entry's own report and
    confirm each one is really on disk and non-empty. ComfyUI reporting
    'completed' is not proof a file exists; only the filesystem is."""
    found = []
    outputs = history_entry.get("outputs", {})
    for node_id, node_out in outputs.items():
        for key in ("images", "gifs", "videos", "audio"):
            for item in node_out.get(key, []) or []:
                filename = item.get("filename")
                subfolder = item.get("subfolder", "")
                if not filename:
                    continue
                path = os.path.join(comfy_output_dir, subfolder, filename)
                found.append(path)

    missing, empty, ok = [], [], []
    for path in found:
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
    ap.add_argument("--comfy-output-dir", required=True,
                    help="ComfyUI's own output/ folder on this machine, used "
                         "to verify files it reports actually landed.")
    ap.add_argument("--seed-base", type=int, default=0)
    ap.add_argument("--output-prefix", default="rr_comfyui")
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

    if not wait_for_comfy(args.comfy_host, args.comfy_port):
        return 1

    # RR frames map onto WEDGES (independent variations), not literal video
    # frames: seq_start..seq_end with seq_step defines which wedge indices
    # this job instance covers. Each wedge gets its own seed and output name
    # so a multi-wedge job never overwrites its own outputs.
    exit_code = 0
    for wedge in range(args.seq_start, args.seq_end + 1, max(1, args.seq_step)):
        log("=== wedge %d ===" % wedge)
        subs = {
            "wedge": wedge,
            "seed": args.seed_base + wedge,
            "output_prefix": "%s_w%03d" % (args.output_prefix, wedge),
        }
        workflow = load_and_patch_workflow(args.workflow, subs)
        client_id = str(uuid.uuid4())
        prompt_id = submit_prompt(args.comfy_host, args.comfy_port, workflow, client_id)
        log("  submitted prompt_id=%s" % prompt_id)
        try:
            entry = wait_for_history(args.comfy_host, args.comfy_port,
                                     prompt_id, args.timeout)
            ok = verify_outputs(entry, args.comfy_output_dir, args.expect_outputs)
            log("  PASS: %d output file(s) verified: %s" % (len(ok), ok))
        except SystemExit as exc:
            log(str(exc))
            exit_code = 1

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
