"""Offline checks for the daily recap video: when it is due, which stories, words, X post."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import daily_recap as dr
import newsbot as nb

NOW = datetime(2026, 12, 4, 16, 0, tzinfo=timezone.utc)   # 21:30 IST
CFG = dr.settings({})


def story(headline, hours_ago, importance=7, **extra):
    return {"headline": headline, "ts": (NOW - timedelta(hours=hours_ago)).isoformat(),
            "importance": importance, **extra}


def test_due_at_or_after_the_hour_once_per_ist_day():
    assert dr.time_has_come(CFG, {}, NOW)
    assert not dr.time_has_come(CFG, {}, NOW.replace(hour=15, minute=0))   # 20:30 IST
    assert not dr.time_has_come(CFG, {"date": "2026-12-04"}, NOW)
    assert dr.time_has_come(CFG, {"date": "2026-12-03"}, NOW)
    # A skipped 21:00 run is caught up by a later one the same IST day.
    assert dr.time_has_come(CFG, {"date": "2026-12-03"}, NOW.replace(hour=18, minute=7))
    assert not dr.time_has_come({**CFG, "enabled": False}, {}, NOW)


def test_window_starts_at_the_last_recap_but_not_too_far_back():
    assert dr.window_start({}, NOW) == NOW - timedelta(hours=24)
    last = NOW - timedelta(hours=23)
    assert dr.window_start({"sent_at": last.isoformat()}, NOW) == last
    assert dr.window_start({"sent_at": (NOW - timedelta(days=5)).isoformat()}, NOW) == NOW - timedelta(hours=36)
    assert dr.window_start({"sent_at": "garbage"}, NOW) == NOW - timedelta(hours=24)


def test_pick_stories_ranks_and_skips_old_doubted_and_repeated():
    covered = [
        story("Old story", 30, 10),
        story("Routine update", 2, 7, decision=1.0),
        story("Big launch", 3, 9),
        story("Doubted draft", 1, 10, support=0.2),
        story("Close call", 1, 7, decision=2.5),
        story("big launch", 1, 9),                      # same headline again
        {"headline": "Saved before the recap existed", "ts": (NOW - timedelta(hours=1)).isoformat()},
        {"headline": "No time"},
    ]
    picked = dr.pick_stories(covered, NOW - timedelta(hours=24), 5)
    assert [s["headline"] for s in picked] == ["Big launch", "Close call", "Routine update",
                                               "Saved before the recap existed"]
    assert len(dr.pick_stories(covered, NOW - timedelta(hours=24), 2)) == 2


def test_detail_line_picks_the_sentence_that_adds_most():
    s = {"headline": "AI chip startup Nuvacore raises over 200 million dollars at 2.2 billion valuation",
         "post": "AI chip startup Nuvacore raised more than $200 million in a funding round valuing the "
                 "company at $2.2 billion. Investors include Coatue Management and Arm Holdings, with "
                 "funds targeted for product design and testing."}
    assert dr.detail_line(s).startswith("Investors include Coatue")
    assert dr.detail_line({"headline": "OpenAI ships GPT model", "post": "OpenAI ships GPT model today."}) == ""
    assert dr.detail_line({"headline": "Anything", "post": None}) == ""


def test_card_seconds_follow_reading_time_within_limits():
    assert dr.card_seconds("two words") == 5.0
    assert dr.card_seconds("word " * 200) == 12.0
    assert 5 < dr.card_seconds("word " * 20) < 12


def test_x_draft_fits_and_says_how_many_are_left_out():
    stories = [story(f"Headline number {n} about a fairly long AI news story with many words", 1)
               for n in range(5)]
    draft = dr.x_draft(stories, 52.4)
    assert nb.x_len(draft) <= dr.X_LIMIT
    assert draft.startswith("Today in AI: 5 stories in 52 seconds")
    assert "more in the video" in draft
    short = dr.x_draft([story("A", 1), story("B", 1), story("C", 1)], 30)
    assert "more in the video" not in short and "3. C" in short


def test_plan_falls_back_for_unknown_category_and_missing_fields():
    cards = dr.plan([story("Headline only", 1), story("Lab news", 1, category="primary", source="OpenAI")])
    assert cards[0]["category"] == "news" and cards[0]["source"] == "" and cards[0]["detail"] == ""
    assert cards[1]["category"] == "primary" and cards[1]["n"] == 2


def test_video_caption_and_draft_message_escape_html():
    stories = [story("Model <b>beats</b> & wins", 1, source="A&B", url="https://x.test/?a=1&b=2")]
    caption = dr.video_caption(stories, 20)
    assert "&lt;b&gt;" in caption and "A&amp;B" in caption and len(caption) <= dr.CAPTION_LIMIT
    message = dr.draft_message("Today & tomorrow", stories)
    assert "Today &amp; tomorrow" in message and 'href="https://x.test/?a=1&amp;b=2"' in message


@pytest.fixture
def switched_on(monkeypatch):
    """The live settings have the recap off since the bot stopped sending news."""
    config = nb.load_config()
    monkeypatch.setattr(nb, "load_config", lambda: {**config, "recap": {**config["recap"], "enabled": True}})


def test_due_flag_needs_enough_stories(tmp_path, monkeypatch, switched_on):
    state = tmp_path / "state.json"
    marker = tmp_path / "recap.json"
    monkeypatch.setattr(dr, "RECAP_PATH", marker)
    monkeypatch.setattr(dr, "datetime", type("FixedNow", (datetime,), {"now": staticmethod(lambda tz=None: NOW)}))
    state.write_text(json.dumps({"covered": [story("One", 1), story("Two", 2)]}), encoding="utf-8")
    assert dr.main(["--due", "--state", str(state)]) == 1
    state.write_text(json.dumps({"covered": [story("One", 1), story("Two", 2), story("Three", 3)]}),
                     encoding="utf-8")
    assert dr.main(["--due", "--state", str(state)]) == 0
    marker.write_text(json.dumps({"date": "2026-12-04"}), encoding="utf-8")
    assert dr.main(["--due", "--state", str(state)]) == 1
    assert not (tmp_path / "state.tmp").exists()   # reading never rewrites the state


@pytest.fixture
def sending(tmp_path, monkeypatch, switched_on):
    """main() with the clock fixed, rendering and Telegram faked."""
    import podcast_clips as pc
    state, marker = tmp_path / "state.json", tmp_path / "recap.json"
    state.write_text(json.dumps({"covered": [story(f"Story {n}", n, url="https://x.test") for n in (1, 2, 3)]}),
                     encoding="utf-8")
    monkeypatch.setattr(dr, "RECAP_PATH", marker)
    monkeypatch.setattr(dr, "datetime", type("FixedNow", (datetime,), {"now": staticmethod(lambda tz=None: NOW)}))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    calls = {"video": [], "message": [], "video_fails": False}

    def render(cards, cfg, date_label, out):
        out.write_bytes(b"video")
        return {"path": out, "width": 1080, "height": 1350, "start": 0, "end": dr.total_seconds(cards)}

    def send_video(token, chat_id, clip, caption, buttons):
        if calls["video_fails"]:
            raise pc.ClipError("Telegram didn't accept the video (HTTP 400).")
        calls["video"].append({"caption": caption, "buttons": buttons})

    monkeypatch.setattr(dr, "render", render)
    monkeypatch.setattr(pc, "send_video", send_video)
    monkeypatch.setattr(nb, "send_telegram", lambda token, chat, text, buttons: calls["message"].append(text))
    return {"state": state, "marker": marker, "calls": calls}


def test_marker_written_only_after_the_video_is_accepted(sending):
    args = ["--state", str(sending["state"])]
    sending["calls"]["video_fails"] = True
    assert dr.main(args) == 1 and not sending["marker"].exists()
    sending["calls"]["video_fails"] = False
    assert dr.main(args) == 0
    assert json.loads(sending["marker"].read_text())["date"] == "2026-12-04"
    video = sending["calls"]["video"][0]
    assert "Story 1" in video["caption"] and video["buttons"][0][0]["url"].startswith("https://x.com/intent")
    assert "Today in AI: 3 stories" in sending["calls"]["message"][0]
    assert dr.main(args) == 0 and len(sending["calls"]["video"]) == 1   # once a day


def test_force_sends_but_remembers_nothing(sending):
    assert dr.main(["--force", "--state", str(sending["state"])]) == 0
    assert len(sending["calls"]["video"]) == 1 and not sending["marker"].exists()


def test_story_card_fits_the_frame():
    pytest.importorskip("PIL")
    try:
        painter = dr.Painter(1080, 1350, "AI NEWS TODAY", "Friday, 4 December 2026")
    except dr.RecapError:
        pytest.skip("DejaVu fonts not installed")
    long = {"n": 1, "category": "primary", "source": "Anthropic",
            "headline": "An extremely long headline " * 6, "detail": "A long detail sentence " * 6}
    layer = painter.story_layer(long)
    box = layer.getchannel("A").getbbox()
    assert box[2] <= 1080 - 70 and box[3] <= 1350
