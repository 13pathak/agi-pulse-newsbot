"""Offline checks for podcast clips: snapping, quote matching, captions, subtitles, errors."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import podcast_clips as pc


def words_from(text: str, start: float = 0.0, step: float = 0.5) -> list[dict]:
    out, t = [], start
    for word in text.split():
        out.append({"start": t, "end": t + step * 0.8, "text": word})
        t += step
    return out


# Sentences of 10 words, 0.5 s per word: each sentence lasts 5 s.
SPEECH = words_from(" ".join(f"word{n} " * 9 + f"end{n}." for n in range(20)).replace("  ", " "))


def test_snap_moves_edges_to_sentence_boundaries():
    start, end = pc.snap(SPEECH, 12.0, 48.0)          # 12 s is mid-sentence; 50 s starts sentence 10
    assert start == pytest.approx(10.0 - 0.15)        # sentence 2 starts at 10 s
    assert end == pytest.approx(SPEECH[99]["end"] + 0.35)   # word 99 ends sentence 9 at ~49.9 s


def test_snap_keeps_edges_without_nearby_boundaries():
    flat = words_from("no punctuation at all " * 30)
    assert pc.snap(flat, 12.0, 48.0) == (12.0, 48.0)
    assert pc.snap([], 3.0, 40.0) == (3.0, 40.0)


def test_quote_match_ignores_fillers_and_finds_the_line():
    words = words_from("so uh I think even in one or two years models will carry out a whole coding project")
    assert pc.quote_match("Even in one or two years, um, models will carry out a whole coding project.",
                          words, 0, 30) == pytest.approx(1.0)
    assert pc.quote_match("Taking over OpenAI to press the button", words, 0, 30) < pc.QUOTE_MATCH_MIN


def test_caption_lines_are_short_and_relative_to_the_clip():
    lines = pc.caption_lines(SPEECH, 10.0, 25.0)
    assert lines[0]["start"] == pytest.approx(0.0)
    assert all(len(l["text"].split()) <= 4 for l in lines)
    assert all(0 <= l["start"] < l["end"] <= 15.5 for l in lines)
    assert lines[2]["text"].endswith("end2.")          # a sentence end closes its line


def test_ass_file_escapes_override_braces():
    text = pc.ass_file([{"start": 0, "end": 1.5, "text": "a {\\b1} b"}], 1280, 720)
    assert "PlayResY: 720" in text
    assert "Dialogue: 0,0:00:00.00,0:00:01.50,Default,,0,0,0,,a (b1) b" in text
    assert pc.ass_time(3725.37) == "1:02:05.37"


class Done:
    def __init__(self, code, stderr="", stdout=""):
        self.returncode, self.stderr, self.stdout = code, stderr, stdout


def test_download_reports_a_sign_in_wall(tmp_path):
    run = lambda *a, **k: Done(1, "WARNING: x\nERROR: [youtube] abc: Sign in to confirm you're not a bot.")
    with pytest.raises(pc.SignInRequired, match="sign in"):
        pc.download("abcdefghijk", 10, 70, tmp_path, None, run)
    with pytest.raises(pc.SignInRequired, match="expired"):
        pc.download("abcdefghijk", 10, 70, tmp_path, "cookies.txt", run)


def test_download_reports_other_errors(tmp_path):
    with pytest.raises(pc.ClipError, match="Video unavailable"):
        pc.download("abcdefghijk", 10, 70, tmp_path, None, lambda *a, **k: Done(1, "ERROR: Video unavailable"))

    calls = []

    def slow(*a, **k):
        calls.append(1)
        raise subprocess.TimeoutExpired("yt-dlp", 240)
    with pytest.raises(pc.ClipError, match="stalled twice"):
        pc.download("abcdefghijk", 10, 70, tmp_path, None, slow)
    assert len(calls) == 2


def test_download_retries_a_stall_once(tmp_path):
    calls = []

    def flaky(cmd, **k):
        calls.append(1)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired("yt-dlp", 240)
        Path(cmd[cmd.index("-o") + 1]).write_bytes(b"video")
        return Done(0)
    assert pc.download("abcdefghijk", 10, 70, tmp_path, None, flaky).exists()
    assert len(calls) == 2


def test_yt_dlp_command_downloads_only_the_section():
    cmd = pc.yt_dlp_command("abcdefghijk", 1038.4, 1105.0, Path("out.mp4"), "c.txt")
    assert cmd[cmd.index("--download-sections") + 1] == "*1038-1105"
    assert cmd[cmd.index("--cookies") + 1] == "c.txt"
    assert "--cookies" not in pc.yt_dlp_command("abcdefghijk", 0, 60, Path("o.mp4"), None)


def test_clip_caption_warns_when_quote_not_heard():
    moment = {"speaker": "Noam Brown", "post": "Noam Brown on agents & costs"}
    clip = {"start": 226, "end": 271, "quote_match": 0.3}
    text = pc.clip_caption(1, moment, clip, {"channel": "Dwarkesh Patel"}, lambda s: f"{int(s)}s")
    assert "Noam Brown · 226s–271s (45s)" in text and "agents &amp; costs" in text
    assert "Check who is speaking" in text and "wasn't clearly heard" in text
    assert len(text) <= pc.CAPTION_LIMIT


def test_send_clips_stops_once_on_a_sign_in_wall(monkeypatch):
    calls, notes = [], []

    def fail(video_id, moment, workdir, cookies):
        calls.append(moment["start"])
        raise pc.SignInRequired("YouTube asked to sign in")
    monkeypatch.setattr(pc, "make_clip", fail)
    result = {"id": "abcdefghijk", "channel": "C", "moments": [{"start": 10}, {"start": 200}]}
    assert pc.send_clips(result, "t", "c", None, notes.append) == 0
    assert calls == [10] and len(notes) == 1 and "YT_COOKIES" in notes[0]


def test_send_clips_survives_an_unexpected_error(monkeypatch):
    notes = []

    def broken(video_id, moment, workdir, cookies):
        raise TypeError("library changed")
    monkeypatch.setattr(pc, "make_clip", broken)
    result = {"id": "abcdefghijk", "channel": "C", "moments": [{"start": 10}, {"start": 200}]}
    assert pc.send_clips(result, "t", "c", None, notes.append) == 0
    assert len(notes) == 1 and "unexpected TypeError" in notes[0]


def test_rate_limit_stops_the_clips_with_one_message(tmp_path, monkeypatch):
    run = lambda *a, **k: Done(1, "WARNING: Unable to download webpage: HTTP Error 429: Too Many Requests\n"
                                  "ERROR: Failed to extract any player response")
    with pytest.raises(pc.RateLimited):
        pc.download("abcdefghijk", 10, 70, tmp_path, "c.txt", run)
    calls, notes = [], []

    def limited(video_id, moment, workdir, cookies):
        calls.append(1)
        raise pc.RateLimited("YouTube is rate-limiting downloads right now (HTTP 429)")
    monkeypatch.setattr(pc, "make_clip", limited)
    result = {"id": "abcdefghijk", "channel": "C", "moments": [{"start": 10}, {"start": 200}]}
    assert pc.send_clips(result, "t", "c", None, notes.append) == 0
    assert calls == [1] and len(notes) == 1 and "again in an hour" in notes[0]


def test_content_not_available_counts_as_a_rate_limit(tmp_path):
    # The exact output from the 2026-12-16 run (curly apostrophe included).
    run = lambda *a, **k: Done(1, "WARNING: [youtube] RCHv_id4yJU: Unable to download API page: "
                                  "HTTP Error 403: Forbidden (caused by <HTTPError 403: Forbidden>)\n"
                                  "ERROR: [youtube] RCHv_id4yJU: Video unavailable. This content isn’t available.")
    with pytest.raises(pc.RateLimited, match="blocking downloads"):
        pc.download("RCHv_id4yJU", 10, 70, tmp_path, "c.txt", run)
