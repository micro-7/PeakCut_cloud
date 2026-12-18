#!/usr/bin/env python3
"""PeakCut from the command line: no dashboard needed.

  python peakcut_cli.py check                         # is everything (ffmpeg, AI key, YouTube keys) in place?
  python peakcut_cli.py clip <link-or-file> [options] # find the best moments and cut captioned 9:16 clips
  python peakcut_cli.py list                          # videos done so far, and their clips
  python peakcut_cli.py upload <job-id> [clip ids]    # send clips of a finished video to YouTube
  python peakcut_cli.py stop                          # stop the background server (after changing keys)

Nothing is uploaded unless you pass --upload to `clip` or run `upload`.

Keys come from environment variables:
  PEAKCUT_AI_PROVIDER, PEAKCUT_AI_MODELS, PEAKCUT_AI_KEY        (the AI that picks the moments)
  GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN (posting to your channel)

It starts PeakCut's own server in the background on 127.0.0.1 if it isn't running, and drives it through its API,
so the clips are made exactly as the dashboard makes them."""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
PORT = int(os.environ.get("PEAKCUT_PORT") or "8765")
BASE = f"http://127.0.0.1:{PORT}"
DATA = Path(os.environ.get("PEAKCUT_DATA") or ROOT / "data").resolve()
LOG = DATA / "server.log"
api = httpx.Client(base_url=BASE, timeout=120, trust_env=False)   # local only: never through the outbound proxy


def die(msg):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


def server_up() -> bool:
    try:
        return api.get("/api/jobs", timeout=5).status_code == 200
    except httpx.HTTPError:
        return False


def ensure_server():
    if server_up():
        return
    DATA.mkdir(parents=True, exist_ok=True)
    print(f"Starting PeakCut server on {BASE} (log: {LOG}) ...")
    log = LOG.open("ab")
    proc = subprocess.Popen([sys.executable, "-m", "studio.server"], cwd=ROOT, stdout=log, stderr=log,
                            start_new_session=True, env={**os.environ, "PEAKCUT_DATA": str(DATA)})
    (DATA / "server.pid").write_text(str(proc.pid))
    for _ in range(180):
        if server_up():
            return
        time.sleep(1)
    die(f"the server did not start; see {LOG}")


def check_answer(r, what):
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = r.text[:300]
        die(f"{what} failed ({r.status_code}): {detail}")
    return r.json()


def clip_path(job_id, name) -> Path:
    hits = list((DATA / "users").glob(f"*/jobs/{job_id}/clips/{name}"))
    return hits[0] if hits else None


def show_job(job):
    print(f"\n{job['id']}  [{job['status']}]  {job.get('title') or job['source'].get('name', '')}")
    if job.get("error"):
        print(f"  error: {job['error']}")
    for c in job.get("clips", []):
        p = clip_path(job["id"], c.get("file") or "") if c.get("file") else None
        dur = (c.get("end", 0) or 0) - (c.get("start", 0) or 0)
        print(f"  - {c['id']}  score {c.get('score', '?')}  {dur:.0f}s  [{c.get('status')}]  {c.get('title') or c.get('hook') or ''}")
        if p:
            print(f"      file: {p}")


def wait(job_id):
    last = ""
    while True:
        job = check_answer(api.get(f"/api/jobs/{job_id}"), "Reading the job")
        line = f"[{job['status']}] {job.get('stage') or ''} {job.get('progress', '') if isinstance(job.get('progress'), (int, float)) else ''}".strip()
        if line != last:
            print(time.strftime("%H:%M:%S"), line, flush=True)
            last = line
        if job["status"] in ("done", "error", "failed", "cancelled"):
            return job
        time.sleep(5)


# ------------------------------------------------------------------ YouTube
def youtube_account():
    missing = [k for k in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN") if not os.environ.get(k, "").strip()]
    if missing:
        die("set these environment variables to upload: " + ", ".join(missing))
    return {"id": "yt_env", "platform": "youtube", "name": "YouTube (from environment)",
            "refresh_token": os.environ["YOUTUBE_REFRESH_TOKEN"].strip(), "access_token": "", "expires": 0}


def youtube_channel_name(acc):
    sys.path.insert(0, str(ROOT))
    from studio import accounts
    with _as_owner():
        tok = accounts._yt_token(acc)
    r = httpx.get("https://www.googleapis.com/youtube/v3/channels", params={"part": "snippet", "mine": "true"},
                  headers={"Authorization": f"Bearer {tok}"}, timeout=30)
    r.raise_for_status()
    items = r.json().get("items") or []
    return items[0]["snippet"]["title"] if items else None


def _as_owner():
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("PEAKCUT_DATA", str(DATA))
    from studio import auth, ctx
    return ctx.as_user(auth.local_user().id)


def upload(job, clip_ids, privacy):
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("PEAKCUT_DATA", str(DATA))
    from studio import accounts
    acc = youtube_account()
    clips = [c for c in job["clips"] if c.get("status") == "done" and (not clip_ids or c["id"] in clip_ids)]
    if not clips:
        die("no finished clips to upload")
    for c in clips:
        path = clip_path(job["id"], c["file"])
        title = c.get("title") or c.get("hook") or "Clip"
        tags = c.get("hashtags", [])
        desc = "\n\n".join(x for x in (c.get("description", ""), " ".join("#" + h for h in tags)) if x) + "\n\n#Shorts"
        print(f"Uploading {c['id']} ({privacy}): {title}")
        with _as_owner():
            vid, url = accounts.youtube_upload(acc, path, title, desc, tags, privacy,
                                               lang=(job.get("lang") or "en")[:2], recorded=float(job.get("created") or 0))
        print(f"  -> {url}")


# ------------------------------------------------------------------ commands
def cmd_check(_a):
    ok = True
    for tool in ("ffmpeg", "ffprobe"):
        found = subprocess.run(["which", tool], capture_output=True, text=True).stdout.strip()
        print(f"{tool:24} {found or 'MISSING'}")
        ok &= bool(found)
    for k in ("PEAKCUT_AI_PROVIDER", "PEAKCUT_AI_MODELS", "PEAKCUT_AI_KEY", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"):
        print(f"{k:24} {'set' if os.environ.get(k, '').strip() else 'not set'}")
    ensure_server()
    try:
        r = api.post("/api/ai/test", json={}, timeout=400)
    except httpx.TimeoutException:
        r = httpx.Response(504, text="the AI did not answer within 400 seconds")
    print(f"{'AI test':24} {'OK' if r.status_code < 400 else 'FAILED: ' + r.text[:300]}")
    ok &= r.status_code < 400
    if all(os.environ.get(k) for k in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")):
        try:
            print(f"{'YouTube channel':24} {youtube_channel_name(youtube_account())}")
        except Exception as e:  # noqa: BLE001
            print(f"{'YouTube channel':24} FAILED: {e}")
            ok = False
    sys.exit(0 if ok else 1)


def cmd_clip(a):
    ensure_server()
    opts = {"max_clips": a.clips, "style": a.style, "layout": a.layout, "lang": a.lang, "quality": a.quality}
    if a.auto:
        opts.update(auto_count=True, auto_len=True)
    else:
        opts.update(min_len=a.min_len, max_len=a.max_len)
    if a.ask:
        opts["ask"] = a.ask
    if a.start is not None:
        opts["range_start"] = a.start
    if a.end is not None:
        opts["range_end"] = a.end
    src = a.source
    if Path(src).is_file():
        with open(src, "rb") as f:
            job = check_answer(api.post("/api/upload", files={"file": (Path(src).name, f)},
                                        data={"options": json.dumps(opts)}, timeout=3600), "Uploading the file")
    else:
        job = check_answer(api.post("/api/jobs", json={"url": src, "options": opts}), "Starting the video")
    print(f"Job {job['id']} started.")
    job = wait(job["id"])
    show_job(job)
    if job["status"] != "done":
        sys.exit(1)
    if a.upload:
        upload(job, None, a.privacy)
    else:
        print(f"\nNothing uploaded. To post: python peakcut_cli.py upload {job['id']} [clip ids] --privacy public")


def cmd_stop(_a):
    """Stop the background server (it reads the keys when it starts: stop it after changing them)."""
    pid_file = DATA / "server.pid"
    if not pid_file.exists():
        print("No server started by this script.")
        return
    try:
        os.kill(int(pid_file.read_text()), 15)
        print("Server stopped.")
    except (ProcessLookupError, ValueError):
        print("Server was not running.")
    pid_file.unlink(missing_ok=True)


def cmd_list(_a):
    ensure_server()
    for j in check_answer(api.get("/api/jobs"), "Listing"):
        show_job(j)


def cmd_upload(a):
    ensure_server()
    job = check_answer(api.get(f"/api/jobs/{a.job}"), "Reading the job")
    upload(job, set(a.clip_ids), a.privacy)


def main():
    p = argparse.ArgumentParser(description="PeakCut from the command line")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check").set_defaults(fn=cmd_check)
    c = sub.add_parser("clip", help="clip a link or a video file")
    c.add_argument("source")
    c.add_argument("--clips", type=int, default=6, help="how many clips (default 6)")
    c.add_argument("--auto", action="store_true", help="let the AI decide how many clips and how long")
    c.add_argument("--min-len", type=int, default=15)
    c.add_argument("--max-len", type=int, default=60)
    c.add_argument("--style", default="bounce", help="caption style")
    c.add_argument("--layout", default="blur", help="9:16 layout")
    c.add_argument("--lang", default="en", help="language spoken")
    c.add_argument("--quality", type=int, default=720)
    c.add_argument("--start", type=float, help="only clip from this second")
    c.add_argument("--end", type=float, help="only clip up to this second")
    c.add_argument("--ask", help="tell the AI what to look for")
    c.add_argument("--upload", action="store_true", help="upload the clips to YouTube when done")
    c.add_argument("--privacy", default="private", choices=("private", "unlisted", "public"))
    c.set_defaults(fn=cmd_clip)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    sub.add_parser("stop", help="stop the background server (do this after changing keys)").set_defaults(fn=cmd_stop)
    u = sub.add_parser("upload", help="upload clips of a finished video to YouTube")
    u.add_argument("job")
    u.add_argument("clip_ids", nargs="*", help="only these clips (default: all)")
    u.add_argument("--privacy", default="private", choices=("private", "unlisted", "public"))
    u.set_defaults(fn=cmd_upload)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
