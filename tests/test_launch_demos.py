"""Offline checks for launch demos: which uploads qualify, limits, the cut and the message."""
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import launch_demos as ld
import newsbot as nb
import podcast_clips as pc
import podcast_moments as pm
import podcast_watch as pw

NOW = datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc)
SETTINGS = {**ld.DEFAULTS, "enabled": True, "channels": [{"handle": "@Lab"}]}
VIDEO = {"id": "abcdefghijk", "title": "Introducing Robot 2", "channel": "Lab", "duration": 180,
         "description": "Robot 2 folds 30 shirts an hour."}
ANSWER = {"found": True, "start": "0:40", "end": "1:20", "shows": "A robot folds a shirt.", "caveat": "4x speed",
          "speech": "none", "captions": False, "score": 8, "post": "Lab showed Robot 2 folding 30 shirts an hour, at 4x speed."}


class Reply:
    def __init__(self, data=None, status=200):
        self._data, self.status_code, self.ok, self.text = data or {}, status, status < 300, ""

    def json(self):
        return self._data


def state():
    return pw.load_state(Path("missing.json"))


def demo(vid, score=8, channel="Lab", hours_ago=0.0):
    return {"id": vid, "title": vid, "channel": channel, "score": score,
            "queued": (NOW - timedelta(hours=hours_ago)).isoformat()}


# ───────────────────────── the watcher ─────────────────────────

def test_only_short_finished_videos_are_judged():
    videos = [{"id": "ok", "live": "none", "duration": 120}, {"id": "podcast", "live": "none", "duration": 3600},
              {"id": "live", "live": "live", "duration": 120}, {"id": "blink", "live": "none", "duration": 4}]
    assert [v["id"] for v in ld.right_length(videos, SETTINGS)] == ["ok"]


def test_a_video_is_never_both_a_demo_and_a_podcast():
    config = nb.load_config()
    assert ld.load_settings(config)["max_minutes"] < pw.load_config()["settings"]["min_minutes"]


def test_triage_and_queue_keep_only_good_demos(monkeypatch):
    monkeypatch.setattr(nb, "call_gemini", lambda *a: {"videos": [
        {"id": "good", "demo": True, "score": "9"}, {"id": "weak", "demo": True, "score": 5},
        {"id": "advert", "demo": False, "score": 9}, {"id": "odd", "demo": "yes", "score": 9}, "junk"]})
    videos = [{"id": i, "title": i, "channel": "Lab", "duration": 60, "description": ""}
              for i in ("good", "weak", "advert", "odd", "skipped")]
    s = state()
    ld.queue(s, videos, ld.triage(videos, "k", ["m"]), SETTINGS, NOW)
    assert [p["id"] for p in s["pending"]] == ["good"]
    assert "skipped" not in s["seen"] and "advert" in s["seen"]   # unanswered: judged again next run


def test_limits_per_day_per_channel_and_the_gap_between_clips():
    s = state()
    s["pending"] = [demo("a", 7), demo("b", 9), demo("c", 8), demo("other", 7, "Else"), demo("stale", 10, hours_ago=60)]
    first = ld.take_next(s, SETTINGS, NOW)
    assert first["id"] == "b" and "stale" not in [p["id"] for p in s["pending"]]
    ld.mark_started(s, first, NOW)
    assert ld.take_next(s, SETTINGS, NOW + timedelta(minutes=15)) is None      # too soon
    later = NOW + timedelta(minutes=46)
    second = ld.take_next(s, SETTINGS, later)
    assert second["id"] == "c"
    ld.mark_started(s, second, later)
    later += timedelta(minutes=46)
    assert ld.take_next(s, SETTINGS, later)["id"] == "other"                   # Lab has had its two
    s["daily"]["count"] = SETTINGS["max_per_day"]
    assert ld.take_next(s, SETTINGS, later) is None
    assert ld.take_next(s, SETTINGS, NOW + timedelta(days=1))["id"] == "a"     # a new day


def test_start_run_uses_demo_mode_and_never_risks_a_second_clip():
    sent = {}

    def post(url, json=None, **kwargs):
        sent.update(url=url, json=json)
        return Reply(status=204)
    assert ld.start_run("abcdefghijk", "t", "o/r", post=post)
    assert sent["url"].endswith("/telegram.yml/dispatches")
    assert sent["json"]["inputs"] == {"url": "https://www.youtube.com/watch?v=abcdefghijk", "mode": "demo"}
    assert not ld.start_run("abcdefghijk", "t", "o/r", post=lambda *a, **k: Reply(status=403))

    def fails(error):
        def post(*a, **k):
            raise error
        return post
    assert ld.start_run("abcdefghijk", "t", "o/r", post=fails(requests.ReadTimeout()))         # may have started
    assert not ld.start_run("abcdefghijk", "t", "o/r", post=fails(requests.ConnectTimeout()))  # never reached GitHub


def run_watch(monkeypatch, tmp_path, settings, verdict, **kwargs):
    started = []
    monkeypatch.setattr(nb, "load_config", lambda *a: {"settings": {}, "launch_demos": settings})
    for name in ("YOUTUBE_API_KEY", "GEMINI_API_KEY", "GITHUB_TOKEN", "GITHUB_REPOSITORY"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setattr(pw, "fresh_uploads", lambda *a: [{"id": "new"}])
    monkeypatch.setattr(pw, "video_details", lambda *a: [
        {"id": "new", "title": "New", "channel": "Lab", "duration": 90, "description": "", "live": "none"}])
    monkeypatch.setattr(nb, "call_gemini", verdict)
    monkeypatch.setattr(ld, "start_run", lambda vid, *a: started.append(vid) or True)
    path = tmp_path / "demos.json"
    assert ld.watch(now=NOW, state_path=path, **kwargs) == 0
    return started, json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


GOOD = lambda *a: {"videos": [{"id": "new", "demo": True, "score": 9}]}


def test_watch_starts_a_clip_once(monkeypatch, tmp_path):
    started, saved = run_watch(monkeypatch, tmp_path, {"enabled": True, "channels": ["@Lab"]}, GOOD)
    assert started == ["new"] and saved["pending"] == [] and "new" in saved["seen"]
    assert saved["daily"]["channels"] == {"Lab": 1}


def test_watch_does_nothing_when_off_and_dry_run_saves_nothing(monkeypatch, tmp_path):
    assert run_watch(monkeypatch, tmp_path, {"enabled": False}, GOOD) == ([], None)
    assert run_watch(monkeypatch, tmp_path, {"enabled": True}, GOOD, dry_run=True) == ([], None)


def test_watch_retries_videos_gemini_could_not_judge(monkeypatch, tmp_path):
    def busy(*a):
        raise nb.GeminiUnavailable("busy")
    started, saved = run_watch(monkeypatch, tmp_path, {"enabled": True}, busy)
    assert started == [] and saved["seen"] == {}


# ───────────────────────── choosing the clip ─────────────────────────

def test_gemini_watches_the_whole_video_in_more_detail_than_a_podcast():
    sent = {}

    def post(url, json=None, **kwargs):
        sent.update(json)
        return Reply({"candidates": [{"content": {"parts": [{"text": __import__("json").dumps(ANSWER)}]}}]})
    pick = ld.choose_clip(VIDEO, "k", ["gemini-x"], post=post)
    video = sent["contents"][0]["parts"][0]["videoMetadata"]
    assert (video["startOffset"], video["endOffset"]) == ("0s", "180s") and video["fps"] > pm.FRAMES_PER_SECOND
    assert sent["generationConfig"]["mediaResolution"] == "MEDIA_RESOLUTION_MEDIUM"
    assert set(sent["generationConfig"]["responseSchema"]["required"]) == set(ANSWER)
    assert (pick["start"], pick["end"], pick["caveat"]) == (40, 80, "4x speed")
    assert pick["post"].endswith("\n\nVideo: Lab")


def test_no_clip_when_nothing_is_shown_and_an_error_for_impossible_times():
    assert ld.read_pick({"found": False}, VIDEO) is None
    for bad in ({"start": "9:00", "end": "9:40"}, {"start": "1:00", "end": "0:30"}, {"start": "soon"}, {"post": ""}):
        with pytest.raises(ld.DemoError):
            ld.read_pick({**ANSWER, **bad}, VIDEO)


def test_clips_are_brought_to_20_to_60_seconds():
    assert ld.fit(40, 45, 180) == (40, 60)
    assert ld.fit(175, 180, 180) == (160, 180)      # near the end: widened backwards
    assert ld.fit(10, 170, 180) == (10, 70)
    assert ld.fit(3, 9, 22) == (0, 22)              # a very short video is used whole


def test_a_long_post_loses_whole_sentences_and_always_fits():
    text = "Lab showed Robot 2. " + "It folds shirts in a home. " * 20
    pick = ld.read_pick({**ANSWER, "post": text}, VIDEO)
    assert nb.x_len(pick["post"]) <= nb.X_LIMIT
    assert pick["post"].endswith("in a home.\n\nVideo: Lab")
    assert nb.x_len(ld.read_pick({**ANSWER, "post": "word " * 100}, VIDEO)["post"]) <= nb.X_LIMIT


# ───────────────────────── cutting ─────────────────────────

def test_frame_size_never_enlarges_and_keeps_the_shape():
    assert ld.frame_size(3840, 2160) == (1920, 1080)
    assert ld.frame_size(1080, 1920) == (1080, 1920)
    assert ld.frame_size(1280, 720) == (1280, 720)
    assert ld.frame_size(1921, 1081) == (1920, 1080)


def test_edges_move_to_a_nearby_shot_change_only():
    assert ld.snap_to_shots([39.2, 80.9], 40, 80) == (39.2, pytest.approx(80.85))
    assert ld.snap_to_shots([35.0], 40, 80) == (40, 80)
    assert ld.snap_to_shots([], 40, 80) == (40, 80)


def test_the_whole_video_is_downloaded_for_a_demo():
    cmd = pc.yt_dlp_command("abcdefghijk", 0, 180, Path("o.mp4"), "c.txt", whole=True)
    assert "--download-sections" not in cmd and "res:1080,ext:mp4:m4a" in cmd
    assert cmd[cmd.index("--cookies") + 1] == "c.txt" and cmd[-1].endswith("v=abcdefghijk")


@pytest.mark.parametrize("answer, subtitled", [
    ({"speech": "english", "captions": False}, True),
    ({"speech": "english", "captions": True}, False),     # the video has its own
    ({"speech": "none", "captions": False}, True),        # Gemini missed a narrator who is clearly there
    ({"speech": "other", "captions": False}, False)])
def test_subtitles_only_when_they_help(monkeypatch, tmp_path, answer, subtitled, count=100):
    words = [{"start": 38 + n / 2, "end": 38.4 + n / 2, "text": "fold." if n % 5 == 4 else "robots"} for n in range(count)]
    monkeypatch.setattr(pc, "download", lambda *a, **k: tmp_path / "source.mp4")
    monkeypatch.setattr(pc, "probe", lambda path: {"duration": 180.0, "width": 1920, "height": 1080})
    monkeypatch.setattr(ld, "spoken_words", lambda *a: words)
    monkeypatch.setattr(ld, "shot_changes", lambda *a: [])
    made = {}

    def encode(source, start, end, size, subtitles, out):
        made.update(subtitles=subtitles, length=end - start)
        out.write_bytes(b"x")
        return out
    monkeypatch.setattr(ld, "encode", encode)
    clip = ld.make_clip(VIDEO, ld.read_pick({**ANSWER, **answer}, VIDEO), tmp_path, None)
    assert clip["subtitled"] is subtitled and bool(made["subtitles"]) is subtitled
    assert ld.MIN_CLIP - ld.SLACK <= made["length"] <= ld.MAX_CLIP + ld.SLACK


def test_words_invented_over_music_are_not_subtitled(monkeypatch, tmp_path):
    test_subtitles_only_when_they_help(monkeypatch, tmp_path, {"speech": "none", "captions": False}, False, count=12)


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg")
@pytest.mark.parametrize("sound", [True, False])
def test_a_real_cut_with_and_without_sound(tmp_path, sound):
    source = tmp_path / "source.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=10:d=6",
                    *(["-f", "lavfi", "-i", "sine=d=6"] if sound else []), "-pix_fmt", "yuv420p", str(source)], check=True)
    out = ld.encode(source, 1.0, 4.0, (320, 180), None, tmp_path / "out.mp4")
    info = pc.probe(out)
    assert info["duration"] == pytest.approx(3.0, abs=0.2) and (info["width"], info["height"]) == (320, 180)


# ───────────────────────── the message ─────────────────────────

def test_message_has_a_copyable_post_the_buttons_and_the_warnings():
    pick = ld.read_pick({**ANSWER, "post": "Lab showed <Robot 2> & more."}, VIDEO)
    text, buttons = ld.message(VIDEO, pick, (40, 80), ["Check 30."], "@lab")
    assert "<code>Lab showed &lt;Robot 2&gt; &amp; more.\n\nVideo: Lab</code>" in text
    assert "0:40–1:20 (40s)" in text and "4x speed" in text and "Check 30." in text and "<code>@lab</code>" in text
    assert [b["text"] for b in buttons[0]] == ["✅ Post on X", "▶ Original video"]
    assert buttons[0][0]["url"] == nb.intent_url(pick["post"])
    without, buttons = ld.message(VIDEO, pick, (40, 80), [], no_video="YouTube said no")
    assert "No clip: YouTube said no" in without and buttons[0][1]["url"].endswith("&t=40s")


def test_the_longest_caption_fits_telegram():
    video = {**VIDEO, "title": "T" * 300, "channel": "C" * 60}
    pick = ld.read_pick({**ANSWER, "post": "word " * 100, "caveat": "c" * 300}, video)
    notes = ["Not in the title, description or speech: 10, 20, 30, 40. Check it in the video.",
             f"Corrected on a second look ({'p' * 100}). Read it against the clip."]
    text, _ = ld.message(video, pick, (40, 80), notes, "@" + "h" * 15, subtitled=True)
    assert len(re.sub(r"<[^>]+>", "", text)) <= pc.CAPTION_LIMIT


def test_warnings_flag_a_number_the_source_does_not_have():
    assert "90" in ld.warnings(VIDEO, ld.read_pick({**ANSWER, "post": "Robot 2 folds 90 shirts an hour."}, VIDEO), "")[0]
    assert ld.warnings(VIDEO, ld.read_pick(ANSWER, VIDEO), "") == []
    pi = {**VIDEO, "title": "π₁ dialing in espresso"}
    assert ld.warnings(pi, ld.read_pick({**ANSWER, "post": "The pi1 robot makes coffee."}, pi), "") == []


def test_second_look_watches_only_the_clip_and_corrects_the_post(monkeypatch):
    seen = {}

    def watch(body, *a, **k):
        seen.update(body)
        return {"accurate": False, "problem": "it folds one shirt", "caveat": "11 minutes cut to 40 seconds",
                "post": "Lab showed Robot 2 folding one shirt."}, "gemini-x"
    monkeypatch.setattr(pm, "watch_part", watch)
    pick = ld.second_look(VIDEO, ld.read_pick(ANSWER, VIDEO), "It folds a shirt.", "k", ["m"])
    window = seen["contents"][0]["parts"][0]["videoMetadata"]
    assert (window["startOffset"], window["endOffset"]) == ("40s", "80s")
    asked = seen["contents"][0]["parts"][1]["text"]
    assert "Video: Lab" not in asked and "It folds a shirt." in asked
    assert pick["post"] == "Lab showed Robot 2 folding one shirt.\n\nVideo: Lab"
    assert pick["caveat"].startswith("11 minutes") and "folds one shirt" in ld.warnings(VIDEO, pick, "")[0]


def test_second_look_keeps_the_draft_when_gemini_is_busy(monkeypatch):
    def busy(*a, **k):
        raise pm.MomentsError("busy")
    monkeypatch.setattr(pm, "watch_part", busy)
    first = ld.read_pick(ANSWER, VIDEO)
    pick = ld.second_look(VIDEO, first, "", "k", ["m"])
    assert pick["post"] == first["post"] and "Not checked" in ld.warnings(VIDEO, pick, "")[0]


def run_one(monkeypatch, tmp_path, answer=ANSWER, make=None, send_video=None, asked=False):
    """run_one with a fake YouTube, Gemini and Telegram. Returns the messages and videos sent."""
    texts, videos = [], []
    for name in ("YOUTUBE_API_KEY", "GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setattr(nb, "load_config", lambda *a: {"settings": {}, "x_handles": {"lab": "lab_ai"}})
    monkeypatch.setattr(pm, "episode_info", lambda *a: dict(VIDEO))
    monkeypatch.setattr(pm, "watch_part", lambda *a, **k: ({**answer, "accurate": True}, "gemini-x"))
    monkeypatch.setattr(pc, "tools_ready", lambda: "")
    monkeypatch.setattr(ld, "make_clip", make or (lambda *a: {
        "path": tmp_path / "c.mp4", "start": 41.0, "end": 79.0, "width": 1920, "height": 1080, "transcript": "", "subtitled": True}))
    monkeypatch.setattr(pc, "send_video", send_video or (lambda t, c, clip, caption, b: videos.append(caption)))
    monkeypatch.setattr(nb, "send_telegram", lambda t, c, text, b, *a: texts.append(text))
    code = ld.run_one("https://youtu.be/abcdefghijk", asked=asked)
    return code, texts, videos


def test_a_demo_is_exactly_one_message(monkeypatch, tmp_path):
    code, texts, videos = run_one(monkeypatch, tmp_path)
    assert code == 0 and texts == [] and len(videos) == 1
    assert "Video: Lab" in videos[0] and "<code>@lab_ai</code>" in videos[0]


def test_dead_cookies_still_deliver_the_post_and_the_link(monkeypatch, tmp_path):
    def refuse(*a):
        raise pc.SignInRequired("YouTube asked to sign in")
    code, texts, videos = run_one(monkeypatch, tmp_path, make=refuse)
    assert code == 0 and videos == [] and len(texts) == 1
    assert "YT_COOKIES" in texts[0] and "Video: Lab" in texts[0]


def test_a_refused_video_falls_back_to_text_but_an_unclear_one_does_not(monkeypatch, tmp_path):
    def refused(*a):
        raise pc.ClipError("Telegram didn't accept the video (HTTP 413).")
    _, texts, _ = run_one(monkeypatch, tmp_path, send_video=refused)
    assert len(texts) == 1

    def timeout(*a):
        raise requests.ReadTimeout()
    with pytest.raises(requests.ReadTimeout):      # it may have arrived: sending again could double it
        run_one(monkeypatch, tmp_path, send_video=timeout)


def test_an_empty_video_is_only_reported_when_the_owner_asked(monkeypatch, tmp_path):
    assert run_one(monkeypatch, tmp_path, answer={"found": False}) == (0, [], [])
    _, texts, _ = run_one(monkeypatch, tmp_path, answer={"found": False}, asked=True)
    assert len(texts) == 1 and "nothing in it shows" in texts[0]


@pytest.mark.parametrize("enabled, minutes, expected", [(True, 3, True), (True, 45, False), (False, 3, False)])
def test_short_links_are_demos_and_long_ones_podcasts(monkeypatch, enabled, minutes, expected):
    monkeypatch.setattr(nb, "load_config", lambda *a: {"launch_demos": {"enabled": enabled}})
    monkeypatch.setattr(pm, "episode_info", lambda *a: {"duration": minutes * 60})
    assert ld.claims("https://youtu.be/abcdefghijk") is expected


def test_config_lists_channels_by_handle():
    settings = ld.load_settings(nb.load_config())
    handles = [c["handle"] for c in settings["channels"]]
    assert handles and all(h.startswith("@") for h in handles) and len(set(handles)) == len(handles)
