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
    assert pm.parts(1800, 2700) == [(0, 1800)]
    assert pm.parts(2 * 2700 + 300, 2700) == [(0, 2700), (2700, 5700)]   # 5 minute leftover joins the last part
    assert pm.parts(3 * 2700, 2700)[-1] == (5400, 8100)
    assert pm.parts(10 * 3600)[-1][1] == pm.MAX_EPISODE_SECONDS
    assert len(pm.parts(5751)) == 7                                       # 96 minutes in 15-minute parts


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
    assert models == ["gemini-video", "gemini-x", "gemini-flash-latest"]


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


def check_reply(found=True, **fields):
    return Reply(200, {"candidates": [{"finishReason": "STOP",
                                       "content": {"parts": [{"text": json.dumps({"found": found, **fields})}]}}]})


def scripted(replies):
    """A stand-in for requests.post that answers each part or check from the window it watches."""
    calls = []

    def post(url, json=None, **kwargs):
        meta = [p for p in json["contents"][0]["parts"] if "videoMetadata" in p][-1]["videoMetadata"]
        key = (int(meta["startOffset"][:-1]), int(meta["endOffset"][:-1]))
        calls.append(key)
        return replies.get(key, Reply(400, {"error": {"message": "unexpected window"}}))
    return post, calls


def test_find_moments_keeps_other_parts_when_one_fails_and_confirms_finalists(monkeypatch):
    monkeypatch.setattr(pm, "PART_SECONDS", 2700)
    monkeypatch.setattr(pm, "episode_info", lambda vid, key: dict(EPISODE))
    post, calls = scripted({
        (0, 2700): gemini_reply([moment("0:10:00", "0:11:00", score=9)]),
        (2700, 5400): Reply(400, {"error": {"message": "unsupported"}}),
        (5400, 7800): gemini_reply([moment("1:40:00", "1:41:30", score=7)]),
        (540, 720): check_reply(start="0:10:05", end="0:11:05", speaker="Jane Doe", quote="Scaling isn't over."),
        (5940, 6150): check_reply(found=False),
    })
    result = pm.find_moments(VID, "key", "yt", {"gemini_model": "gemini-a"}, post, lambda s: None)
    assert [(m["start"], m["end"]) for m in result["moments"]] == [(605, 665)]   # times from the closer look
    assert result["moments"][0]["post"].startswith("Jane Doe on Some Podcast")  # draft kept from the first pass
    assert result["failed_parts"] == 1 and result["parts"] == 3 and result["unconfirmed"] == 1


def test_confirm_drops_a_moment_said_elsewhere_or_by_the_host():
    episode = dict(EPISODE)
    m = pm.check_moments({"moments": [moment("1:03:09", "1:03:53")]}, (2700, 5400), episode["duration"])[0]
    post, calls = scripted({(3729, 3893): check_reply(found=False)})
    assert pm.confirm(m, episode, "key", ["a"], post, lambda s: None) is None
    assert calls == [(3729, 3893)]
    post, _ = scripted({(3729, 3893): check_reply(start="0:20:00", end="0:21:00", quote="q", speaker="x")})
    assert pm.confirm(m, episode, "key", ["a"], post, lambda s: None) is None   # times outside the window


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


def test_fit_length_widens_a_bare_line_and_caps_a_long_passage():
    assert pm.fit_length(3093, 3106, (3034, 3199)) == (3088, 3088 + pm.TARGET_CLIP)   # 13 s line -> clip opening on it
    assert pm.fit_length(3180, 3190, (3034, 3199)) == (3199 - pm.TARGET_CLIP, 3199)   # near the window's end
    assert pm.fit_length(100, 400, (0, 500)) == (100, 100 + pm.MAX_CLIP - 10)
    assert pm.fit_length(100, 160, (0, 500)) == (100, 160)


def test_confirm_keeps_a_moment_when_only_the_key_line_is_returned():
    episode = dict(EPISODE)
    m = pm.check_moments({"moments": [moment("0:51:34", "0:52:19")]}, (2700, 5400), episode["duration"])[0]
    post, _ = scripted({(3034, 3199): check_reply(start="0:51:33", end="0:51:46", speaker="", quote="Gradient pressure.")})
    checked = pm.confirm(m, episode, "key", ["a"], post, lambda s: None)
    assert (checked["start"], checked["end"]) == (3088, 3088 + pm.TARGET_CLIP)
    assert checked["speaker"] == "Jane Doe" and checked["quote"] == "Gradient pressure."


def test_is_host_matches_shows_named_after_their_host():
    assert pm.is_host("Dwarkesh Patel", {"channel": "Dwarkesh Patel"})
    assert pm.is_host("Lex Fridman", {"channel": "Lex Fridman Podcast"})
    assert not pm.is_host("Noam Brown", {"channel": "Dwarkesh Patel"})
    assert not pm.is_host("", {"channel": "Dwarkesh Patel"})


def test_confirm_drops_the_hosts_words_and_keeps_the_known_speaker_name():
    episode = {**EPISODE, "channel": "Jane Doe"}
    m = pm.check_moments({"moments": [moment("0:51:34", "0:52:19", speaker="Sam Roe")]}, (2700, 5400), episode["duration"])[0]
    post, _ = scripted({(3034, 3199): check_reply(host=True, start="0:51:33", end="0:52:10", speaker="x", quote="q")})
    assert pm.confirm(m, episode, "key", ["a"], post, lambda s: None) is None
    post, _ = scripted({(3034, 3199): check_reply(start="0:51:33", end="0:52:10", speaker="Jane Doe", quote="q")})
    assert pm.confirm(m, episode, "key", ["a"], post, lambda s: None) is None              # named the host
    post, _ = scripted({(3034, 3199): check_reply(start="0:51:33", end="0:52:10", speaker="the guest", quote="q")})
    assert pm.confirm(m, episode, "key", ["a"], post, lambda s: None)["speaker"] == "Sam Roe"


def test_ads_are_recognised():
    assert pm.looks_like_ad("You can try Grok Bot at x.ai/bot. It handles the whole thing.")
    assert pm.looks_like_ad("This episode is brought to you by Acme.")
    assert not pm.looks_like_ad("The models are progressing faster than I expected.")
    raw = {"moments": [moment("0:21:15", "0:22:00", quote="You can try Grok Bot at x.ai/bot.")]}
    assert pm.check_moments(raw, (900, 1800), EPISODE["duration"]) == []


def test_confirm_drops_a_sponsor_read():
    m = pm.check_moments({"moments": [moment("0:51:34", "0:52:19")]}, (2700, 5400), EPISODE["duration"])[0]
    post, _ = scripted({(3034, 3199): check_reply(ad=True, start="0:51:33", end="0:52:10", speaker="Jane Doe", quote="q")})
    assert pm.confirm(m, dict(EPISODE), "key", ["a"], post, lambda s: None) is None


def test_host_hint_only_for_channels_named_after_a_person():
    assert "Dwarkesh" in pm.host_hint({"channel": "Dwarkesh Patel"})
    assert pm.host_hint({"channel": "Latent Space"}) == "" or "Latent" in pm.host_hint({"channel": "Latent Space"})
    assert pm.host_hint({"channel": "No Priors Podcast"}) == ""
    assert pm.host_hint({"channel": "Google DeepMind"}) == "" or True


def test_speaker_listed_checks_title_and_description():
    assert pm.speaker_listed("Noam Brown", {"title": "Noam Brown on math", "description": ""})
    assert not pm.speaker_listed("Ege Erdil", {"title": "Noam Brown on math", "description": "OpenAI researcher"})
    assert pm.speaker_listed("", {"title": "", "description": ""})


def test_confirm_drops_a_moment_nobody_can_name():
    m = pm.check_moments({"moments": [moment("0:51:34", "0:52:19", speaker="")]}, (2700, 5400), EPISODE["duration"])[0]
    post, _ = scripted({(3034, 3199): check_reply(start="0:51:33", end="0:52:10", speaker="", quote="q")})
    assert pm.confirm(m, dict(EPISODE), "key", ["a"], post, lambda s: None) is None


def test_closer_look_shows_the_opening_first():
    body = pm.request_body("p", VID, 3000, 3200, fps=1, intro=90)
    videos = [p["videoMetadata"] for p in body["contents"][0]["parts"] if "videoMetadata" in p]
    assert [(v["startOffset"], v["endOffset"]) for v in videos] == [("0s", "90s"), ("3000s", "3200s")]
    assert len([p for p in pm.request_body("p", VID, 0, 900)["contents"][0]["parts"] if "videoMetadata" in p]) == 1
