"""Offline checks for PC downloads: the hand-off, claiming a job once, retries and expiry."""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import launch_demos as ld
import newsbot as nb
import pc_downloads as pcd
import podcast_clips as pc
import podcast_moments as pm

NOW = datetime(2026, 12, 27, 6, 0, tzinfo=timezone.utc)
VID = "-qR0Xiu_CDo"          # a real shape: ids can start with a dash
DEMO, PODCAST = f"demo-{VID}", f"podcast-{VID}"


class Reply:
    def __init__(self, status=200, data=None, content=b""):
        self.status_code, self.ok, self._data, self.content = status, status < 300, data, content

    def json(self):
        return self._data

    def iter_content(self, size):
        yield self.content


class FakeGitHub:
    """Stands in for requests: one repository with releases, their files and workflow starts."""

    def __init__(self, releases=None):
        self.releases = releases if releases is not None else [{"id": 1, "tag_name": pcd.TAG, "draft": True}]
        self.files, self.started, self.now, self.down = {}, [], NOW, False

    def request(self, method, url, headers=None, data=None, json=None, **kwargs):
        assert headers["Authorization"] == "Bearer secret"
        if self.down:
            raise requests.ConnectionError()
        path = url.split("/repos/o/r")[1]
        if path.startswith("/releases?"):
            return Reply(data=self.releases)
        if method == "POST" and path == "/releases":
            self.releases.append({"id": 2, **json})
            return Reply(201, self.releases[-1])
        if method == "POST" and "/assets?name=" in path:
            assert url.startswith(pcd.UPLOADS)
            name = path.split("name=")[1]
            assert name not in [f["name"] for f in self.files.values()], "GitHub refuses a second file of one name"
            number = max(self.files, default=0) + 1
            content = data if isinstance(data, bytes) else data.read()
            self.files[number] = {"id": number, "name": name, "state": "uploaded", "size": len(content),
                                  "content": content, "created_at": self.now.strftime("%Y-%m-%dT%H:%M:%SZ")}
            return Reply(201)
        if method == "GET" and path.endswith("/assets?per_page=100"):
            return Reply(data=list(self.files.values()))
        if path.startswith("/releases/assets/"):
            number = int(path.rsplit("/", 1)[1])
            if number not in self.files:
                return Reply(404)
            return Reply(204) if method == "DELETE" and self.files.pop(number) else Reply(content=self.files[number]["content"])
        if path.endswith("/telegram.yml/dispatches"):
            self.started.append(json["inputs"])
            return Reply(204)
        raise AssertionError((method, path))

    def names(self):
        return sorted(f["name"] for f in self.files.values())


@pytest.fixture(autouse=True)
def no_leftovers(monkeypatch):
    monkeypatch.setattr(pc, "PROVIDED", None)


def store(github):
    return pcd.Store("o/r", "secret", github)


def ask_demo(github, sections=((0, 90),), whole=True):
    pcd.ask("demo", VID, [list(s) for s in sections], {"video": {"id": VID}, "pick": {"start": 3}}, whole, store(github))


def downloads(monkeypatch, result=b"video"):
    """Replace yt-dlp. `result` is the file's bytes, or an exception to raise."""
    calls = []

    def download(video_id, start, end, folder, cookies, run=None, whole=False):
        calls.append((video_id, start, end, whole))
        if isinstance(result, Exception):
            raise result
        path = Path(folder) / f"section-{int(start)}.mp4"
        path.write_bytes(result)
        return path
    monkeypatch.setattr(pc, "download", download)
    monkeypatch.setattr(pcd, "update_yt_dlp", lambda *a: False)
    return calls


def visit(github, tmp_path, now=NOW):
    github.now = now
    return pcd.work(store(github), now, tmp_path / "notes.json")


# ───────────────────────── the release ─────────────────────────

def test_a_published_release_is_never_used():
    github = FakeGitHub([{"id": 1, "tag_name": pcd.TAG, "draft": False}])
    with pytest.raises(pcd.StoreError, match="published"):
        ask_demo(github)
    assert github.files == {}


def test_the_draft_is_created_when_missing():
    github = FakeGitHub([{"id": 9, "tag_name": "v1", "draft": False}])
    ask_demo(github)
    assert github.releases[-1]["draft"] is True and github.names() == [f"job-{DEMO}.json"]


def test_asking_twice_replaces_the_job_and_old_videos():
    github = FakeGitHub()
    ask_demo(github)
    store(github).put(f"video-{DEMO}-0.mp4", b"old", "video/mp4")
    ask_demo(github)
    assert github.names() == [f"job-{DEMO}.json"]


@pytest.mark.parametrize("stored, reachable, left", [(True, True, True), (False, False, True), (False, True, False)])
def test_a_lost_answer_never_leads_to_a_second_message(monkeypatch, stored, reachable, left):
    """ask() may raise only when there is no job: the caller then sends a message itself."""
    github = FakeGitHub()
    mine, real_put = store(github), pcd.Store.put

    def put(self, *args):
        if stored:
            real_put(self, *args)
        github.down = not reachable
        raise pcd.StoreError("GitHub: ReadTimeout")
    monkeypatch.setattr(pcd.Store, "put", put)
    if left:
        pcd.ask("demo", VID, [[0, 90]], {}, True, mine)
    else:
        with pytest.raises(pcd.StoreError):
            pcd.ask("demo", VID, [[0, 90]], {}, True, mine)


# ───────────────────────── the PC ─────────────────────────

def test_the_pc_downloads_uploads_and_starts_github(monkeypatch, tmp_path):
    github, calls = FakeGitHub(), downloads(monkeypatch)
    ask_demo(github)
    assert visit(github, tmp_path) == 0
    assert calls == [(VID, 0, 90, True)]
    assert github.names() == [f"job-{DEMO}.json", f"video-{DEMO}-0.mp4"]
    assert github.started == [{"url": f"https://www.youtube.com/watch?v={VID}", "mode": f"pc:{DEMO}"}]


def test_a_job_handed_over_is_not_downloaded_again_but_a_lost_start_is_repeated(monkeypatch, tmp_path):
    github, calls = FakeGitHub(), downloads(monkeypatch)
    ask_demo(github)
    visit(github, tmp_path)
    visit(github, tmp_path, NOW + timedelta(minutes=10))
    assert len(calls) == 1 and len(github.started) == 1
    visit(github, tmp_path, NOW + timedelta(minutes=30))
    assert len(calls) == 1 and len(github.started) == 2


def test_three_failed_visits_give_the_job_back_with_the_reason(monkeypatch, tmp_path):
    github = FakeGitHub()
    downloads(monkeypatch, pc.ClipError("Video unavailable"))
    ask_demo(github)
    for n in range(2):
        visit(github, tmp_path, NOW + timedelta(minutes=10 * n))
        assert github.started == []
    visit(github, tmp_path, NOW + timedelta(minutes=20))
    assert len(github.started) == 1
    job = json.loads(next(iter(github.files.values()))["content"])
    assert "Video unavailable" in job["problem"] and job["payload"]["video"]["id"] == VID


def test_an_old_yt_dlp_is_updated_and_tried_again_at_once(monkeypatch, tmp_path):
    github = FakeGitHub()
    calls = downloads(monkeypatch, pc.ClipError("nsig extraction failed"))

    def update(notes, now):
        downloads(monkeypatch)
        return True
    monkeypatch.setattr(pcd, "update_yt_dlp", update)
    ask_demo(github)
    visit(github, tmp_path)
    assert len(calls) == 1 and len(github.started) == 1


def test_updates_happen_once_a_day_and_never_outside_the_own_environment(monkeypatch):
    ran = []
    monkeypatch.setattr(pcd, "quiet_run", lambda cmd, **k: ran.append(cmd) or type("Done", (), {"returncode": 0}))
    monkeypatch.setattr(sys, "prefix", sys.base_prefix)
    assert not pcd.update_yt_dlp({}, NOW) and ran == []
    monkeypatch.setattr(sys, "prefix", "somewhere/venv")
    notes = {}
    assert pcd.update_yt_dlp(notes, NOW) and not pcd.update_yt_dlp(notes, NOW)
    assert len(ran) == 1 and pcd.update_yt_dlp(notes, NOW + timedelta(days=1))


@pytest.mark.parametrize("block", [pc.RateLimited("HTTP 429"), pc.SignInRequired("YouTube asked to sign in")])
def test_a_block_ends_the_visit_and_leaves_youtube_alone_for_hours(monkeypatch, tmp_path, block):
    github = FakeGitHub()
    ask_demo(github)
    pcd.ask("podcast", VID, [[0, 60], [100, 160]], {}, store=store(github))
    calls = downloads(monkeypatch, block)
    monkeypatch.setattr(pcd, "update_yt_dlp", lambda *a: pytest.fail("an update doesn't help here"))
    visit(github, tmp_path)
    visit(github, tmp_path, NOW + timedelta(minutes=10))
    assert len(calls) == 1 and github.started == []          # one refusal, then silence
    calls = downloads(monkeypatch)
    visit(github, tmp_path, NOW + timedelta(hours=4))
    assert len(calls) == 3 and len(github.started) == 2      # and then both jobs are done


def test_failed_uploads_do_not_download_the_video_all_day(monkeypatch, tmp_path):
    github, calls = FakeGitHub(), downloads(monkeypatch)
    ask_demo(github)
    real_put = pcd.Store.put

    def put(self, name, *args):
        if name.startswith("video-"):
            raise pcd.StoreError("GitHub: ReadTimeout")
        real_put(self, name, *args)
    monkeypatch.setattr(pcd.Store, "put", put)
    for n in range(8):
        visit(github, tmp_path, NOW + timedelta(minutes=10 * n))
    assert len(calls) == pcd.MAX_TRIES
    assert "upload" in json.loads(next(iter(github.files.values()))["content"])["problem"] and github.started


def test_only_missing_sections_are_downloaded_again(monkeypatch, tmp_path):
    github = FakeGitHub()
    pcd.ask("podcast", VID, [[0, 60], [100, 160]], {}, store=store(github))
    store(github).put(f"video-{PODCAST}-0.mp4", b"video", "video/mp4")
    calls = downloads(monkeypatch)
    visit(github, tmp_path)
    assert calls == [(VID, 100, 160, False)] and len(github.started) == 1


def test_a_partly_downloaded_podcast_goes_on_with_what_there_is(monkeypatch, tmp_path):
    github, good = FakeGitHub(), downloads(monkeypatch)
    works = pc.download
    monkeypatch.setattr(pc, "download", lambda vid, start, *a, **k: works(vid, start, *a, **k) if start == 0
                        else (_ for _ in ()).throw(pc.ClipError("stalled")))
    pcd.ask("podcast", VID, [[0, 60], [100, 160]], {}, store=store(github))
    for n in range(3):
        visit(github, tmp_path, NOW + timedelta(minutes=10 * n))
    assert len(good) == 1 and len(github.started) == 1
    visit(github, tmp_path, NOW + timedelta(minutes=30))
    assert len(good) == 1 and len(github.started) == 1       # handed over: not downloaded again


def test_github_being_down_is_quiet_and_keeps_the_job(monkeypatch, tmp_path):
    github = FakeGitHub()
    downloads(monkeypatch)
    ask_demo(github)
    github.down = True
    assert visit(github, tmp_path) == 1
    github.down = False
    assert visit(github, tmp_path) == 0 and len(github.started) == 1


def test_pythonw_children_use_the_console_python(monkeypatch):
    monkeypatch.setattr(sys, "executable", str(Path("env") / "pythonw.exe"))
    assert pcd.console_python() == str(Path("env") / "python.exe")


# ───────────────────────── GitHub finishing a job ─────────────────────────

def test_a_job_is_finished_exactly_once(monkeypatch, tmp_path):
    github, finished = FakeGitHub(), []
    downloads(monkeypatch)
    ask_demo(github)
    visit(github, tmp_path)

    def finish(payload, problem):
        finished.append((payload["pick"], problem, (pc.PROVIDED / "section-0.mp4").read_bytes()))
        return 0
    monkeypatch.setitem(pcd.FINISH, "demo", finish)
    assert pcd.resume(DEMO, store(github)) == 0
    assert pcd.resume(DEMO, store(github)) == 0          # a repeated start finds nothing to do
    assert finished == [({"start": 3}, "", b"video")]
    assert github.files == {}                            # and nothing is left lying around


def test_only_the_run_that_deletes_the_job_goes_on(monkeypatch):
    github = FakeGitHub()
    ask_demo(github)
    monkeypatch.setitem(pcd.FINISH, "demo", lambda *a: pytest.fail("sent twice"))
    mine = store(github)
    monkeypatch.setattr(mine, "delete", lambda file: False)     # another run was a moment faster
    assert pcd.resume(DEMO, mine) == 0


def test_without_a_video_the_job_is_finished_with_the_reason(monkeypatch):
    github, problems = FakeGitHub(), []
    ask_demo(github)
    monkeypatch.setitem(pcd.FINISH, "demo", lambda payload, problem: problems.append(problem) or 0)
    pcd.resume(DEMO, store(github))
    assert problems == ["your PC was off or offline"]


def test_bad_keys_are_refused():
    for key in ("demo-short", "other-abcdefghijk", "demo-abcdefghijk; rm -rf /", "../demo-abcdefghijk"):
        assert pcd.resume(key, store(FakeGitHub())) == 2


def test_provided_sections_replace_the_download(monkeypatch, tmp_path):
    ready, work = tmp_path / "ready", tmp_path / "work"
    ready.mkdir(), work.mkdir()
    (ready / "section-85.mp4").write_bytes(b"x")
    monkeypatch.setattr(pc, "PROVIDED", ready)
    no_run = lambda *a, **k: pytest.fail("downloaded")
    start, end = pc.section_of({"start": 100, "end": 140})
    assert pc.download(VID, start, end, work, None, no_run).read_bytes() == b"x"
    with pytest.raises(pc.ClipError, match="Your PC"):
        pc.download(VID, 500, 560, work, None, no_run)


def test_podcast_without_video_is_one_short_note(monkeypatch):
    sent = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "x")
    monkeypatch.setattr(nb, "send_telegram", lambda t, c, text, b: sent.append(text))
    pcd.finish_podcast({"result": {"title": "Ep <1>", "moments": [{}]}}, "your PC was off or offline")
    assert len(sent) == 1 and "Ep &lt;1&gt;" in sent[0] and "still usable" in sent[0]


def test_expiry_finishes_old_jobs_and_clears_orphans():
    github = FakeGitHub()
    github.now = NOW - timedelta(hours=13)
    ask_demo(github)
    github.now = NOW - timedelta(hours=2)
    pcd.ask("podcast", VID, [[0, 60]], {}, store=store(github))
    github.now = NOW - timedelta(days=2)
    store(github).put("video-demo-abcdefghijk-0.mp4", b"left over", "video/mp4")
    pcd.expire({"pc_downloads": {"wait_hours": 12}}, store(github), NOW)
    assert [s["mode"] for s in github.started] == [f"pc:{DEMO}"]
    assert github.names() == [f"job-{DEMO}.json", f"job-{PODCAST}.json"]


# ───────────────────────── who leaves jobs ─────────────────────────

def on_github(monkeypatch, enabled=True):
    asked = []
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GEMINI_API_KEY", "GITHUB_TOKEN"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(nb, "load_config", lambda *a: {"settings": {}, "pc_downloads": {"enabled": enabled}})
    monkeypatch.setattr(pcd, "ask", lambda kind, vid, sections, payload, whole=False: asked.append(
        (kind, vid, sections, json.loads(json.dumps(payload)), whole)))
    return asked


def test_a_demo_leaves_a_job_and_finishes_from_it(monkeypatch):
    asked = on_github(monkeypatch)
    video = {"id": VID, "title": "T", "channel": "Lab", "duration": 90, "description": ""}
    monkeypatch.setattr(pm, "episode_info", lambda *a: video)
    monkeypatch.setattr(ld, "choose_clip", lambda *a: {"start": 3.0, "end": 33.0})
    assert ld.run_one(f"https://youtu.be/{VID}") == 0
    (kind, vid, sections, payload, whole), = asked
    assert (kind, vid, sections, whole) == ("demo", VID, [(0, 90)], True)
    seen = {}
    monkeypatch.setattr(ld, "finish", lambda video, pick, problem: seen.update(video=video, pick=pick, problem=problem) or 0)
    pcd.finish_demo(payload, "")
    assert seen == {"video": video, "pick": {"start": 3.0, "end": 33.0}, "problem": ""}


def test_a_demo_the_pc_could_not_get_still_sends_the_post(monkeypatch):
    on_github(monkeypatch)
    texts = []
    monkeypatch.setattr(ld, "second_look", lambda video, pick, *a: {**pick, "check": ""})
    monkeypatch.setattr(ld, "make_clip", lambda *a: pytest.fail("there is no video to cut"))
    monkeypatch.setattr(nb, "send_telegram", lambda t, c, text, b: texts.append(text))
    video = {"id": VID, "title": "T", "channel": "Lab", "duration": 90, "description": ""}
    pick = {"start": 3.0, "end": 33.0, "caveat": "", "post": "Lab did it.\n\nVideo: Lab", "speech": "none", "captions": False}
    assert ld.finish(video, pick, problem="your PC was off or offline") == 0
    assert len(texts) == 1 and "No clip: your PC was off" in texts[0] and "Lab did it." in texts[0]


@pytest.mark.parametrize("enabled", [True, False])
def test_podcast_clips_leave_a_job_only_when_switched_on(monkeypatch, enabled):
    asked, cut = on_github(monkeypatch, enabled), []
    result = {"id": VID, "title": "T", "channel": "C", "moments": [{"start": 100, "end": 140}, {"start": 5, "end": 50}]}
    monkeypatch.setattr(pm, "find_moments", lambda *a: result)
    monkeypatch.setattr(pm, "render", lambda *a: ("text", []))
    monkeypatch.setattr(nb, "send_telegram", lambda *a: None)
    monkeypatch.setattr(pc, "tools_ready", lambda: "")
    monkeypatch.setattr(pc, "send_clips", lambda *a: cut.append(1) or 2)
    assert pm.main(["--url", f"https://youtu.be/{VID}", "--clips"]) == 0
    if enabled:
        assert asked == [("podcast", VID, [(85, 155), (0, 65)], {"result": result}, False)] and cut == []
    else:
        assert asked == [] and cut == [1]


def test_off_the_runner_downloads_stay_direct(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert not pcd.enabled({"pc_downloads": {"enabled": True}})


def test_the_workflow_hands_the_key_over_unchanged():
    text = (pcd.ROOT / ".github" / "workflows" / "telegram.yml").read_text(encoding="utf-8")
    assert '--resume "${MODE#pc:}"' in text and re.search(r"contents: write", text)
