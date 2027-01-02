"""What's hot (hot_posts.py): a dozen posts a day on what people discuss on Reddit and X."""
import json
import random
from datetime import datetime, timedelta, timezone

import pytest
import yaml

import article_details as ad
import debates as db
import hot_posts as hp
import newsbot as nb
import trending as tr
import x_poster as xp

DAY = datetime(2027, 1, 2, tzinfo=nb.IST)
CFG = {**hp.DEFAULTS, "enabled": True}


def ist(clock):
    hour, minute = clock.split(":")
    return DAY.replace(hour=int(hour), minute=int(minute)).astimezone(timezone.utc)


NOW = ist("13:50")


# ───────────────────────── when ─────────────────────────

def test_two_posts_are_due_at_each_time_and_twenty_by_the_evening():
    assert hp.settings(nb.load_config())["times_ist"] == CFG["times_ist"] == [f"{h:02}:00" for h in range(4, 23, 2)]
    due = {clock: hp.posts_due(CFG, {}, ist(clock))[0] for clock in ("03:59", "04:00", "05:59", "06:00")}
    assert due == {"03:59": 0, "04:00": 2, "05:59": 2, "06:00": 3}   # 4 by 06:00, at most 3 a run
    marker = {"date": "2027-01-02", "count": 0, "slot": 0, "tries": 0}
    total = 0
    for clock in CFG["times_ist"]:
        count, slot = hp.posts_due(CFG, marker, ist(clock))
        marker = {**hp.started(marker, slot, ist(clock)), "count": marker["count"] + count}
        total += count
        assert hp.posts_due(CFG, marker, ist(clock))[0] == 0   # nothing more until the next time
    assert total == 20


def test_a_missed_time_is_caught_up_but_a_failing_one_is_tried_only_twice():
    marker = {"date": "2027-01-02", "count": 2, "slot": 1, "tries": 1}
    assert hp.posts_due(CFG, marker, ist("10:05")) == (3, 4)   # 6 behind, 3 at a time
    for _ in range(hp.MAX_TRIES):
        assert hp.posts_due(CFG, marker, ist("10:05"))[0]
        marker = hp.started(marker, 4, ist("10:05"))
    assert hp.posts_due(CFG, marker, ist("10:20"))[0] == 0
    assert hp.posts_due(CFG, marker, ist("19:00"))[0] == 3


def test_a_new_day_starts_from_zero_and_old_entries_are_dropped():
    old, fresh = (NOW - timedelta(days=8)).isoformat(), (NOW - timedelta(days=1)).isoformat()
    marker = hp.started({"date": "2027-01-01", "count": 12, "slot": 6, "tries": 2, "seen": {"a": old, "b": fresh},
                         "topics": [{"topic": "Old", "ts": old}, {"topic": "New", "ts": fresh}]}, 3, NOW)
    assert (marker["count"], marker["tries"]) == (0, 1)
    assert list(marker["seen"]) == ["b"] and [t["topic"] for t in marker["topics"]] == ["New"]


def test_switched_off_means_never_due():
    assert hp.posts_due({**CFG, "enabled": False}, {}, NOW) == (0, 0)


# ───────────────────────── sources ─────────────────────────

def reddit_post(pid, title, likes, comments, hours=4, **extra):
    return {"id": pid, "title": title, "url": f"https://www.reddit.com/r/ClaudeAI/comments/{pid}/x/", "likes": likes,
            "comments": comments, "postedAt": (NOW - timedelta(hours=hours)).isoformat(), **extra}


THREADS = {"posts": [
    reddit_post("aaa", "Opus keeps rewriting code I told it not to touch", 900, 400),
    reddit_post("bbb", "Small thread, big argument", 20, 90),
    reddit_post("ccc", "Nobody cares", 12, 3),
    reddit_post("ddd", "Yesterday's news", 5000, 900, hours=50),
    reddit_post("eee", "Weekly megathread", 500, 500, stickied=True),
]}
SIGNALS = {"v": 1, "at": (NOW - timedelta(hours=1)).isoformat(), "status": "ok",
           "trends": [{"name": "Opus Alters Code Without Permission", "posts": "83,443 posts", "id": "77", "hook": ""}],
           "talk": [{"handle": "somedev", "snippet": "Opus changed three files I never mentioned. " + "Real detail. " * 20,
                     "likes": 6000, "post": "https://x.com/somedev/status/123"}],
           "links": [{"url": "https://lab.test/grok", "handles": ["aaron", "ann"], "shares": 2, "likes": 800,
                      "snippet": "Grok 5 scores 60 on the index, and people can't get access to it yet. " * 3,
                      "post": "https://x.com/ann/status/456"}]}


def test_reddit_keeps_threads_with_enough_votes_or_comments():
    items = hp.reddit_items(THREADS, "ClaudeAI", NOW, CFG)
    assert [i["title"][:5] for i in items] == ["Opus ", "Small"]
    assert items[0]["signal"] == "900 upvotes, 400 comments on r/ClaudeAI, 4h old"
    assert items[0]["key"] == db.card_key(items[0]["url"])   # the same key as a debate on that thread


def test_x_links_never_carry_a_handle():
    items = hp.x_items(SIGNALS)
    assert [i["url"] for i in items] == ["https://x.com/i/trending/77", "https://x.com/i/status/123",
                                         "https://x.com/i/status/456"]
    assert items[2]["link"] == "https://lab.test/grok" and "shared by 2 people" in items[2]["signal"]
    assert [i["handle"] for i in items] == ["", "somedev", "ann"]   # the author, not whoever shared it first
    assert hp.x_items(None) == []


@pytest.fixture
def reddit(monkeypatch):
    """A Reddit that answers from THREADS, for one subreddit."""
    monkeypatch.setenv("MONID_API_KEY", "k")
    monkeypatch.setattr(db, "monid", lambda endpoint, body, key, deadline: THREADS)


def test_one_failing_subreddit_leaves_the_others_and_a_silent_reddit_is_reported(monkeypatch, reddit):
    def monid(endpoint, body, key, deadline):
        if body["subreddit"] == "down":
            raise tr.MonidError("Reddit's side answered 404")
        return THREADS
    monkeypatch.setattr(db, "monid", monid)
    items, note = hp.load_reddit(NOW, {**CFG, "reddit_subreddits": ["down", "ClaudeAI"]})
    assert len(items) == 2 and note == ""
    items, note = hp.load_reddit(NOW, {**CFG, "reddit_subreddits": ["down"]})
    assert items == [] and note.startswith("⚠️ Reddit gave nothing")
    monkeypatch.delenv("MONID_API_KEY")
    assert "MONID_API_KEY" in hp.load_reddit(NOW, CFG)[1]


# ───────────────────────── picking ─────────────────────────

ITEMS = [*hp.reddit_items(THREADS, "ClaudeAI", NOW, CFG), *hp.x_items(SIGNALS)]   # 1, 2 Reddit; 3 trend; 4, 5 X


def test_a_topic_joins_reddit_and_x_and_never_rests_on_a_headline_alone():
    picks = hp.read_picks({"picks": [
        {"items": [3], "topic": "Only a headline", "why": ""},
        {"items": [3, 1, 4], "topic": "Opus edits code nobody asked it to", "why": "People are annoyed."},
        {"items": [1], "topic": "Used already"}, {"items": [99, "x"], "topic": "Made up"},
        {"items": 5, "topic": "Grok 5 beats 7 rivals", "why": "It scored 99."}]}, ITEMS)
    assert [p["topic"] for p in picks][0] == "Opus edits code nobody asked it to" and len(picks) == 2
    assert [i["from"] for i in picks[0]["items"]] == ["reddit", "x", "x"] and picks[0]["items"][-1]["trend"]
    assert picks[1]["topic"].startswith("Grok 5 scores 60") and picks[1]["why"] == ""   # invented numbers are dropped


def test_sloppy_line_numbers_are_understood():
    for raw in ({"items": ["1"]}, {"items": "[1]"}, {"item": 1}, {"n": "1."}, {"items": [1, "1", "#1", None, "one"]}):
        assert hp.line_numbers(raw) == [1], raw
    assert hp.line_numbers({"topic": "no lines"}) == []
    for raw in (["line 3", 17.0], ["3. [r/ClaudeAI] Opus, again (900 upvotes)", "17. [X] @dev: Hi (5 likes)"],
                [{"n": 3}, {"line": "17"}], "3, 17", ["Item 3", "#17"]):
        assert hp.line_numbers({"items": raw}) == [3, 17], raw
    assert hp.line_numbers({"items": "3. [r/ClaudeAI] Opus, 17 times (900 upvotes)"}) == [3]
    assert hp.line_numbers({"items": ["3 reasons to switch", "2027 is the year", None]}) == []
    assert hp.line_numbers({"items": [ITEMS[1]["title"].upper()]}, ITEMS) == [2]


def test_the_log_shows_how_an_unusable_pick_is_written_but_not_what_it_says():
    assert hp.shape(["12. [r/ClaudeAI] Secret words (900 upvotes)"]) == "9. [a/a] a (9 a)"
    assert hp.shape([]) == "[]" and hp.shape(None) == "a"


def test_the_pick_prompt_names_what_was_already_sent():
    prompt = hp.pick_prompt(ITEMS, 4, {"topics": [{"topic": "Grok 5 access"}]}, {})
    assert "- Grok 5 access" in prompt and "1. [r/ClaudeAI] Opus keeps" in prompt and "Mix Reddit and X" in prompt
    assert "Mix Reddit and X" not in hp.pick_prompt(ITEMS[:2], 4, {"topics": []}, {})


# ───────────────────────── writing ─────────────────────────

COMMENTS = [{"text": "It rewrote my config and I only found out in review, which cost me 40 minutes.", "note": "300 upvotes"},
            {"text": "Works fine here if you pin the files it may edit before starting the session.", "note": "answers [1]"}]
GOOD = "Claude Opus users say it edits files they never mentioned. Pinning the files first is a chore, and it should be the default."
WRITTEN = {"summary": "People say Opus edits files they didn't name. Some pin files first.",
           "posts": [{"text": GOOD},
                     {"text": "I tested Opus and it changed my files."},                          # made-up experience
                     {"text": "Opus got 75% worse at leaving code alone, say developers."},       # a number from nowhere
                     {"text": "Reddit is furious with Claude Opus over unwanted edits."},         # names the place
                     {"text": "It rewrote my config and I only found out in review, says an Opus user."},   # copied
                     {"text": "Opus edits stray files. I'd give up some benchmark points for one that stays put."}],   # the prompt's
           "check": "Opus edits files that were not mentioned"}


@pytest.fixture
def writer(monkeypatch):
    prompts = []
    monkeypatch.setattr(db, "read_post", lambda url, deadline: "Third time this week that Opus touched files I excluded.")
    monkeypatch.setattr(db, "read_comments", lambda url, deadline: COMMENTS)
    monkeypatch.setattr(ad, "fetch_article", lambda url: {"title": "Grok 5", "text": "Grok 5 is in closed beta."})
    monkeypatch.setattr(db, "ask_writer", lambda prompt, models, key: (prompts.append(prompt), (WRITTEN, False))[1])
    return prompts


def topic(*numbers, name="Opus edits code nobody asked it to"):
    return {"topic": name, "why": "People are annoyed.", "items": [ITEMS[n - 1] for n in numbers]}


def test_posts_are_written_from_what_people_said_and_bad_drafts_are_dropped(writer):
    pack = hp.write(topic(1, 4, 3), {}, "k", random.Random(1))
    assert [p["text"] for p in pack["posts"]] == [GOOD]
    assert pack["summary"].startswith("People say Opus") and pack["check"]
    for said in ("Third time this week", "pin the files it may edit", "POST BY @somedev", "TRENDING ON X: Opus Alters"):
        assert said in writer[0], said


def test_a_summary_with_an_invented_number_falls_back_to_the_reason_it_was_picked(writer, monkeypatch):
    bad = {**WRITTEN, "summary": "98% of people are angry."}
    monkeypatch.setattr(db, "ask_writer", lambda *args: (bad, False))
    assert hp.write(topic(1), {}, "k")["summary"] == "People are annoyed."


def test_overclaiming_and_mutable_drafts_go_but_a_topic_never_loses_its_last_one(monkeypatch):
    def answers(**by_draft):
        def call(text, questions, key, model):
            score = {"honest": 0.9, "alone": 0.9, "human": 3, "reach": 2, "turnoff": 0.3}
            out = {}
            for name in questions:
                kind, n = name[:-1], name[-1]
                value = by_draft.get(f"d{n}", {}).get(kind, score[kind])
                out[name] = {"score" if kind in ("human", "reach") else "noul": value}
            return out
        monkeypatch.setattr(nb, "call_decisions", call)
        return [p["text"] for p in hp.rank([{"text": t} for t in "abc"], "m", {"decision_model": "d"}, "k")]
    assert answers(d1={"honest": 0.2}, d2={"reach": 1}) == ["c", "b"]
    assert answers(d1={"turnoff": 0.9}, d2={"turnoff": 0.95}, d3={"turnoff": 0.85}) == ["c"]

    def down(*args):
        raise nb.GeminiUnavailable("busy")
    monkeypatch.setattr(nb, "call_decisions", down)
    assert len(hp.rank([{"text": "a"}, {"text": "b"}], "m", {"decision_model": "d"}, "k")) == 2


def test_line_numbers_in_one_string_are_read_and_an_unusable_pick_logs_only_its_shape(caplog):
    assert len(hp.read_picks({"picks": [{"items": "1, 2", "topic": "Opus edits code"}]}, ITEMS)[0]["items"]) == 2
    assert hp.read_picks({"picks": [{"items": ["someone said this"], "topic": "Private words"}]}, ITEMS) == []
    assert "items list, topic str" in caplog.text and "Private" not in caplog.text and "someone" not in caplog.text


def test_untranslated_chinese_never_goes_out(writer, monkeypatch):
    mixed = {"summary": "大家都在说 Opus.", "check": "阿里", "posts": [{"text": "Opus 改了我的代码, users say."}, {"text": GOOD}]}
    monkeypatch.setattr(db, "ask_writer", lambda *args: (mixed, False))
    pack = hp.write(topic(1), {}, "k")
    assert [p["text"] for p in pack["posts"]] == [GOOD] and pack["summary"] == "People are annoyed." and pack["check"] == ""
    assert hp.read_picks({"picks": [{"items": [1], "topic": "阿里开源"}]}, ITEMS) == []


def test_a_thread_nobody_can_read_costs_no_gemini_request(writer, monkeypatch):
    def gone(*args):
        raise tr.MonidError("Reddit's side answered 404")
    gone.__name__ = "read"
    monkeypatch.setattr(db, "read_post", gone)
    monkeypatch.setattr(db, "read_comments", gone)
    assert hp.write(topic(1), {}, "k") is None and writer == []


# ───────────────────────── the message ─────────────────────────

PACK = {"posts": [{"text": GOOD}, {"text": "B & <b>"}], "summary": "What people say.", "check": "A claim",
        "written_by": "", "small": False}


def test_one_topic_is_one_message_with_copyable_posts_and_every_button():
    text, buttons = hp.message(topic(1, 4, 3), PACK, "a" * 16)
    assert f"<b>A · Draft</b>\n<code>{nb.html.escape(GOOD)}</code>" in text and "<b>B · Draft</b>\n<code>B &amp; &lt;b&gt;</code>" in text
    assert "900 upvotes" in text and "What people say." in text and "somedev" not in text
    assert [b["callback_data"] for b in buttons[0]] == [f"xa:{'a' * 16}:A", f"xa:{'a' * 16}:B"]
    assert [b["text"] for b in buttons[1]] == ["✅ Post A on X", "✅ Post B on X"]
    assert [b["text"] for b in buttons[2]] == ["💬 r/ClaudeAI", "💬 Post on X", "📈 X trend"]
    assert len(hp.message(topic(1), PACK)[1]) == 2   # no Queue row with the X poster off


def test_the_longest_message_fits_telegram():
    long = {**PACK, "posts": [{"text": "p" * 280}] * 3, "summary": "s" * 450, "check": "c" * 220, "small": True}
    assert len(hp.message(topic(1, 4, 3), long, "a" * 16, "n" * 300)[0]) <= ad.TELEGRAM_LIMIT


# ───────────────────────── one run ─────────────────────────

@pytest.fixture
def bot(monkeypatch, tmp_path, writer, reddit):
    sent = []
    monkeypatch.setattr(hp, "MARKER_PATH", tmp_path / "hot_posts.json")
    monkeypatch.setattr(db, "MARKER_PATH", tmp_path / "debates.json")
    monkeypatch.setattr(nb, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(xp, "today_counts", lambda now, s: {"posted": 1, "queued": 0, "cap": 30, "left": 29})
    monkeypatch.setattr(hp.monid_x, "load", lambda now, cfg, slot: (SIGNALS, ""))
    monkeypatch.setattr(nb, "load_config", lambda path=None: {
        "settings": {}, "x_posting": {"enabled": True}, "hot_posts": {"enabled": True, "monid_x": True,
                                                                                  "reddit_subreddits": ["ClaudeAI"]}})
    monkeypatch.setattr(ad, "call_gemini", lambda *args, **kwargs: {"picks": [
        {"items": [1, 3], "topic": "Opus edits code", "why": "Annoying."}, {"items": [5], "topic": "Grok 5 access"},
        {"items": [4], "topic": "Third"}, {"items": [2], "topic": "Fourth"}]})
    monkeypatch.setattr(db, "say", lambda token, chat, text, buttons=None, quiet=False: sent.append((text, buttons, quiet)))
    for name, value in (("TELEGRAM_BOT_TOKEN", "t"), ("TELEGRAM_CHAT_ID", "c"), ("GEMINI_API_KEY", "k")):
        monkeypatch.setenv(name, value)
    return sent


def marker():
    return json.loads(hp.MARKER_PATH.read_text(encoding="utf-8"))


def test_a_due_run_sends_its_share_and_remembers_it(bot):
    first = ist("04:01")
    assert hp.run(now=first) == 0
    assert len(bot) == 2 and [quiet for *_, quiet in bot] == [False, True]   # one sound per batch
    assert marker()["count"] == 2 and [t["topic"] for t in marker()["topics"]] == ["Opus edits code", "Grok 5 access"]
    assert hp.run(now=first + timedelta(minutes=15)) == 0 and len(bot) == 2


def test_nothing_personal_is_saved_in_the_public_repo(bot, tmp_path):
    hp.run(now=ist("04:01"))
    saved = "".join(path.read_text(encoding="utf-8") for path in tmp_path.glob("*.json"))
    for private in ("somedev", "@ann", "aaron", "x.com/ann", "Real detail", "pin the files it may edit", "can't get access"):
        assert private not in saved, private


def test_a_queue_button_and_a_bare_letter_find_the_draft(bot):
    hp.run(now=ist("04:01"))
    assert "slots left" in bot[0][0]   # the X poster's count for today
    key = bot[0][1][0][0]["callback_data"].split(":")[1]
    draft = xp.load_drafts(nb.STATE_PATH)[key]
    assert xp.thread_for(draft, "A", False) == (GOOD, "")
    assert xp.draft_letters(draft) == "A"
    assert xp.manual_rows(draft, [{"text": "s"}])[-1] == [{"text": "💬 r/ClaudeAI", "url": ITEMS[0]["url"]}]


def test_a_message_telegram_may_have_got_is_never_sent_again(bot, monkeypatch):
    def timeout(*args, **kwargs):
        raise nb.requests.ReadTimeout("slow")
    monkeypatch.setattr(db, "say", timeout)
    hp.run(now=ist("04:01"))
    assert marker()["count"] == 2 and ITEMS[0]["key"] in marker()["seen"]


def test_a_message_that_surely_failed_is_offered_again(bot, monkeypatch):
    def refused(*args, **kwargs):
        raise nb.TelegramError(500, "Internal Server Error")
    monkeypatch.setattr(db, "say", refused)
    hp.run(now=ist("04:01"))
    assert marker()["count"] == 0 and ITEMS[0]["key"] not in marker()["seen"] and marker()["topics"] == []


def test_gemini_being_down_counts_as_a_try_and_sends_nothing(bot, monkeypatch):
    def down(*args, **kwargs):
        raise nb.GeminiUnavailable("busy")
    monkeypatch.setattr(ad, "call_gemini", down)
    assert hp.run(now=ist("04:01")) == 1
    assert bot == [] and marker()["tries"] == 1 and marker()["count"] == 0


def test_an_answer_with_no_usable_topic_is_asked_for_once_more(bot, monkeypatch):
    answers = [{"picks": []}, {"picks": [{"items": ["1"], "topic": "Opus edits code"}]}]
    monkeypatch.setattr(ad, "call_gemini", lambda *args, **kwargs: answers.pop(0))
    hp.run(now=ist("04:01"))
    assert answers == [] and len(bot) == 1


def test_a_thread_used_for_a_debate_is_left_out(bot, monkeypatch):
    db.MARKER_PATH.write_text(json.dumps({"cards": {ITEMS[0]["key"]: {"ts": NOW.isoformat()}}}), encoding="utf-8")
    items, _ = hp.gather(NOW, hp.settings(nb.load_config()), set(db.recent_cards(tr.load_marker(db.MARKER_PATH), NOW)),
                         paid_slot=1)
    assert ITEMS[0]["key"] not in [item["key"] for item in items] and len(items) == 4


def test_x_giving_nothing_is_mentioned_once_a_day(bot, monkeypatch):
    monkeypatch.setattr(hp.monid_x, "load", lambda now, cfg, slot: (None, "⚠️ No qualifying X posts."))
    hp.run(now=ist("04:01"))
    assert "No qualifying X posts" in bot[0][0] and not any("No qualifying" in text for text, *_ in bot[1:])
    before = len(bot)
    hp.run(now=ist("11:01"))
    assert not any("No qualifying" in text for text, *_ in bot[before:])


def test_a_preview_sends_and_saves_nothing(bot, capsysbinary):
    assert hp.run(preview=True, now=NOW) == 0
    shown = capsysbinary.readouterr().out.decode()
    assert bot == [] and not hp.MARKER_PATH.exists() and GOOD in shown
    assert "somedev" not in shown and "Real detail" not in shown   # the run log is public


def test_the_live_settings_send_twenty_a_day_from_reddit_and_x():
    cfg = hp.settings(nb.load_config())
    assert cfg["enabled"] and cfg["per_day"] == 20 and cfg["reddit"] and cfg["monid_x"]
    assert len(cfg["x_lists"]) == 5
    calls = len(cfg["times_ist"]) * min(7, len(cfg["reddit_subreddits"])) + 2 * hp.MAX_THREADS * cfg["per_day"]
    assert calls <= 150   # of Monid's 200 free calls a day; debates use about 20


def test_the_workflow_sends_them_saves_their_state_and_sends_no_news():
    path = hp.ROOT / ".github/workflows/newsbot.yml"
    job = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]["run"]
    steps = {step.get("name"): step for step in job["steps"]}
    names = list(steps)
    hot = steps["What's hot"]
    assert hot["continue-on-error"] is True and names.index("What's hot") < names.index("Save state")
    assert {"GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "MONID_API_KEY", "MONID_X_RESERVED"} <= set(hot["env"])
    save = steps["Save state"]
    assert "state/hot_posts.json" in save["run"] and "'hot-now'" in save["if"] and "'dry-run'" not in save["if"]
    assert sum(step.get("timeout-minutes", 0) for step in job["steps"]) < job["timeout-minutes"]
    for news in ("newsbot.py", "article_details.py", "trending.py"):
        assert f"python {news}" not in path.read_text(encoding="utf-8"), news


def test_live_batch_needs_reservation_and_counts_towards_today(bot, monkeypatch):
    assert hp.run(now=NOW, live=True) == 1 and not bot
    monkeypatch.setenv("MONID_X_RESERVED", f"{NOW.astimezone(nb.IST).date()}/live")
    monkeypatch.setattr(hp.monid_x, "load", lambda now, cfg, slot: (SIGNALS if slot == "live" else None, ""))
    assert hp.run(now=NOW, live=True) == 0
    assert len(bot) == tr.load_marker(hp.MARKER_PATH)["count"] == 2


def test_discussion_fields_and_distinct_styles():
    raw = {"category": "Experiment", "headline": "Is it faster?",
           "angle": "Test the latency.", "divide": ["Much faster", "It costs $9999"]}
    fields = hp.feedback.fields(raw, "People reported shorter delays.")
    assert not fields["divide"]
    text, rows = hp.message(topic(1), {**PACK, **fields, "feedback_key": "a"*16})
    assert "Experiment" in text and "Test the latency." in text and "The divide" not in text
    assert [b["callback_data"] for row in rows[-2:] for b in row] == [f"hf:{a}:{'a' * 16}" for a in ("redo", "more", "skip", "weak")]
    posts = [{"text": t} for t in ("First", "Second", "Third?")]
    assert [p["text"] for p in hp.feedback.varied(posts, {})] == ["First", "Third?", "Second"]


def test_feedback_and_regeneration_keep_original_drafts(tmp_path, monkeypatch):
    fb = hp.feedback
    key = "a"*16
    draft = hp.x_draft(topic(1, 4), PACK, datetime.now(timezone.utc))
    monkeypatch.setattr(fb, "FOLDER", tmp_path / "feedback")
    monkeypatch.setattr(nb, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(xp, "load_drafts", lambda: {key: draft})
    monkeypatch.setattr(xp, "git_push", lambda msg: True)
    for name in ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GITHUB_RUN_ID", "GEMINI_API_KEY"]:
        monkeypatch.setenv(name, "test")
    monkeypatch.setenv("CARD_KEY", key)
    for action, word in [("more", "Prefer"), ("skip", "Avoid")]:
        monkeypatch.setenv("ACTION", action)
        assert fb.main() == 0 and word in fb.preferences()
    monkeypatch.setenv("ACTION", "weak")
    assert fb.main() == 0 and fb.preferences() == ""   # weak drafts say nothing against the topic
    monkeypatch.setenv("ACTION", "redo")
    fresh = "How often do you review the files your coding assistant touched?"
    monkeypatch.setattr(db, "ask_writer", lambda *args: ({"posts": [{"text": fresh}]}, False))
    monkeypatch.setattr(hp, "rank", lambda posts, *args: posts)
    sent = []
    monkeypatch.setattr(db, "say", lambda *args: sent.append(args))
    assert fb.main() == 0
    saved = xp.debate_drafts(tmp_path / xp.DEBATE_DRAFTS)
    assert key not in saved and next(iter(saved.values()))["takes"] == [fresh]
    assert fresh in sent[0][2] and draft["takes"][0] == GOOD
    new_key, redone = next(iter(saved.items()))
    monkeypatch.setattr(xp, "load_drafts", lambda: {new_key: redone})
    monkeypatch.setenv("CARD_KEY", new_key)
    monkeypatch.setenv("ACTION", "more")
    assert fb.main() == 0 and [p.stem for p in fb.FOLDER.glob("*.json")] == [key]   # counts for the topic itself


def test_learning_is_on_and_a_run_remembers_what_it_sent(bot, tmp_path, monkeypatch):
    assert hp.settings(yaml.safe_load((hp.ROOT / "config.yaml").read_text(encoding="utf-8")))["learning"] is True
    monkeypatch.setattr(hp.learning, "PATH", tmp_path / "learning.json")
    monkeypatch.setattr(hp.learning, "POSTED_PATH", tmp_path / "x_posted.json")
    monkeypatch.setattr(hp.feedback, "FOLDER", tmp_path / "hot_feedback")
    config = nb.load_config()
    config["hot_posts"]["learning"] = True
    monkeypatch.setattr(nb, "load_config", lambda path=None: config)
    assert hp.run(preview=True, now=NOW) == 0 and not hp.learning.PATH.exists()
    hp.run(now=ist("04:01"))
    topics = json.loads(hp.learning.PATH.read_text(encoding="utf-8"))["topics"]
    assert len(bot) == 2 and [t["topic"] for t in topics.values()] == ["Opus edits code", "Grok 5 access"]
    assert set(topics) == set(nb.load_state(nb.STATE_PATH)["x_drafts"])   # the keys on the buttons


def test_broken_learning_never_stops_a_batch(bot, monkeypatch):
    config = nb.load_config()
    config["hot_posts"]["learning"] = True
    monkeypatch.setattr(nb, "load_config", lambda path=None: config)

    def broken(*args):
        raise OSError("disk")
    monkeypatch.setattr(hp.learning, "update", broken)
    monkeypatch.setattr(hp.learning, "remember", broken)
    hp.run(now=ist("04:01"))
    assert len(bot) == 2 and marker()["count"] == 2


def test_writer_keeps_pickers_category(writer):
    assert hp.write({**topic(1), "category": "Workflow"}, {}, "k")["category"] == "Workflow"


def test_wildcard_replaced_on_write_and_delivery_failure(monkeypatch):
    marker = {"topics": [], "count": 4, "seen": {}}
    monkeypatch.setattr(ad, "call_gemini", lambda *a, **kw: {"picks": [
        {"items": [n], "topic": "Experiment"} for n in (1, 2, 4, 5)]})
    packs = iter([None, PACK, PACK, PACK])
    monkeypatch.setattr(hp, "write", lambda *a, **kw: next(packs))
    stream = hp.write_topics(ITEMS, 2, marker, {}, "k", {("subject", "cursor"): [2, 2]})
    assert next(stream)[0]["pick"] == "wildcard"
    # Rejected delivery leaves the persisted count unchanged.
    assert next(stream)[0]["pick"] == "wildcard"
    marker["count"] += 1
    assert next(stream)[0]["pick"] == "learned"
    marker["count"] += 1
    assert list(stream) == []
