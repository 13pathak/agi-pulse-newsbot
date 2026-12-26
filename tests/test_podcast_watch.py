"""Offline checks for the podcast watchlist: discovery, filters, triage, queue and limits."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import podcast_watch as pw

NOW = datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)
SETTINGS = dict(pw.DEFAULTS)


class Reply:
    def __init__(self, data, status=200):
        self._data, self.status_code, self.ok = data, status, status < 300

    def json(self):
        return self._data


def fake_youtube(channels: dict, uploads: dict, videos: dict):
    """A stand-in for requests.get answering the three YouTube API calls the watchlist makes."""
    calls = []

    def get(url, params=None, **kwargs):
        endpoint = url.rsplit("/", 1)[1]
        calls.append(endpoint)
        if endpoint == "channels":
            channel = channels.get(params["forHandle"])
            return Reply({"items": [channel] if channel else []})
        if endpoint == "playlistItems":
            return Reply({"items": [{"contentDetails": {"videoId": v, "videoPublishedAt": t}}
                                    for v, t in uploads.get(params["playlistId"], [])]})
        return Reply({"items": [videos[i] for i in params["id"].split(",") if i in videos]})
    return get, calls


def channel(cid):
    return {"id": cid, "snippet": {"title": cid}, "contentDetails": {"relatedPlaylists": {"uploads": "UU" + cid}}}


def video(vid, minutes, live="none", title="Interview"):
    return {"id": vid, "snippet": {"title": title, "channelTitle": "Show", "description": "d",
                                   "publishedAt": "2026-11-30T01:00:00Z", "liveBroadcastContent": live},
            "contentDetails": {"duration": f"PT{minutes}M"}}


def iso(hours_ago):
    return (NOW - timedelta(hours=hours_ago)).isoformat().replace("+00:00", "Z")


def test_fresh_uploads_resolves_channels_and_skips_old_and_seen():
    get, calls = fake_youtube({"Show": channel("C1")},
                              {"UUC1": [("new1", iso(2)), ("seen1", iso(3)), ("old1", iso(72))]}, {})
    state = pw.load_state(Path("missing.json"))
    state["seen"]["seen1"] = NOW.isoformat()
    found = pw.fresh_uploads(state, [{"handle": "@Show"}, {"handle": "@Nope"}], SETTINGS, NOW, "key", get)
    assert [f["id"] for f in found] == ["new1"]
    assert state["channels"]["@Show"]["uploads"] == "UUC1"
    assert "missing" in state["channels"]["@Nope"]
    calls.clear()
    pw.fresh_uploads(state, [{"handle": "@Show"}], SETTINGS, NOW, "key", get)
    assert calls == ["playlistItems"]          # a resolved channel isn't looked up again


def test_long_enough_drops_shorts_and_live():
    get, _ = fake_youtube({}, {}, {"a": video("a", 95), "b": video("b", 3), "c": video("c", 120, live="live")})
    details = pw.video_details(["a", "b", "c"], "key", get)
    assert [v["id"] for v in pw.long_enough(details, SETTINGS)] == ["a"]


def test_queue_marks_judged_videos_seen_and_queues_good_ones():
    state = pw.load_state(Path("missing.json"))
    videos = [{"id": i, "title": i, "channel": "Show"} for i in ("good", "weak", "offtopic", "skipped")]
    verdicts = {"good": {"ok": True, "score": 9, "guest": "Jane Doe (Lab)", "reason": "r"},
                "weak": {"ok": True, "score": 5, "guest": "", "reason": "r"},
                "offtopic": {"ok": False, "score": 8, "guest": "", "reason": "r"}}
    pw.queue(state, videos, verdicts, SETTINGS, NOW)
    assert set(state["seen"]) == {"good", "weak", "offtopic"}   # "skipped" is judged again next run
    assert [p["id"] for p in state["pending"]] == ["good"]


def test_take_next_respects_run_and_day_limits_and_drops_stale():
    state = pw.load_state(Path("missing.json"))
    state["pending"] = [{"id": "a", "score": 7, "queued": NOW.isoformat()},
                        {"id": "b", "score": 9, "queued": NOW.isoformat()},
                        {"id": "old", "score": 10, "queued": (NOW - timedelta(days=4)).isoformat()}]
    assert [p["id"] for p in pw.take_next(state, SETTINGS, NOW)] == ["b"]
    assert "old" not in [p["id"] for p in state["pending"]]
    state["daily"]["count"] = SETTINGS["max_per_day"]
    assert pw.take_next(state, SETTINGS, NOW) == []
    tomorrow = NOW + timedelta(days=1)
    assert pw.take_next(state, SETTINGS, tomorrow) != []   # the count resets each IST day


def test_triage_reads_gemini_verdicts(monkeypatch):
    monkeypatch.setattr(pw.nb, "call_gemini", lambda prompt, key, models: {"videos": [
        {"id": "a", "ai_interview": True, "guest": "Noam Brown (OpenAI)", "score": "9", "reason": "top researcher"},
        {"id": "b", "ai_interview": "yes", "score": 8}, {"bad": 1}]})
    verdicts = pw.triage([{"id": "a", "title": "t", "channel": "c", "duration": 5400, "description": "d"}], "k", ["m"])
    assert verdicts["a"] == {"ok": True, "score": 9, "guest": "Noam Brown (OpenAI)", "reason": "top researcher"}
    assert verdicts["b"]["ok"] is False                     # only a real true counts


def test_start_run_dispatches_the_clip_workflow():
    sent = {}

    def post(url, json=None, **kwargs):
        sent.update(url=url, json=json)
        return Reply({}, 204)
    assert pw.start_run("abcdefghijk", "token", "owner/repo", post=post)
    assert sent["url"].endswith("/repos/owner/repo/actions/workflows/telegram.yml/dispatches")
    assert sent["json"] == {"ref": "main", "inputs": {"url": "https://www.youtube.com/watch?v=abcdefghijk"}}
    assert not pw.start_run("abcdefghijk", "token", "owner/repo", post=lambda *a, **k: Reply({}, 403))


def test_config_file_is_valid():
    config = pw.load_config()
    assert config["channels"] and all(c["handle"].startswith("@") for c in config["channels"])
    assert config["settings"]["max_per_day"] >= config["settings"]["max_per_run"] >= 1


def test_save_state_forgets_old_seen_videos(tmp_path):
    state = pw.load_state(tmp_path / "s.json")
    state["seen"] = {"recent": NOW.isoformat(), "ancient": (NOW - timedelta(days=40)).isoformat()}
    pw.save_state(state, NOW, tmp_path / "s.json")
    assert set(pw.load_state(tmp_path / "s.json")["seen"]) == {"recent"}


def test_a_dropped_connection_skips_one_channel_without_showing_the_key():
    good, _ = fake_youtube({}, {"UUC2": [("new2", iso(2))]}, {})

    def get(url, params=None, **kwargs):
        if params.get("playlistId") == "UUC1":
            raise pw.requests.ConnectionError("reset: /playlistItems?key=SECRET")
        return good(url, params, **kwargs)

    state = pw.load_state(Path("missing.json"))
    state["channels"] = {"@One": {"uploads": "UUC1"}, "@Two": {"uploads": "UUC2"}}
    found = pw.fresh_uploads(state, [{"handle": "@One"}, {"handle": "@Two"}], SETTINGS, NOW, "SECRET", get)
    assert [f["id"] for f in found] == ["new2"]
    try:
        pw.api_get("playlistItems", {"playlistId": "UUC1"}, "SECRET", get)
    except RuntimeError as e:
        assert "ConnectionError" in str(e) and "SECRET" not in str(e)
    else:
        raise AssertionError("expected RuntimeError")
