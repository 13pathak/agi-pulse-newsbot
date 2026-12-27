"""The X poster: Queue taps become posts on X, at most once each (X_POSTER.md)."""
import json
import re
import sys
import types
from datetime import timedelta

import pytest
import yaml

from test_newsbot import NOW, env  # noqa: F401
from test_thread import builder, run as news_run, takes_on
import newsbot
import x_poster as xp

KEY, OTHER = "0123456789abcdef", "fedcba9876543210"
DRAFT = {"headline": "OpenAI releases GPT-6", "url": "https://verge.test/gpt6", "post": "OpenAI announced GPT-6.",
         "takes": ["Take A.", "Take B.", "Take C."], "lead": "take", "photo": "", "ts": NOW.isoformat()}


# twitter-cli's exceptions, so the poster's imports work without the package installed.
class TwitterError(RuntimeError):
    pass


class AuthenticationError(TwitterError):
    pass


class RateLimitError(TwitterError):
    pass


class TwitterAPIError(TwitterError):
    def __init__(self, status_code, message):
        super().__init__(message)
        self.status_code, self.message = status_code, message


@pytest.fixture(autouse=True)
def fake_twitter_cli(monkeypatch):
    package = types.ModuleType("twitter_cli")
    exceptions = types.ModuleType("twitter_cli.exceptions")
    exceptions.AuthenticationError, exceptions.RateLimitError = AuthenticationError, RateLimitError
    exceptions.TwitterAPIError = TwitterAPIError
    monkeypatch.setitem(sys.modules, "twitter_cli", package)
    monkeypatch.setitem(sys.modules, "twitter_cli.exceptions", exceptions)


class Client:
    def __init__(self, answers=()):
        self.answers, self.posts = list(answers), []

    def create_tweet(self, text, reply_to_id=None, media_ids=None):
        self.posts.append((text, reply_to_id, media_ids))
        answer = self.answers.pop(0) if self.answers else str(100 + len(self.posts))
        if isinstance(answer, Exception):
            raise answer
        return answer

    def upload_media(self, path):
        return "media-1"


@pytest.fixture
def poster(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.safe_dump({"x_posting": {"enabled": True, "min_gap_minutes": 60, "max_gap_minutes": 60}}))
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"x_drafts": {KEY: DRAFT, OTHER: {**DRAFT, "headline": "Other"}}}))
    world = {"cfg": cfg, "state": state, "book": tmp_path / "x_posted.json", "events": tmp_path / "taps",
             "pushes": [], "client": Client(), "telegram": xp.Silent(), "push_ok": True}

    def push(message):
        # What a push would publish: the book as it stands at that moment.
        world["pushes"].append((message, json.loads(world["book"].read_text()) if world["book"].exists() else {}))
        return world["push_ok"]

    def go(when=NOW, **kw):
        return xp.run(now=when, config_path=cfg, state_path=state, book_path=world["book"],
                      events_dir=world["events"], telegram=world["telegram"],
                      client_factory=lambda: world["client"], push=push, **kw)
    world["run"] = go
    world["tap"] = lambda action, key=KEY, choice="B", when=NOW: xp.record(
        action, key, choice, "42", when, world["events"])
    world["book_now"] = lambda: json.loads(world["book"].read_text())
    return world


def test_a_queued_take_is_posted_with_the_news_as_its_reply(poster):
    poster["tap"]("approve", when=NOW - timedelta(minutes=10))
    assert poster["run"]() == 0
    assert poster["client"].posts == [("Take B.", None, None), ("OpenAI announced GPT-6.", "101", None)]
    record = poster["book_now"]()["posts"][KEY]
    assert record["status"] == "posted" and record["id"] == "101" and record["reply_id"] == "102"
    # The "posting" mark was public before X was asked: a crash can't lead to a second post.
    assert poster["pushes"][0][1]["posts"][KEY]["status"] == "posting"
    message_id, rows = poster["telegram"].edits[-1]
    assert message_id == 42 and rows[0][0]["url"] == "https://x.com/i/status/101"
    assert "Posted on X" in poster["telegram"].sent[-1]


def test_a_whats_hot_post_goes_out_alone_and_the_other_topics_keep_their_rows(poster):
    third = "aaaaaaaaaaaaaaaa"
    group = [KEY, OTHER, third]
    topic = {"url": "https://hn.test", "post": "", "kind": "trending", "group": group, "lead": "take",
             "photo": "", "ts": NOW.isoformat()}
    poster["state"].write_text(json.dumps({"x_drafts": {
        KEY: {**topic, "headline": "One", "n": 1, "takes": ["1A.", "1B.", "1C."]},
        OTHER: {**topic, "headline": "Two", "n": 2, "takes": ["2A.", "2B."]},
        third: {**topic, "headline": "Three", "n": 3, "takes": ["3A."]}}}))
    poster["tap"]("approve", KEY, "B", when=NOW - timedelta(minutes=12))
    poster["tap"]("approve", OTHER, "A", when=NOW - timedelta(minutes=10))
    poster["run"]()
    assert poster["client"].posts == [("1B.", None, None)]   # its post alone, no reply
    message_id, rows = poster["telegram"].edits[-1]
    assert message_id == 42 and len(rows) == 6
    assert rows[0] == [{"text": "✅ On X ↗", "url": "https://x.com/i/status/101"}]
    assert [b["text"] for b in rows[1]] == ["✅ Post 1A on X", "✅ Post 1B on X", "✅ Post 1C on X"]
    assert rows[2] == [{"text": "⏳ Queued A for X · tap to undo", "callback_data": f"xc:{OTHER}:AB"}]
    assert [b["callback_data"] for b in rows[4]] == [f"xa:{third}:A"]
    assert [b["text"] for b in rows[5]] == ["✅ Post 3A on X"]
    # The next topic's post later: topic one now shows as posted.
    poster["run"](when=NOW + timedelta(minutes=61))
    assert poster["client"].posts[1] == ("2A.", None, None)
    rows = poster["telegram"].edits[-1][1]
    assert rows[0][0]["url"] == "https://x.com/i/status/101" and rows[2][0]["url"] == "https://x.com/i/status/102"


def test_reply_disabled_publishes_only_the_selected_take(poster):
    cfg = yaml.safe_load(poster["cfg"].read_text())
    cfg["x_posting"]["reply"] = False
    poster["cfg"].write_text(yaml.safe_dump(cfg))
    poster["tap"]("approve", choice="B", when=NOW - timedelta(minutes=10))
    assert poster["run"]() == 0
    assert poster["client"].posts == [("Take B.", None, None)]
    assert "reply_id" not in poster["book_now"]()["posts"][KEY]


def test_lead_news_and_reply_off(poster):
    assert xp.thread_for({**DRAFT, "lead": "news"}, "C", True) == ("OpenAI announced GPT-6.", "Take C.")
    assert xp.thread_for(DRAFT, "A", False) == ("Take A.", "")
    assert xp.thread_for({**DRAFT, "takes": []}, "N", True) == ("OpenAI announced GPT-6.", "")


def test_one_post_per_gap_oldest_first(poster):
    poster["tap"]("approve", OTHER, "A", when=NOW - timedelta(minutes=14))
    poster["tap"]("approve", KEY, "B", when=NOW - timedelta(minutes=11))
    poster["run"]()
    assert [p[0] for p in poster["client"].posts] == ["Take A.", "OpenAI announced GPT-6."]   # OTHER only
    poster["run"](when=NOW + timedelta(minutes=30))
    assert len(poster["client"].posts) == 2                     # still inside the 60-minute gap
    poster["run"](when=NOW + timedelta(minutes=61))
    assert poster["client"].posts[2][0] == "Take B."
    assert poster["book_now"]()["daily"]["count"] == 2


def test_undo_takes_it_off_and_queue_again_puts_it_back(poster):
    poster["tap"]("approve", when=NOW - timedelta(minutes=12))
    poster["tap"]("cancel", when=NOW - timedelta(minutes=11))
    poster["run"]()
    assert poster["client"].posts == []
    poster["tap"]("approve", choice="C", when=NOW - timedelta(minutes=10))
    poster["run"]()
    assert poster["client"].posts[0][0] == "Take C."


def test_a_run_that_died_mid_post_is_never_retried(poster):
    poster["tap"]("approve", when=NOW - timedelta(minutes=10))
    poster["book"].write_text(json.dumps({"posts": {KEY: {"status": "posting", "at": NOW.isoformat()}}}))
    poster["run"]()
    assert poster["client"].posts == []
    assert poster["book_now"]()["posts"][KEY]["status"] == "unknown"
    assert "Check your X profile" in poster["telegram"].sent[0]


def test_an_unclear_answer_is_not_retried(poster):
    poster["client"] = Client([TwitterAPIError(0, "Twitter API network error: timed out")])
    poster["tap"]("approve", when=NOW - timedelta(minutes=10))
    assert poster["run"]() == 1
    poster["run"](when=NOW + timedelta(hours=2))
    assert len(poster["client"].posts) == 1
    assert poster["book_now"]()["posts"][KEY]["status"] == "unknown"


def test_an_empty_id_counts_as_unclear(poster):
    poster["client"] = Client([""])
    poster["tap"]("approve", when=NOW - timedelta(minutes=10))
    poster["run"]()
    assert poster["book_now"]()["posts"][KEY]["status"] == "unknown"


def test_a_refused_login_pauses_and_keeps_the_queue(poster):
    poster["client"] = Client([AuthenticationError("expired")])
    poster["tap"]("approve", when=NOW - timedelta(minutes=10))
    assert poster["run"]() == 1
    book = poster["book_now"]()
    assert KEY not in book["posts"] and "expired" in book["paused_reason"]
    assert "paused" in poster["telegram"].sent[0]
    poster["run"](when=NOW + timedelta(hours=1))
    assert len(poster["client"].posts) == 1                     # no knocking every run
    poster["run"](when=NOW + timedelta(hours=7))
    assert len(poster["client"].posts) == 3                     # one more try, posted with its reply
    assert len(poster["telegram"].sent) == 2                    # one pause notice, then the post


def test_a_failed_mark_push_posts_nothing(poster):
    poster["push_ok"] = False
    poster["tap"]("approve", when=NOW - timedelta(minutes=10))
    assert poster["run"]() == 1
    assert poster["client"].posts == []


def test_stale_and_too_long_threads_are_dropped_with_a_note(poster):
    poster["tap"]("approve", when=NOW - timedelta(hours=13))
    poster["state"].write_text(json.dumps({"x_drafts": {KEY: DRAFT, OTHER: {**DRAFT, "takes": ["x" * 281]}}}))
    poster["tap"]("approve", OTHER, "A", when=NOW - timedelta(minutes=10))
    poster["run"]()
    posts = poster["book_now"]()["posts"]
    assert posts[KEY]["status"] == "expired" and posts[OTHER]["status"] == "too_long"
    assert poster["client"].posts == []
    # Both drafts keep their Post on X buttons, for posting by hand.
    assert all(rows[1][0]["text"].startswith("✅ Post") for _, rows in poster["telegram"].edits)


def test_a_tap_before_the_draft_is_saved_waits(poster):
    poster["state"].write_text(json.dumps({"x_drafts": {}}))
    poster["tap"]("approve", when=NOW - timedelta(minutes=20))
    poster["run"]()
    assert poster["book_now"]()["posts"] == {}                  # still waiting for the news run's save
    poster["run"](when=NOW + timedelta(hours=3))
    assert poster["book_now"]()["posts"][KEY]["status"] == "missing"


def test_a_failed_reply_still_counts_as_posted(poster):
    poster["client"] = Client(["101", TwitterAPIError(0, "Twitter API network error: reset")])
    poster["tap"]("approve", when=NOW - timedelta(minutes=10))
    assert poster["run"]() == 0
    record = poster["book_now"]()["posts"][KEY]
    assert record["status"] == "posted" and "reset" in record["reply_failed"]
    assert "<code>OpenAI announced GPT-6.</code>" in poster["telegram"].sent[-1]


def test_off_by_default(poster):
    poster["cfg"].write_text(yaml.safe_dump({}))
    poster["tap"]("approve", when=NOW - timedelta(minutes=10))
    assert poster["run"]() == 0 and poster["client"].posts == []


@pytest.mark.parametrize("args", [("approve", "nothex", "A", "1"), ("approve", KEY, "Z", "1"),
                                  ("approve", KEY, "A", "1; rm"), ("delete", KEY, "A", "1")])
def test_bad_taps_are_refused(tmp_path, args):
    with pytest.raises(ValueError):
        xp.record(*args, NOW, tmp_path)


def test_news_drafts_get_queue_buttons_and_are_saved_for_the_poster(env, monkeypatch):
    takes_on(env)
    config = yaml.safe_load(env["cfg"].read_text())
    config["x_posting"] = {"enabled": True}
    env["cfg"].write_text(yaml.safe_dump(config))
    builder(monkeypatch)
    assert news_run(env) == 0
    keyboard = env["sent"][0]["reply_markup"]["inline_keyboard"]
    key = keyboard[0][0]["callback_data"].split(":")[1]
    assert [b["text"] for b in keyboard[0]] == ["🤖 Queue A", "🤖 Queue B", "🤖 Queue C"]
    assert keyboard[0][1]["callback_data"] == f"xa:{key}:B"
    assert keyboard[1][0]["text"] == "✅ Post A on X"           # posting by hand still works
    saved = json.loads(env["state"].read_text())["x_drafts"][key]
    assert saved["takes"][0] == "Take one about GPT-6." and saved["post"].startswith("OpenAI announced GPT-6.")


def test_queue_buttons_stay_off_until_enabled(env, monkeypatch):
    takes_on(env)
    builder(monkeypatch)
    news_run(env)
    assert not any("callback_data" in b for row in env["sent"][0]["reply_markup"]["inline_keyboard"] for b in row)
    assert "x_drafts" not in json.loads(env["state"].read_text())


def test_saved_drafts_are_forgotten_after_two_days(tmp_path):
    state = newsbot.load_state(tmp_path / "s.json")
    state["x_drafts"] = {"old": {"ts": (NOW - timedelta(hours=49)).isoformat()}, "new": {"ts": NOW.isoformat()}}
    newsbot.save_state(state, NOW, tmp_path / "s.json")
    assert list(json.loads((tmp_path / "s.json").read_text())["x_drafts"]) == ["new"]


def test_an_unsigned_refusal_means_nothing_was_posted(poster):
    poster["client"] = Client([TwitterAPIError(0, "REFUSING unsigned write: x-client-transaction-id is not available")])
    poster["tap"]("approve", when=NOW - timedelta(minutes=10))
    poster["run"]()
    book = poster["book_now"]()
    assert KEY not in book["posts"] and "sign" in book["paused_reason"]   # still queued, retried later


def test_a_fresh_tap_waits_so_undo_can_land(poster):
    poster["tap"]("approve", when=NOW - timedelta(minutes=1))
    poster["run"]()
    assert poster["client"].posts == []
    poster["tap"]("cancel", when=NOW + timedelta(minutes=2))
    poster["run"](when=NOW + timedelta(minutes=10))
    assert poster["client"].posts == []


def test_a_failed_stage_is_not_reported_as_pushed(tmp_path, monkeypatch):
    calls = []

    def fake_run(args, cwd=None):
        calls.append(args[1])
        return types.SimpleNamespace(returncode=1 if args[1] == "add" else 0)
    monkeypatch.setattr(xp.subprocess, "run", fake_run)
    assert xp.git_push("x") is False and calls == ["add"]


def test_gaps_are_random_between_the_two_settings(monkeypatch):
    gaps = {round(xp.random_gap({"min_gap_minutes": 15, "max_gap_minutes": 40})) for _ in range(200)}
    assert min(gaps) >= 15 and max(gaps) <= 40 and len(gaps) > 15


def test_next_wait_follows_the_gap_the_undo_window_and_the_pause(poster):
    wait = lambda when=NOW: xp.next_wait(when, poster["cfg"], poster["book"], poster["events"], poster["state"])
    assert wait() == -1                                         # nothing queued
    poster["tap"]("approve", when=NOW - timedelta(minutes=2))
    assert wait() == 3 * 60 + 5                                 # the rest of the 5-minute Undo window
    poster["book"].write_text(json.dumps({"posts": {}, "next_post_at": (NOW + timedelta(minutes=20)).isoformat()}))
    assert wait() == 20 * 60 + 5
    poster["book"].write_text(json.dumps({"posts": {}, "paused_until": (NOW + timedelta(hours=1)).isoformat()}))
    assert wait() == -1
    poster["book"].write_text(json.dumps({"posts": {}}))
    poster["state"].write_text(json.dumps({"x_drafts": {}}))
    assert wait() == -1                                         # its draft isn't saved yet


def check(monkeypatch, verified, me):
    auth = types.ModuleType("twitter_cli.auth")
    auth.load_from_env = lambda: {"auth_token": "a", "ct0": "c"}
    auth.verify_cookies = lambda *args: verified
    monkeypatch.setitem(sys.modules, "twitter_cli.auth", auth)
    client = types.SimpleNamespace(fetch_me=me)
    telegram = xp.Silent()
    monkeypatch.setattr(xp, "load_book", lambda: {"posts": {}})
    return xp.check_login(telegram, lambda: client), telegram.sent[-1]


def test_check_login_asks_x_whose_account_it_is(monkeypatch):
    code, said = check(monkeypatch, {}, lambda: types.SimpleNamespace(screen_name="ainews"))
    assert code == 0 and "@ainews" in said


def test_check_login_reports_a_refusal_or_no_answer(monkeypatch):
    def refused():
        raise TwitterAPIError(401, "Twitter API error 401")
    code, said = check(monkeypatch, {}, refused)
    assert code == 1 and "refused" in said and "fresh cookies" in said

    def unclear():
        raise TwitterAPIError(0, "Failed to fetch current user info")
    code, said = check(monkeypatch, {}, unclear)
    assert code == 1 and "could not say" in said


def test_today_count_shows_posted_queued_and_slots_left(poster):
    s = xp.settings({"x_posting": {"max_per_day": 3}})
    poster["book"].write_text(json.dumps({"posts": {}, "daily": {"date": "2026-11-06", "count": 1}}))
    poster["tap"]("approve", when=NOW - timedelta(minutes=10))
    counts = xp.today_counts(NOW, s, poster["book"], poster["events"])
    assert counts == {"posted": 1, "queued": 1, "cap": 3, "left": 1}
    assert "1 of 3 posted · 1 queued · ⚠️ <b>1 slot left</b>" in xp.today_line(counts)
    poster["tap"]("approve", OTHER, "A", when=NOW - timedelta(minutes=9))
    assert "no slots left" in xp.today_line(xp.today_counts(NOW, s, poster["book"], poster["events"]))
    # Yesterday's posts don't count, and neither do expired taps.
    later = NOW + timedelta(days=1)
    assert xp.today_counts(later, s, poster["book"], poster["events"])["posted"] == 0
    assert xp.today_counts(later, s, poster["book"], poster["events"])["queued"] == 0


def test_posted_message_and_taps_carry_the_count(poster):
    poster["tap"]("approve", when=NOW - timedelta(minutes=10))
    xp.tell_today("approve", KEY, poster["telegram"], NOW, poster["cfg"], poster["state"],
                  poster["book"], poster["events"])
    assert "Queued for X: <i>OpenAI releases GPT-6</i>" in poster["telegram"].sent[-1]
    assert "0 of 12 posted · 1 queued · 11 slots left" in poster["telegram"].sent[-1]
    poster["run"]()
    assert "1 of 12 posted · 0 queued · 11 slots left" in poster["telegram"].sent[-1]


def test_drafts_show_the_count_when_the_poster_is_on(env, monkeypatch):
    takes_on(env)
    config = yaml.safe_load(env["cfg"].read_text())
    config["x_posting"] = {"enabled": True}
    env["cfg"].write_text(yaml.safe_dump(config))
    builder(monkeypatch)
    monkeypatch.setattr(xp, "today_counts", lambda now, s: {"posted": 11, "queued": 0, "cap": 12, "left": 1})
    news_run(env)
    assert env["sent"][0]["text"].endswith("11 of 12 posted · 0 queued · ⚠️ <b>1 slot left</b>")


PACK = {"title": "Britain seeks AI accord", "url": "https://news.test/accord", "source": "Bloomberg",
        "light": True, "summary_only": True, "posts": [{"text": "Draft one.", "picture": None, "verify_chart": False},
                                                       {"text": "Draft two.", "picture": None, "verify_chart": False}],
        "details": [], "check": "", "album": [], "dropped": 0}


def test_takes_messages_get_queue_buttons_and_are_saved(tmp_path):
    import article_details as ad
    state = {"details_queue": [{"url": PACK["url"], "kind": "takes", "queued_at": NOW.isoformat()}]}
    sent = []
    ad.process_queue(state, {}, NOW, "t", "c", "k", builder=lambda *a: dict(PACK),
                     sender=lambda token, chat, pack: sent.append(ad.render(pack)[1]), x_posting=True)
    key = ad.x_key(PACK["url"])
    assert [b["text"] for b in sent[0][0]] == ["🤖 Queue 1", "🤖 Queue 2"]
    assert sent[0][0][1]["callback_data"] == f"xa:{key}:2"
    assert state["x_drafts"][key]["takes"] == ["Draft one.", "Draft two."]
    assert key != newsbot.item_id(PACK["url"], "")             # never the news draft's key


def test_takes_messages_have_no_queue_buttons_when_off():
    import article_details as ad
    assert not any("callback_data" in b for row in ad.render(dict(PACK))[1] for b in row)


def test_a_numbered_draft_is_posted_alone(poster):
    pack = {"headline": "Accord", "url": "https://news.test/accord", "post": "", "kind": "pack",
            "takes": ["Draft one.", "Draft two."], "lead": "take", "photo": "", "ts": NOW.isoformat()}
    poster["state"].write_text(json.dumps({"x_drafts": {KEY: pack}}))
    poster["tap"]("approve", choice="2", when=NOW - timedelta(minutes=10))
    poster["run"]()
    assert poster["client"].posts == [("Draft two.", None, None)]
    assert xp.manual_rows(pack, [])[1][0]["text"] == "✅ Post 1 on X"


# ───────────────────────── queueing by replying with a letter ─────────────────────────

THIRD = "00112233445566ff"


@pytest.fixture
def replies(tmp_path):
    """Drafts as the news runs saved them: one older, two from a later run (same start time)."""
    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.safe_dump({"x_posting": {"enabled": True}}))
    state = tmp_path / "state.json"
    earlier = NOW - timedelta(hours=1)
    state.write_text(json.dumps({"x_drafts": {
        KEY: {**DRAFT, "ts": earlier.isoformat()},
        OTHER: {**DRAFT, "headline": "Run two, first", "takes": [], "ts": NOW.isoformat()},
        THIRD: {**DRAFT, "headline": "Run two, second", "ts": NOW.isoformat()},
        "aaaaaaaaaaaaaaaa": {**DRAFT, "kind": "pack", "ts": (earlier + timedelta(minutes=5)).isoformat()},
    }}))
    book = tmp_path / "x_posted.json"
    return lambda choice, sent_at, now=NOW + timedelta(minutes=5): xp.find_draft(
        choice, sent_at, now, cfg, state, book), state, book


def test_a_reply_picks_the_newest_news_draft_before_it(replies):
    find, _, _ = replies
    # Sent between the runs: the earlier run's draft; the detail pack after it has no letters.
    assert find("B", NOW - timedelta(minutes=30)) == KEY


def test_a_reply_never_picks_a_draft_saved_after_it(replies):
    find, _, _ = replies
    with pytest.raises(xp.NoDraft, match="no news draft"):
        find("A", NOW - timedelta(hours=2))


def test_drafts_that_arrived_together_are_refused_with_their_headlines(replies):
    find, _, _ = replies
    with pytest.raises(xp.NoDraft) as refused:
        find("A", NOW + timedelta(minutes=1))
    assert "Run two, first" in str(refused.value) and "Run two, second" in str(refused.value)


def test_a_letter_the_draft_lacks_or_a_posted_draft_is_refused(replies):
    find, state, book = replies
    with pytest.raises(xp.NoDraft, match="takes A–C"):
        find("D", NOW - timedelta(minutes=30))
    with pytest.raises(xp.NoDraft, match="letter"):
        find("2", NOW - timedelta(minutes=30))
    book.write_text(json.dumps({"posts": {KEY: {"status": "posted", "at": NOW.isoformat(), "id": "1"}}}))
    with pytest.raises(xp.NoDraft, match="already done"):
        find("A", NOW - timedelta(minutes=30))


def test_an_old_draft_is_refused(replies):
    find, _, _ = replies
    with pytest.raises(xp.NoDraft, match="too old"):
        find("A", NOW - timedelta(minutes=30), now=NOW + timedelta(hours=13))


def test_the_reply_confirmation_names_the_story_and_has_undo(replies, tmp_path):
    _, state, book = replies
    telegram = Spy()
    xp.tell_reply(KEY, "B", telegram, NOW, tmp_path / "config.yaml", state, book, tmp_path / "taps")
    text, buttons = telegram.said[0]
    assert "Queued B for X" in text and "OpenAI releases GPT-6" in text and "Take B." in text
    assert buttons == [[{"text": "⏳ Queued B for X · tap to undo", "callback_data": f"xc:{KEY}:ABC"}]]


class Spy:
    def __init__(self):
        self.said = []

    def say(self, text, buttons=None, quiet=False):
        self.said.append((text, buttons))


def test_record_latest_saves_the_tap_and_prints_its_key(replies, tmp_path, monkeypatch, capsys):
    _, state, book = replies
    monkeypatch.setattr(newsbot, "STATE_PATH", state)
    monkeypatch.setattr(xp, "POSTED_PATH", book)
    monkeypatch.setattr(xp, "EVENTS_DIR", tmp_path / "taps")
    monkeypatch.setattr(xp, "find_draft", lambda choice, sent_at, now: KEY)
    monkeypatch.setattr(xp, "record", lambda action, key, choice, message_id, now: tmp_path / f"{key}.json")
    sent = str(int((NOW - timedelta(minutes=30)).timestamp()))
    assert xp.main(["--record", "approve", "--key", "latest", "--choice", "B", "--sent-at", sent]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1] == KEY


def test_record_latest_without_a_draft_saves_nothing_and_says_why(tmp_path, monkeypatch, capsys):
    def nothing(choice, sent_at, now):
        raise xp.NoDraft("no news draft to queue.")
    monkeypatch.setattr(xp, "find_draft", nothing)
    monkeypatch.setattr(xp, "record", lambda *a: pytest.fail("nothing must be saved"))
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    assert xp.main(["--record", "approve", "--key", "latest", "--choice", "B", "--sent-at", "1765000000"]) == 0
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert "Not queued" in last and not re.fullmatch(r"[0-9a-f]{16}", last)
    with pytest.raises(ValueError):
        xp.main(["--record", "approve", "--key", "latest", "--choice", "B", "--sent-at", "soon"])


def test_a_reply_after_whats_hot_is_refused(replies):
    find, state, _ = replies
    drafts = json.loads(state.read_text())
    drafts["x_drafts"]["bbbbbbbbbbbbbbbb"] = {**DRAFT, "kind": "trending", "group": ["bbbbbbbbbbbbbbbb"],
                                              "ts": (NOW - timedelta(minutes=40)).isoformat()}
    state.write_text(json.dumps(drafts))
    with pytest.raises(xp.NoDraft, match="What's hot"):
        find("A", NOW - timedelta(minutes=30))
    assert find("A", NOW - timedelta(minutes=45)) == KEY   # sent before What's hot: still the news draft


DEBATE_KEY = "00112233445566ff"
DEBATE = {"headline": "Is Bash enough? (Bash is enough)", "url": "https://news.test/thread", "post": "", "kind": "pack",
          "takes": ["Side post 1.", "Side post 2.", "Side post 3."], "lead": "take", "photo": "", "ts": NOW.isoformat()}


def save_debate(poster, key=DEBATE_KEY, **change):
    folder = poster["state"].parent / xp.DEBATE_DRAFTS
    folder.mkdir(exist_ok=True)
    (folder / f"{key}.json").write_text(json.dumps({**DEBATE, **change}))
    return folder


def test_a_queued_debate_post_is_posted_exactly_as_shown_beside_the_news(poster):
    save_debate(poster)
    poster["tap"]("approve", DEBATE_KEY, "2", NOW - timedelta(minutes=10))
    assert xp.next_wait(NOW, poster["cfg"], poster["book"], poster["events"], poster["state"]) >= 0
    assert poster["run"]() == 0
    assert poster["client"].posts == [("Side post 2.", None, None)]
    assert poster["telegram"].edits[-1][1][-1] == [{"text": "📖 Read article", "url": "https://news.test/thread"}]
    poster["tap"]("approve", KEY, "B", NOW)   # the news drafts still work, after the gap
    poster["run"](NOW + timedelta(hours=2))
    assert poster["client"].posts[1][0] == "Take B."


def test_a_bare_letter_never_means_a_debate_post(replies):
    find, state, _ = replies
    folder = state.parent / xp.DEBATE_DRAFTS
    folder.mkdir()
    (folder / f"{DEBATE_KEY}.json").write_text(json.dumps({**DEBATE, "ts": (NOW - timedelta(minutes=40)).isoformat()}))
    assert DEBATE_KEY in xp.load_drafts(state)
    assert find("B", NOW - timedelta(minutes=30)) == KEY   # the news draft, though the debate posts are newer


def test_old_debate_drafts_are_deleted_and_broken_ones_ignored(poster):
    folder = save_debate(poster)
    save_debate(poster, "ffeeddccbbaa0011", ts=(NOW - timedelta(days=3)).isoformat())
    (folder / "aaaaaaaaaaaaaaab.json").write_text("{not json")
    assert set(xp.debate_drafts(folder)) == {DEBATE_KEY, "ffeeddccbbaa0011"}
    assert poster["run"]() == 0
    assert set(xp.debate_drafts(folder)) == {DEBATE_KEY}


def test_a_dry_run_deletes_no_debate_drafts(poster):
    folder = save_debate(poster, ts=(NOW - timedelta(days=3)).isoformat())
    poster["run"](dry_run=True)
    assert set(xp.debate_drafts(folder)) == {DEBATE_KEY}
