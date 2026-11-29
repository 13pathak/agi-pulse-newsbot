"""Offline checks for podcast moments: links, times, parts, answer checks and rendering."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import podcast_moments as pm

VID = "dQw4w9WgXcQ"
EPISODE = {"id": VID, "title": "Scaling, agents and what comes next", "channel": "Some Podcast",
           "description": "Jane Doe, research lead at a lab, joins us.", "duration": 2 * 3600 + 600}


@pytest.mark.parametrize("text", [
    f"https://www.youtube.com/watch?v={VID}", f"look https://youtu.be/{VID}?si=abc",
    f"https://m.youtube.com/watch?feature=share&v={VID}", f"https://www.youtube.com/live/{VID}",
])
def test_finds_video_id(text):
    assert pm.find_video_id(text) == VID


def test_no_video_id_in_article_links():
    assert pm.find_video_id("https://example.com/watch?v=short") is None


@pytest.mark.parametrize("value, seconds", [
    ("1:02:03", 3723), ("62:03", 3723), ("0:45", 45), ("3723", 3723), (95, 95), ("12:3", None),
    ("1:61", None), ("soon", None), (None, None), (-4, None), (True, None),
])
def test_parse_clock(value, seconds):
    assert pm.parse_clock(value) == seconds


def test_iso_duration():
    assert pm.iso_duration("PT2H10M") == 7800
    assert pm.iso_duration("PT45S") == 45
    assert pm.iso_duration("P0D") == 0 or pm.iso_duration("P0D") is None
    assert pm.iso_duration("garbage") is None


def test_parts_cover_episode_and_merge_short_tail():
    assert pm.parts(1800) == [(0, 1800)]
    bounds = pm.parts(2 * 2700 + 300)         # 5 minute leftover joins the last part
    assert bounds == [(0, 2700), (2700, 5700)]
    assert pm.parts(3 * 2700)[-1] == (5400, 8100)
    assert pm.parts(10 * 3600)[-1][1] == pm.MAX_EPISODE_SECONDS


def moment(start, end, score=8, **extra):
    return {"start": start, "end": end, "speaker": "Jane Doe", "quote": "Scaling isn't over.",
            "why": "A clear claim", "score": score, "post": "Jane Doe on Some Podcast: scaling isn't over.", **extra}


def test_check_moments_keeps_good_and_drops_bad():
    raw = {"moments": [
        moment("0:50:00", "0:51:00"),                 # good
        moment("0:50:00", "0:50:10"),                 # too short
        moment("0:50:00", "0:53:00"),                 # too long
        moment("2:30:00", "2:31:00"),                 # past the episode's end
        moment("1:40:00", "1:41:00"),                 # after this part
        moment("later", "0:51:00"),                   # unreadable
        moment("0:52:00", "0:53:00", post="x" * 300),  # post too long for X
        moment("0:54:00", "0:55:00", quote=""),       # no quote
        "not a dict",
    ]}
    kept = pm.check_moments(raw, (2700, 5400), EPISODE["duration"])
    assert [(m["start"], m["end"]) for m in kept] == [(3000, 3060)]


def test_check_moments_shifts_times_given_relative_to_the_part():
    kept = pm.check_moments({"moments": [moment("0:05:00", "0:06:10")]}, (2700, 5400), EPISODE["duration"])
    assert [(m["start"], m["end"]) for m in kept] == [(3000, 3070)]


def test_check_moments_handles_junk_answers():
    assert pm.check_moments({"moments": "none"}, (0, 2700), 9000) == []
    assert pm.check_moments({}, (0, 2700), 9000) == []
    assert pm.check_moments({"moments": [moment(100, 160, score="high")]}, (0, 2700), 9000)[0]["score"] == 1


def test_choose_prefers_scores_without_overlap_in_episode_order():
    found = [{"start": 100, "end": 160, "score": 6}, {"start": 150, "end": 200, "score": 9},
             {"start": 900, "end": 960, "score": 7}, {"start": 50, "end": 90, "score": 5}]
    chosen = pm.choose(found, keep=3)
    assert [m["start"] for m in chosen] == [50, 150, 900]


def test_video_models_never_include_text_only_fallbacks(monkeypatch):
    monkeypatch.setenv("VIDEO_GEMINI_MODEL", "gemini-video")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    models = pm.video_models({"gemini_model": "gemini-flash-latest",
                              "gemini_fallback_models": ["gemini-x", "cerebras:gpt-oss-120b"]})
    assert models == ["gemini-video", "gemini-flash-latest", "gemini-x"]


def test_request_body_watches_one_part_at_low_cost():
    body = pm.request_body("prompt", VID, 2700, 5400)
    video = body["contents"][0]["parts"][0]
    assert video["fileData"]["fileUri"] == f"https://www.youtube.com/watch?v={VID}"
    assert video["videoMetadata"] == {"startOffset": "2700s", "endOffset": "5400s", "fps": pm.FRAMES_PER_SECOND}
    assert body["generationConfig"]["mediaResolution"] == "MEDIA_RESOLUTION_LOW"


class Reply:
    def __init__(self, status, data=None):
        self.status_code, self._data = status, data
        self.ok = 200 <= status < 300

    def json(self):
        return self._data


def gemini_reply(moments):
    return Reply(200, {"candidates": [{"finishReason": "STOP",
                                       "content": {"parts": [{"text": json.dumps({"moments": moments})}]}}]})


def test_watch_part_waits_out_busy_then_falls_back_to_next_model():
    calls, waits = [], []
    replies = iter([Reply(503), Reply(503), Reply(503), gemini_reply([moment(100, 160)])])

    def post(url, **kwargs):
        calls.append(url.split("/models/")[1].split(":")[0])
        return next(replies)

    raw, model = pm.watch_part(pm.request_body("p", VID, 0, 2700), "key", ["a", "b"], post, waits.append)
    assert calls == ["a", "a", "a", "b"] and model == "b" and waits == list(pm.BUSY_WAITS)
    assert raw["moments"][0]["start"] == 100


def test_watch_part_stops_on_a_bad_key():
    with pytest.raises(pm.MomentsError, match="API key"):
        pm.watch_part(pm.request_body("p", VID, 0, 2700), "key", ["a", "b"], lambda *a, **k: Reply(403), lambda s: None)


def test_find_moments_keeps_other_parts_when_one_fails(monkeypatch):
    monkeypatch.setattr(pm, "episode_info", lambda vid, key: dict(EPISODE))
    replies = iter([gemini_reply([moment("0:10:00", "0:11:00", score=9)]),
                    Reply(400, {"error": {"message": "unsupported"}}),
                    gemini_reply([moment("1:40:00", "1:41:30", score=7)])])
    result = pm.find_moments(VID, "key", "yt", {"gemini_model": "gemini-a"}, lambda *a, **k: next(replies),
                             lambda s: None)
    assert [m["start"] for m in result["moments"]] == [600, 6000]
    assert result["failed_parts"] == 1 and result["parts"] == 3


def test_episode_info_rejects_live_and_missing(monkeypatch):
    def fake(items):
        return lambda *a, **k: Reply(200, {"items": items})
    monkeypatch.setattr(pm.requests, "get", fake([]))
    with pytest.raises(pm.MomentsError, match="private"):
        pm.episode_info(VID, "key")
    monkeypatch.setattr(pm.requests, "get", fake([{"snippet": {"liveBroadcastContent": "live"}}]))
    with pytest.raises(pm.MomentsError, match="live"):
        pm.episode_info(VID, "key")
    monkeypatch.setattr(pm.requests, "get", fake([{"snippet": {"title": "T", "channelTitle": "C"},
                                                    "contentDetails": {"duration": "PT1H5M"}}]))
    assert pm.episode_info(VID, "key")["duration"] == 3900
    with pytest.raises(pm.MomentsError, match="YOUTUBE_API_KEY"):
        pm.episode_info(VID, None)


def test_render_links_each_moment_to_its_time():
    result = {**EPISODE, "moments": pm.choose([{**moment(3000, 3060), "score": 8}]), "failed_parts": 0,
              "parts": 3, "trimmed": False}
    text, keyboard = pm.render(result)
    assert f"watch?v={VID}&amp;t=3000s" in text and "50:00–51:00" in text and "(60s)" in text
    assert "“Scaling isn&#x27;t over.”" in text
    assert keyboard[0][0]["text"] == "✅ Post 1 on X"
    assert keyboard[-1][0]["url"] == f"https://www.youtube.com/watch?v={VID}"
    assert len(text) <= pm.TELEGRAM_LIMIT


def test_render_says_when_nothing_was_found():
    text, keyboard = pm.render({**EPISODE, "moments": [], "failed_parts": 1, "parts": 3, "trimmed": True})
    assert "No strong" in text and "1 of 3" in text and "Only the first" in text
    assert len(keyboard) == 1
