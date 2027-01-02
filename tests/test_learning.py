"""What the bot learns from taps and queued posts (learning.py)."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import hot_posts as hp
import learning as ln
import newsbot as nb

NOW = datetime(2027, 1, 20, 8, tzinfo=timezone.utc)


def topic(name="", category="", source="r/ClaudeAI", where="reddit", n=0):
    return {"n": n, "topic": f"Topic {n}", "subject": name, "category": category,
            "items": [{"from": where, "place": source}]}


def pack(*styles, category="Discovery"):
    return {"posts": [{"text": "t", "style": s} for s in styles or ("Question", "Prediction")], "category": category}


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(ln, "PATH", tmp_path / "learning.json")
    monkeypatch.setattr(ln, "POSTED_PATH", tmp_path / "x_posted.json")
    monkeypatch.setattr(ln.feedback, "FOLDER", tmp_path / "hot_feedback")
    monkeypatch.setattr(nb, "STATE_PATH", tmp_path / "state.json")
    (tmp_path / "hot_feedback").mkdir()
    (tmp_path / "debate_drafts").mkdir()

    def tap(key, action, ago=0):
        (tmp_path / "hot_feedback" / f"{key}.json").write_text(json.dumps(
            {"topic": "T", "action": action, "ts": (NOW - timedelta(days=ago)).isoformat()}))

    def posted(**posts):
        (tmp_path / "x_posted.json").write_text(json.dumps({"posts": {
            key: {"status": status, "choice": choice, "id": f"id-{key}"} for key, (status, choice) in posts.items()}}))
    return type("State", (), {"tap": staticmethod(tap), "posted": staticmethod(posted), "dir": tmp_path})


def scores():
    return ln.table(ln.update(NOW), NOW)


def test_nothing_learned_keeps_geminis_order_with_reddit_and_x_in_turn():
    topics = [topic(where=w, n=n) for n, w in enumerate(["x", "x", "x", "reddit", "reddit"])]
    order = ln.order_topics(topics, {})
    assert [t["n"] for t in order] == [0, 3, 1, 4, 2] and {t["pick"] for t in order} == {"neutral"}


def test_taps_move_similar_topics_up_and_down(state):
    for n in range(4):
        ln.remember(topic("cursor", n=n), pack(), f"c{n}", NOW)
        ln.remember(topic("grok", source="r/singularity", n=n), pack(category="Experiment"), f"g{n}", NOW)
        state.tap(f"c{n}", "more")
        state.tap(f"g{n}", "skip")
    learned = scores()
    assert ln.score(("subject", "cursor"), learned) > 0.5 and ln.score(("subject", "grok"), learned) < -0.5
    offered = [topic("grok", source="r/singularity", n=0), topic("kimi", source="r/LocalLLaMA", n=1), topic("cursor", n=2)]
    assert [t["n"] for t in ln.order_topics(offered, learned)] == [2, 1, 0]
    hint = ln.hint(learned)
    likes, passes = hint.split("Tends to pass on:")
    assert "cursor" in likes and "grok" in passes and "grok" not in likes and ln.hint({}) == ""


def test_one_tap_is_only_a_nudge_and_the_last_tap_counts(state):
    ln.remember(topic("cursor"), pack(), "a", NOW)
    state.tap("a", "skip")
    assert ln.score(("subject", "cursor"), scores()) == -0.25
    state.tap("a", "more")
    assert ln.score(("subject", "cursor"), scores()) == 0.25


def test_every_fifth_topic_of_the_day_is_the_one_judged_least(state):
    for n in range(4):
        ln.remember(topic("cursor"), pack(), f"c{n}", NOW)
        state.tap(f"c{n}", "more")
    offered = [topic("cursor", n=0), topic("cursor", n=1), topic("unknown", source="r/new", n=2)]
    order = ln.order_topics(offered, scores(), sent_today=4)
    assert (order[0]["n"], order[0]["pick"], order[1]["pick"]) == (2, "wildcard", "learned")
    day = ln.order_topics([topic("cursor", n=n) for n in range(20)], scores())
    assert sum(t["pick"] == "wildcard" for t in day) == 4


def test_a_published_post_counts_double_and_teaches_its_style(state):
    ln.remember(topic("cursor"), pack("Question", "Prediction"), "a", NOW)
    ln.remember(topic("grok"), pack(), "b", NOW)
    state.posted(a=("posted", "B"), b=("unknown", "A"))
    learned = scores()
    assert learned[("subject", "cursor")] == [2, 2] and ("subject", "grok") not in learned
    drafts = [{"text": "1", "style": "Question"}, {"text": "2", "style": "Prediction"}]
    for n in range(6):
        ln.remember(topic("cursor"), pack("Question", "Prediction"), f"p{n}", NOW)
    state.posted(**{f"p{n}": ("posted", "B") for n in range(6)})
    assert [d["text"] for d in ln.order_posts(drafts, scores())] == ["2", "1"]
    assert ln.order_posts(drafts, {}) == drafts


def test_weak_drafts_say_nothing_about_the_topic(state):
    ln.remember(topic("cursor"), pack("Question", "Question"), "a", NOW)
    state.tap("a", "weak")
    learned = scores()
    assert ("subject", "cursor") not in learned and learned[("style", "Question")] == [-0.25, 0.25]


def test_a_post_from_regenerated_drafts_counts_for_its_topic(state):
    ln.remember(topic("cursor"), pack(), "a", NOW)
    draft = state.dir / "debate_drafts" / "new.json"
    draft.write_text(json.dumps({"card": {"root": "a"}, "styles": ["Tradeoff"]}))
    state.posted(new=("posted", "A"))
    learned = scores()
    assert learned[("subject", "cursor")][1] == 2 and learned[("style", "Tradeoff")][0] == 1
    draft.unlink()   # the X poster drops it after two days
    assert scores() == learned


def test_choices_fade_and_old_entries_and_taps_are_dropped(state):
    for key, days in (("month", 30), ("ancient", 91), ("ignored", 15), ("recent", 13)):
        ln.remember(topic(key), pack(), key, NOW - timedelta(days=days))
    state.tap("month", "more", ago=30)
    state.tap("ancient", "more", ago=91)
    learned = scores()
    assert learned[("subject", "month")] == [0.5, 0.5]
    assert set(ln.load()["topics"]) == {"month", "recent"}
    assert list(ln.feedback.FOLDER.glob("*.json")) == []
    assert scores() == learned   # the tap file is gone, what it taught is not


def test_a_subject_is_a_plain_name_from_the_material_and_never_a_handle():
    assert ln.subject("Grok 5", "Grok 5 costs more") == "grok" and ln.subject("GPT-5.2", "gpt-5.2 is out") == "gpt"
    for name in ("Claude", "somedev", None, "@ann", "https://x.test", ["a"]):
        assert ln.subject(name, "somedev and @ann say https://x.test", ["somedev"]) == "", name


def test_a_sent_topic_is_remembered_without_links_or_handles(state):
    picks = hp.read_picks({"picks": [{"items": [1], "topic": "Cursor edits files", "subject": "Cursor",
                                      "category": "Workflow"}]},
                          [{"from": "x", "place": "X", "source": "X list 7", "trend": False, "title": "Cursor edits files",
                            "handle": "somedev", "signal": "90 likes", "url": "https://x.com/i/status/1"}])
    ln.remember(picks[0], pack(), "a", NOW)
    saved = ln.PATH.read_text(encoding="utf-8")
    assert json.loads(saved)["topics"]["a"]["about"] == [["subject", "cursor"], ["category", "Discovery"], ["source", "X list 7"]]
    assert "somedev" not in saved and "x.com" not in saved


def test_the_report_runs_on_an_empty_and_a_used_book(state):
    assert "0 topics" in ln.report({"topics": {}}, NOW)
    ln.remember({**topic("cursor"), "pick": "wildcard"}, pack(), "a", NOW)
    state.tap("a", "more")
    assert "1 judged" in ln.report(ln.update(NOW), NOW) and "+0.25" in ln.report(ln.load(), NOW)
