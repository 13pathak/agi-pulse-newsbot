"""PC downloads: the owner's PC fetches the YouTube videos that GitHub's servers may not.

YouTube refuses downloads from GitHub and the cookies that get around it die within a day. A
home connection needs no cookies. So the work is split, and passed along through a DRAFT
release of this repository, which only people with push access can see:

  GitHub: picks the clip, leaves a job  ──►  PC, every 10 minutes: downloads, uploads the
  video, starts the "Telegram requests" workflow  ──►  GitHub: cuts, subtitles, sends

The keys for Gemini and Telegram stay on GitHub. The PC uses its GitHub CLI login (`gh`).
A job is claimed by deleting it, which only one run can do, so a clip is never sent twice.

  python pc_downloads.py --work          on the PC: do the waiting jobs (the scheduled task)
  python pc_downloads.py --list          show what is waiting
  python pc_downloads.py --resume KEY    on GitHub: finish one job
  python pc_downloads.py --expire        on GitHub: finish jobs the PC never got to, without video

Setup and removal: PC_DOWNLOADS.md.
"""
import argparse
import html
import json
import logging
import logging.handlers
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

import podcast_clips as pc

log = logging.getLogger("pc_downloads")

ROOT = Path(__file__).resolve().parent
API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"
TAG = "pc-downloads"
TITLE = "PC downloads (private hand-off, never publish)"
KEY = re.compile(r"(demo|podcast)-([A-Za-z0-9_-]{11})")
DEFAULTS = {"enabled": False, "wait_hours": 12}
MAX_JOBS = 3                 # per visit, so a pile of jobs isn't a burst of downloads
MAX_TRIES = 3                # visits before a job is finished without its video
RETRY_START = timedelta(minutes=20)   # a job still here this long after its upload: start it again
ORPHAN_AGE = timedelta(days=1)
REST = timedelta(hours=3)    # after YouTube limits this connection, which is also the owner's own
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # no console flash from the scheduled task


# YouTube refusing this connection, not this video: stop, and rest.
BLOCKED = (pc.RateLimited, pc.SignInRequired)


class StoreError(Exception):
    """GitHub couldn't be reached or refused."""


# ───────────────────────── the draft release ─────────────────────────

class Store:
    """Files in the draft release. Names: job-<key>.json and video-<key>-<start>.mp4."""

    def __init__(self, repo: str, token: str, http=requests):
        self.repo, self.http, self._release = repo, http, None
        self.headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}

    def call(self, method: str, url: str, allow: tuple = (), headers: dict | None = None, timeout=(10, 60), **kwargs):
        if url.startswith("/"):
            url = f"{API}/repos/{self.repo}{url}"
        try:
            r = self.http.request(method, url, headers={**self.headers, **(headers or {})}, timeout=timeout, **kwargs)
        except requests.RequestException as e:
            raise StoreError(f"GitHub: {type(e).__name__}") from e
        if not r.ok and r.status_code not in allow:
            raise StoreError(f"GitHub answered HTTP {r.status_code} to {method} {url.split('?')[0].split('/')[-1]}")
        return r

    def release(self) -> int:
        if self._release is None:
            found = [r for r in self.call("GET", "/releases?per_page=100").json() if r.get("tag_name") == TAG]
            if any(not r["draft"] for r in found):
                # Published, its files would be public: other people's videos, for anyone to download.
                raise StoreError(f"the {TAG} release has been published; make it a draft again or delete it")
            self._release = found[0]["id"] if found else self.call("POST", "/releases", json={
                "tag_name": TAG, "name": TITLE, "draft": True,
                "body": "Temporary files between the owner's PC and GitHub Actions. See PC_DOWNLOADS.md. "
                        "Keep this a draft."}).json()["id"]
        return self._release

    def files(self) -> list[dict]:
        found = self.call("GET", f"/releases/{self.release()}/assets?per_page=100").json()
        return [f for f in found if f.get("state") == "uploaded"]

    def put(self, name: str, content, kind: str) -> None:
        """Upload bytes or an open file, replacing a file of the same name."""
        for old in self.call("GET", f"/releases/{self.release()}/assets?per_page=100").json():
            if old["name"] == name:      # also a half-finished upload, which would block the name
                self.delete(old)
        self.call("POST", f"{UPLOADS}/repos/{self.repo}/releases/{self.release()}/assets?name={name}",
                  data=content, headers={"Content-Type": kind}, timeout=(10, 900))

    def read(self, file: dict, target: Path | None = None) -> bytes | Path:
        r = self.call("GET", f"/releases/assets/{file['id']}", headers={"Accept": "application/octet-stream"},
                      stream=target is not None, timeout=(10, 300))
        if target is None:
            return r.content
        try:
            with open(target, "wb") as out:
                for chunk in r.iter_content(1 << 20):
                    out.write(chunk)
        except requests.RequestException as e:
            raise StoreError(f"GitHub: {type(e).__name__}") from e
        return target

    def delete(self, file: dict) -> bool:
        """True if this call removed it, False if it was already gone."""
        return self.call("DELETE", f"/releases/assets/{file['id']}", allow=(404,)).status_code == 204

    def start(self, key: str) -> None:
        """Have GitHub finish this job. Safe to repeat: only one run can claim it."""
        video = KEY.fullmatch(key).group(2)
        self.call("POST", "/actions/workflows/telegram.yml/dispatches", json={"ref": "main", "inputs": {
            "url": f"https://www.youtube.com/watch?v={video}", "mode": f"pc:{key}"}})


def job_key(file: dict) -> str:
    name = file["name"]
    key = name[4:-5] if name.startswith("job-") and name.endswith(".json") else ""
    return key if KEY.fullmatch(key) else ""


def videos_of(files: list[dict], key: str) -> dict[int, dict]:
    """{section start: file} for one job."""
    pattern = re.compile(rf"video-{re.escape(key)}-(\d+)\.mp4")
    return {int(m.group(1)): f for f in files if (m := pattern.fullmatch(f["name"]))}


def age(file: dict, now: datetime) -> timedelta:
    return now - datetime.fromisoformat(file["created_at"].replace("Z", "+00:00"))


# ───────────────────────── GitHub's side ─────────────────────────

def settings(config: dict) -> dict:
    return {**DEFAULTS, **(config.get("pc_downloads") or {})}


def enabled(config: dict) -> bool:
    """On GitHub only: elsewhere there is no GITHUB_TOKEN, and downloads work directly."""
    return bool(settings(config)["enabled"] and os.environ.get("GITHUB_TOKEN") and os.environ.get("GITHUB_REPOSITORY"))


def github_store() -> Store:
    return Store(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])


def ask(kind: str, video_id: str, sections: list[tuple[float, float]], payload: dict, whole: bool = False,
        store: Store | None = None) -> None:
    """Leave a job for the PC. `payload` is what resume() needs to carry on where this run stopped.
    Raises StoreError only when no job was left, so the caller may then send something itself."""
    store, key = store or github_store(), f"{kind}-{video_id}"
    for old in videos_of(store.files(), key).values():
        store.delete(old)
    job = json.dumps({"whole": whole, "sections": sections, "payload": payload}, ensure_ascii=False)
    try:
        store.put(f"job-{key}.json", job.encode("utf-8"), "application/json")
    except StoreError as e:
        # The answer got lost, but the job may be there: sending now too would send it twice.
        try:
            left = any(job_key(f) == key for f in store.files())
        except StoreError:
            left = True
        if not left:
            raise
        log.warning("%s: %s, but the job may have been left; not sending it from here", key, e)
        return
    log.info("left %s for the PC to download", key)


def resume(key: str, store: Store | None = None) -> int:
    """Finish a job: with the video the PC uploaded, or without one if it couldn't."""
    if not KEY.fullmatch(key):
        log.error("not a job: %s", key)
        return 2
    store = store or github_store()
    files = store.files()
    job_file = next((f for f in files if job_key(f) == key), None)
    job = json.loads(store.read(job_file)) if job_file else None
    if not job or not store.delete(job_file):      # deleting it is the claim: one run gets True
        log.info("%s was already taken by another run", key)
        return 0
    with tempfile.TemporaryDirectory(prefix="pc-") as tmp:
        for start, file in videos_of(files, key).items():
            try:
                store.read(file, Path(tmp) / f"section-{start}.mp4")
                store.delete(file)
            except StoreError as e:
                log.warning("%s: %s", file["name"], e)
        arrived = any(Path(tmp).iterdir())
        problem = "" if arrived else job.get("problem") or "your PC was off or offline"
        log.info("%s: %s", key, "video received" if arrived else problem)
        pc.PROVIDED = Path(tmp)
        return FINISH[key.split("-")[0]](job["payload"], problem)


def finish_demo(payload: dict, problem: str) -> int:
    import launch_demos as ld
    return ld.finish(payload["video"], payload["pick"], problem=problem)


def finish_podcast(payload: dict, problem: str) -> int:
    import newsbot as nb
    result, token, chat_id = payload["result"], os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"]
    notify = lambda message: nb.send_telegram(token, chat_id, html.escape(message), [])
    problem = problem or (f"this machine is missing {missing}" if (missing := pc.tools_ready()) else "")
    if problem:
        notify(f"⚠️ No video clips for {result['title'][:100]}: {problem}. The moments sent earlier are still usable.")
        return 0
    sent = pc.send_clips(result, token, chat_id, None, notify)
    log.info("%d of %d clip(s) sent", sent, len(result["moments"]))
    return 0


FINISH = {"demo": finish_demo, "podcast": finish_podcast}


def expire(config: dict, store: Store | None = None, now: datetime | None = None) -> int:
    """Jobs the PC never got to are finished without video, so their posts aren't lost."""
    store, now = store or github_store(), now or datetime.now(timezone.utc)
    files = store.files()
    keys = {job_key(f): f for f in files if job_key(f)}
    for key, file in keys.items():
        if age(file, now) > timedelta(hours=settings(config)["wait_hours"]):
            log.info("%s waited too long for the PC", key)
            store.start(key)
    for file in files:       # a video whose job was finished while it was still uploading
        if file["name"].startswith("video-") and age(file, now) > ORPHAN_AGE \
                and not any(file in videos_of(files, key).values() for key in keys):
            store.delete(file)
    return 0


# ───────────────────────── the PC's side ─────────────────────────

def home() -> Path:
    """The bot's folder on this PC: outside OneDrive, so nothing in it syncs."""
    folder = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "agi-pulse-newsbot"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def output_of(*cmd: str) -> str:
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=30, cwd=ROOT, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise StoreError(f"{cmd[0]}: {type(e).__name__}") from e
    if done.returncode != 0 or not done.stdout.strip():
        raise StoreError(f"`{' '.join(cmd)}` failed: is it installed and logged in?")
    return done.stdout.strip()


def pc_store() -> Store:
    remote = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$", output_of("git", "remote", "get-url", "origin"))
    if not remote:
        raise StoreError("this folder's git remote isn't a GitHub repository")
    return Store(remote.group(1), output_of("gh", "auth", "token"))   # kept in memory only


def console_python() -> str:
    """The scheduled task runs pythonw.exe, whose children would each open a console window."""
    python = Path(sys.executable)
    return str(python.with_name("python.exe")) if python.name.lower() == "pythonw.exe" else str(python)


def quiet_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run([console_python(), *cmd[1:]], creationflags=NO_WINDOW, encoding="utf-8", errors="replace",
                          env={**os.environ, "PYTHONUTF8": "1"}, **kwargs)


def update_yt_dlp(notes: dict, now: datetime) -> bool:
    """YouTube changes often and an old yt-dlp is the usual cause of a failure. At most once a day,
    and only in the downloader's own environment (pc_downloads_task.ps1)."""
    if sys.prefix == sys.base_prefix or notes.get("updated") == now.date().isoformat():
        return False
    notes["updated"] = now.date().isoformat()
    log.info("updating yt-dlp")
    done = quiet_run([sys.executable, "-m", "pip", "install", "-q", "-U", "--disable-pip-version-check",
                      "yt-dlp[default]"], capture_output=True, timeout=300)
    return done.returncode == 0


def fetch(video_id: str, sections: list, whole: bool, folder: Path) -> tuple[dict[int, Path], str]:
    """Download sections. Returns what arrived and the last problem; a block is raised."""
    got, problem = {}, ""
    for start, end in sections:
        try:
            got[int(start)] = pc.download(video_id, start, end, folder, None, run=quiet_run, whole=whole)
        except BLOCKED:
            raise
        except pc.ClipError as e:
            problem = str(e)
    return got, problem


def do_job(key: str, file: dict, files: list[dict], store: Store, notes: dict, now: datetime) -> None:
    uploaded = videos_of(files, key)
    job = json.loads(store.read(file))
    missing = [s for s in job["sections"] if int(s[0]) not in uploaded]
    if job.get("problem") or not missing:
        # Handed over already. GitHub normally claims it within a minute or two.
        if min(age(f, now) for f in [file, *uploaded.values()]) > RETRY_START:
            log.info("%s: starting GitHub again", key)
            store.start(key)
        return
    video_id, whole = KEY.fullmatch(key).group(2), bool(job.get("whole"))
    with tempfile.TemporaryDirectory(prefix="pc-") as tmp:
        got, problem = fetch(video_id, missing, whole, Path(tmp))
        if len(got) < len(missing) and update_yt_dlp(notes, now):
            got, problem = fetch(video_id, missing, whole, Path(tmp))
        for start, path in list(got.items()):
            began, size = time.monotonic(), path.stat().st_size / 1e6
            try:
                with open(path, "rb") as video:
                    store.put(f"video-{key}-{start}.mp4", video, "video/mp4")
            except StoreError as e:     # counts as a try, or it would be downloaded again all day
                del got[start]
                problem = f"the upload of {size:.0f} MB failed: {e}"
                continue
            log.info("%s: uploaded %.0f MB in %.0fs", key, size, time.monotonic() - began)
    tries = notes.setdefault("tries", {})
    if len(got) < len(missing):
        tries[key] = tries.get(key, 0) + 1
        if tries[key] < MAX_TRIES:
            log.warning("%s: %s; trying again next time", key, problem)
            return
        log.warning("%s: going on without what's missing (%s)", key, problem)
        store.put(file["name"], json.dumps({**job, "problem": f"your PC couldn't download it ({problem})"},
                                           ensure_ascii=False).encode("utf-8"), "application/json")
    store.start(key)
    tries.pop(key, None)
    log.info("%s: handed to GitHub", key)


def work(store: Store | None = None, now: datetime | None = None, notes_path: Path | None = None) -> int:
    """One visit by the scheduled task: do the waiting jobs, oldest first."""
    now, notes_path = now or datetime.now(timezone.utc), notes_path or home() / "pc_downloads.json"
    try:
        notes = json.loads(notes_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        notes = {}
    if notes.get("rest_until", "") > now.isoformat():
        return 0
    code = 0
    try:
        store = store or pc_store()
        files = store.files()
        jobs = sorted((f for f in files if job_key(f)), key=lambda f: f["created_at"])
        for file in jobs[:MAX_JOBS]:
            try:
                do_job(job_key(file), file, files, store, notes, now)
            except StoreError as e:        # one job's trouble must not stop the others
                log.warning("%s: %s", job_key(file), e)
                code = 1
    except BLOCKED as e:
        notes["rest_until"] = (now + REST).isoformat()
        log.warning("%s; leaving YouTube alone for %d hours", e, REST.seconds // 3600)
        code = 1
    except StoreError as e:
        log.warning("%s", e)
        code = 1
    before = notes_path.read_text(encoding="utf-8") if notes_path.exists() else "{}"
    if json.dumps(notes) != before:
        notes_path.write_text(json.dumps(notes), encoding="utf-8")
    return code


def show(store: Store | None = None, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    files = (store or pc_store()).files()
    for f in files:
        print(f"{f['name']:44} {f['size'] / 1e6:7.1f} MB  {age(f, now).total_seconds() / 60:5.0f} min old")
    print(f"{sum(bool(job_key(f)) for f in files)} job(s) waiting")
    return 0


# ───────────────────────── command line ─────────────────────────

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--work", action="store_true", help="on the PC: do the waiting jobs")
    what.add_argument("--list", action="store_true", help="show what is waiting")
    what.add_argument("--resume", metavar="KEY", help="on GitHub: finish one job")
    what.add_argument("--expire", action="store_true", help="on GitHub: finish jobs the PC never got to")
    args = ap.parse_args(argv)
    handlers = [logging.StreamHandler()] if sys.stderr else []     # pythonw.exe has no stderr
    if args.work:
        handlers.append(logging.handlers.RotatingFileHandler(home() / "pc_downloads.log", maxBytes=200_000,
                                                             backupCount=1, encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)
    try:
        if args.work:
            return work()
        if args.list:
            return show()
        if args.resume:
            return resume(args.resume)
        import newsbot as nb
        config = nb.load_config()
        return expire(config) if enabled(config) else 0
    except StoreError as e:
        log.error("%s", e)
        return 1
    except Exception:
        log.exception("unexpected failure")
        return 1


if __name__ == "__main__":
    sys.exit(main())
