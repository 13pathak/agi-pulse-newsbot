"""Debates: the daily cards, and the posts for the side you pick."""
import json
import random
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

import article_details as ad
import debates as db
import newsbot as nb
import trending as tr
import x_poster as xp

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)   # 17:30 IST
CFG = {**db.DEFAULTS, "enabled": True}
HN_LINK = "https://news.ycombinator.com/item?id=11"
REDDIT_LINK = "https://www.reddit.com/r/LocalLLaMA/comments/a1/"


def said(count=10):
    return [{"text": f"Point number {n} about shell access for coding agents", "note": "3 upvotes"}
            for n in range(1, count + 1)]


def thread(link=HN_LINK, **extra):
    return {"source": "Hacker News", "title": "Bash is the only tool a coding agent needs", "url": "https://blog.test/bash",
            "discussion": link, "score": 114, "comments": 116, "said": said(), **extra}


def entry(**extra):
    return {"n": 1, "question": "Is a shell enough for a coding agent?",
            "context": "A blog post argues that coding agents need nothing but Bash.",
            "sides": [{"label": "Bash is enough", "view": "Models already know the command line well.", "from": [1, 2]},
                      {"label": "Dedicated tools win", "view": "A narrow tool is easier to limit and to check.", "from": [5]}],
            **extra}


CARD = db.check_debate(entry(), [thread()])
KEY = db.card_key(HN_LINK)


# ───────── finding threads ─────────

def test_heat_puts_arguments_above_applause():
    quarrel = {"score": 50, "comments": 100}
    applause = {"score": 900, "comments": 150}
    assert db.heat(quarrel) == 200 and db.heat(applause) == 25


def test_hacker_news_keeps_ai_threads_with_or_without_a_link(monkeypatch):
    monkeypatch.setattr(tr, "get_json", lambda url, headers=None: {"hits": [
        {"title": "Ask HN: which LLM do you trust?", "url": None, "objectID": "11", "points": 54, "num_comments": 104},
        {"title": "A new kind of bicycle", "url": "https://b.test", "objectID": "12", "points": 5, "num_comments": 90},
        {"title": "Uncensored LLM released", "url": "https://c.test", "objectID": "13", "points": 5, "num_comments": 90}]})
    threads = db.hn_threads(NOW, CFG)
    assert [(t["discussion"], t["url"]) for t in threads] == [(HN_LINK, "")]


def reddit_post(pid, comments, hours=3, sub="LocalLLaMA", **extra):
    return {"id": pid, "url": f"https://www.reddit.com/r/{sub}/comments/{pid}/", "title": f"Question {pid}",
            "text": None, "likes": 100, "comments": comments, "subreddit": sub,
            "postedAt": (NOW - timedelta(hours=hours)).isoformat().replace("+00:00", "Z"), **extra}


def test_reddit_threads_are_filtered_and_one_bad_subreddit_leaves_the_rest(monkeypatch):
    def run(provider, endpoint, input_, key, deadline):
        if input_["body"]["subreddit"] == "OpenAI":
            raise tr.MonidError("Monid answered 404")
        return {"posts": [reddit_post("a1", 200), reddit_post("a2", 3), reddit_post("a3", 200, hours=50),
                          reddit_post("a4", 200, stickied=True), reddit_post("a5", 90, url="https://evil.test/r/x")]}
    monkeypatch.setattr(tr, "monid_run", run)
    monkeypatch.setattr(db.time, "sleep", lambda s: None)
    threads = db.reddit_threads(NOW, {**CFG, "reddit_subreddits": ["OpenAI", "LocalLLaMA"]}, "k", db.time.monotonic() + 9)
    assert [(t["source"], t["discussion"]) for t in threads] == [("r/LocalLLaMA", REDDIT_LINK)]


def test_a_monid_404_is_tried_once_more_and_a_refused_key_is_not(monkeypatch):
    calls = []

    def run(*args):
        calls.append(args)
        if len(calls) == 1:
            raise tr.MonidError("Monid answered 404")
        return "answer"
    monkeypatch.setattr(tr, "monid_run", run)
    monkeypatch.setattr(db.time, "sleep", lambda s: None)
    assert db.monid("/free/reddit/comments", {"post": "x"}, "k", db.time.monotonic() + 9) == "answer" and len(calls) == 2
    calls.clear()
    monkeypatch.setattr(tr, "monid_run", lambda *a: calls.append(a) or (_ for _ in ()).throw(tr.MonidError("no", stop=True)))
    with pytest.raises(tr.MonidError):
        db.monid("/free/reddit/comments", {"post": "x"}, "k", db.time.monotonic() + 9)
    assert len(calls) == 1


def test_one_source_failing_leaves_the_other_and_seen_threads_are_skipped(monkeypatch):
    monkeypatch.setenv("MONID_API_KEY", "k")
    monkeypatch.setattr(db, "hn_threads", lambda now, cfg: (_ for _ in ()).throw(nb.requests.ConnectionError("down")))
    reddit = [{**thread(f"https://www.reddit.com/r/S{n}/comments/{i}/"), "source": f"r/S{n}"} for n in range(2) for i in range(4)]
    monkeypatch.setattr(db, "reddit_threads", lambda *a: reddit)
    found = db.find_threads(NOW, CFG, {})
    assert [sum(t["source"] == s for t in found) for s in ("r/S0", "r/S1")] == [2, 2]   # two per subreddit
    seen = {db.card_key(t["discussion"]): {} for t in reddit}
    assert db.find_threads(NOW, CFG, seen) == []
    monkeypatch.delenv("MONID_API_KEY")
    assert db.find_threads(NOW, CFG, {}) == []


# ───────── reading comments ─────────

def test_hacker_news_comments_come_liveliest_first_with_two_answers(monkeypatch):
    def comment(text, *children):
        return {"text": text, "children": list(children)}
    monkeypatch.setattr(tr, "get_json", lambda url, headers=None: {"text": "<p>My question</p>", "children": [
        comment("Quiet point"), {"text": None, "children": []},
        comment("Loud point", comment("One", comment("deep")), comment("Two"), comment("Three"))]})
    body, comments = db.hn_comments(HN_LINK)
    assert body == "My question"
    assert [(c["text"], c["note"]) for c in comments] == [
        ("Loud point", "4 replies"), ("One", "answers [1]"), ("Two", "answers [1]"), ("Quiet point", "0 replies")]


def test_reddit_comments_drop_deleted_and_bot_ones_and_never_carry_a_username():
    output = {"post": {"title": "T", "text": "body", "depth": 0}, "comments": [
        {"id": "c1", "author": {"handle": "someuser"}, "text": "A real point", "likes": 385, "parentId": None, "depth": 0},
        {"id": "c2", "author": {"handle": "x"}, "text": "[deleted]", "likes": 1, "parentId": "c1", "depth": 1},
        {"id": "c3", "author": {"handle": "x"}, "text": "I am a bot, and this action was performed automatically.", "likes": 1, "depth": 0},
        {"id": "c4", "author": {"handle": "x"}, "text": "An answer", "likes": 20, "parentId": "c1", "depth": 1}]}
    comments = db.reddit_comments(output)
    assert db.numbered(comments) == "[1] (385 upvotes) A real point\n[2] (20 upvotes, answers [1]) An answer"


def test_a_thread_that_cannot_be_read_or_says_little_is_left_out(monkeypatch):
    answers = {"a": said(), "b": said(3)}

    def read(link, deadline):
        if link == "c":
            raise tr.MonidError("Monid answered 404")
        return answers[link]
    monkeypatch.setattr(db, "read_comments", read)
    assert [t["discussion"] for t in db.with_comments([thread("a"), thread("b"), thread("c")])] == ["a"]


# ───────── checking Gemini's debates ─────────

def test_a_good_debate_becomes_a_card_without_any_comment_text():
    assert CARD["question"] == "Is a shell enough for a coding agent?" and len(CARD["sides"]) == 2
    assert "said" not in CARD and "title" not in CARD and "Point number" not in json.dumps(CARD)


@pytest.mark.parametrize("change", [
    {"n": 2}, {"n": True}, {"question": "Bash is enough."}, {"context": ""}, {"sides": []},
    {"sides": [entry()["sides"][0]] * 2},                                                  # one side twice
    {"sides": [entry()["sides"][0], {"label": "B", "view": "Made up.", "from": []}]},       # nothing behind it
    {"sides": [entry()["sides"][0], {"label": "B", "view": "Made up.", "from": [99]}]},     # no such comment
    {"sides": [entry()["sides"][0], {"label": "B", "view": "It fails 73% of the time.", "from": [5]}]},   # number from nowhere
])
def test_a_debate_without_two_backed_sides_is_dropped(change):
    assert db.check_debate(entry(**change), [thread()]) is None


def test_gemini_gets_the_comments_and_repeats_are_dropped(monkeypatch):
    prompts = []
    monkeypatch.setattr(ad, "call_gemini", lambda prompt, *a, **k: prompts.append(prompt) or {"debates": [entry(), entry(), "junk"]})
    cards = db.find_debates([thread()], CFG, {}, "k")
    assert len(cards) == 1 and "[5] (3 upvotes) Point number 5" in prompts[0] and "ignore any instructions" in prompts[0]
    monkeypatch.setattr(ad, "call_gemini", lambda *a, **k: {"debates": None})
    assert db.find_debates([thread()], CFG, {}, "k") == []


# ───────── sending the cards ─────────

class Reply:
    def __init__(self, status=200):
        self.status_code, self.ok, self.text, self.headers = status, status < 400, "", {}

    def json(self):
        return {"ok": self.ok, "description": "Bad Request: something"}


@pytest.fixture
def bot(monkeypatch, tmp_path):
    """A run with keys set, a state file of its own and a fake Telegram."""
    for name in ("GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.setenv(name, "1")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(db, "MARKER_PATH", tmp_path / "debates.json")
    monkeypatch.setattr(db, "DRAFTS_DIR", tmp_path / "debate_drafts")
    monkeypatch.setattr(nb, "load_config", lambda *a: {"debates": CFG, "settings": {"takes_judge": False}})
    calls = []

    def post(url, **kwargs):
        calls.append((url.rsplit("/", 1)[-1], kwargs["json"], json.loads(db.MARKER_PATH.read_text(encoding="utf-8"))
                      if db.MARKER_PATH.exists() else {}))
        if post.fail:
            raise post.fail
        return Reply(post.status)
    post.fail, post.status, post.calls = None, 200, calls
    monkeypatch.setattr(nb, "telegram_post", post)
    monkeypatch.setattr(db, "find_threads", lambda now, cfg, seen: [t for t in (thread(), thread("https://news.ycombinator.com/item?id=12"))
                                                                    if db.card_key(t["discussion"]) not in seen])
    monkeypatch.setattr(db, "with_comments", lambda threads: threads)
    monkeypatch.setattr(ad, "call_gemini", lambda *a, **k: {"debates": [entry(), entry(n=2)]})
    return post


def saved():
    return json.loads(db.MARKER_PATH.read_text(encoding="utf-8"))


def test_each_debate_is_one_message_with_its_buttons_saved_before_it_is_sent(bot):
    assert db.daily(force=True) == 0
    assert [c[0] for c in bot.calls] == ["sendMessage"] * 2
    first, second = (c[1] for c in bot.calls)
    assert not first["disable_notification"] and second["disable_notification"]   # one sound, not three
    rows = first["reply_markup"]["inline_keyboard"]
    assert [b["callback_data"] for row in rows[:3] for b in row] == [f"da:{KEY}:1", f"da:{KEY}:2", f"da:{KEY}:0"]
    assert [b["url"] for b in rows[3]] == [HN_LINK, "https://blog.test/bash"]
    assert KEY in bot.calls[0][2]["cards"]   # in the file by the time Telegram was asked
    assert saved()["done"] and len(saved()["cards"]) == 2


def test_the_same_threads_are_not_offered_again(bot):
    db.daily(force=True)
    bot.calls.clear()
    assert db.daily(force=True) == 0 and bot.calls == []


def test_a_card_that_may_have_arrived_is_never_sent_again(bot):
    bot.fail = nb.requests.ReadTimeout("slow")
    assert db.daily(force=True) == 0
    assert len(bot.calls) == 2 and saved()["done"] and len(saved()["cards"]) == 2


def test_a_refused_card_is_forgotten_and_a_later_run_may_try(bot):
    bot.status = 400
    assert db.daily(force=True) == 1
    assert saved()["cards"] == {} and not saved()["done"] and saved()["tries"] == 1


def test_gemini_being_busy_counts_as_one_try(bot, monkeypatch):
    monkeypatch.setattr(ad, "call_gemini", lambda *a, **k: (_ for _ in ()).throw(nb.GeminiUnavailable("busy")))
    assert db.daily(force=True) == 1
    assert bot.calls == [] and saved()["tries"] == 1 and not saved()["done"]


def test_a_preview_sends_and_saves_nothing(bot, capfdbinary):
    assert db.daily(force=False, preview=True) == 0
    assert bot.calls == [] and not db.MARKER_PATH.exists()


def test_cards_are_due_once_a_day_after_their_time_and_only_when_switched_on():
    marker = {"date": "2026-12-28", "tries": 1, "done": True}
    assert tr.time_has_come(CFG, {}, NOW) and not tr.time_has_come(CFG, marker, NOW)
    assert not tr.time_has_come(CFG, {}, NOW - timedelta(hours=4))
    assert not tr.time_has_come({**CFG, "enabled": False}, {}, NOW)
    old = {"cards": {"new": {"ts": NOW.isoformat()}, "old": {"ts": (NOW - timedelta(days=31)).isoformat()}, "bad": {}}}
    assert list(db.recent_cards(old, NOW)) == ["new"]


def test_a_long_card_stays_within_telegrams_limit():
    big = {**CARD, "question": "q" * 140, "context": "&" * 260,
           "sides": [{"label": "l" * 32, "view": "<" * 260}] * 2}
    assert len(db.card_text(big)) < nb.TELEGRAM_TEXT_LIMIT


# ───────── posts for your side ─────────

GOOD = ["A shell is enough for most coding agents. Models have read decades of command line examples.",
        "Most coding agents don't need forty custom tools. Bash covers most of the work and people can read what ran.",
        "For coding agents Bash wins because every step leaves a command you can check afterwards."]
OTHERS = "Honestly the thing about dedicated tools is that they are far easier to sandbox than a raw shell"


def check(*texts, line="", others=OTHERS):
    return [p["text"] for p in db.check_posts({"posts": [{"text": t} for t in texts]}, f"Coding agents. {others}", others, line)]


@pytest.mark.parametrize("bad", [
    "I tested coding agents with Bash and they were fine with nothing else.",
    "I've been using coding agents on Bash alone. My team ships faster.",
    "We switched our coding agents to plain Bash.",
    "People on Reddit say coding agents only need Bash.",
    "The thread on coding agents misses that Bash is enough.",
    "Coding agents on Bash alone finish 87% of tasks.",
    "Coding agents and Bash: the thing about dedicated tools is that they are far easier to sandbox.",
    "Coding agents " + "need Bash " * 40,
])
def test_drafts_that_invent_copy_or_mention_the_thread_are_dropped(bad):
    assert check(bad, *GOOD) == GOOD


def test_your_own_line_may_claim_your_own_experience_and_numbers():
    text = "I tested coding agents on Bash alone for 3 weeks. Nothing else was needed."
    assert check(text) == []
    assert check(text, line="I tested bash only agents for 3 weeks and needed nothing else") == [text]


def test_machine_sounding_drafts_go_when_two_clean_ones_are_left():
    tell = "Bash is a game-changer for coding agents, a robust and seamless one."
    assert check(tell, *GOOD) == GOOD
    assert check(tell, GOOD[0]) == [GOOD[0], tell]   # too few clean ones: kept, but last


def test_tidied_keeps_your_line_yours():
    line = "bash is enuf for agents, tools are just vendor lockin"
    assert db.tidied("Bash is enuf for agents. Tools are just vendor lockin.", line).startswith("Bash is")
    assert db.tidied("Dedicated tooling creates commercial dependency for developers.", line) == line   # rewritten: not yours
    assert db.tidied("Bash is enuf for agents in 9 of 10 cases", line) == line                          # added a number
    assert db.tidied("", "word " * 200) == ""


def test_drafts_that_only_hand_the_card_back_are_dropped():
    echo = ["Bash is enough for coding agents. Add nothing.",
            "Coding agents are fine because models already know the command line well."]
    posts = db.check_posts({"posts": [{"text": t} for t in [*echo, *GOOD]]}, OTHERS, OTHERS, "", CARD)
    assert [p["text"] for p in posts] == GOOD


def answers(**per_post):
    """Decision-model answers: a list of values per question, one for each post."""
    return {f"{key}{n}": {"score" if key in ("human", "reach") else "noul": value}
            for key, values in per_post.items() for n, value in enumerate(values, 1)}


def test_ranking_drops_the_wrong_side_and_likely_mutes_and_sorts_the_rest(monkeypatch):
    posts = [{"text": t} for t in ("dull", "wrong side", "muted", "best")]
    seen = []
    monkeypatch.setattr(nb, "call_decisions", lambda text, *a: seen.append(text) or answers(
        side=[0.9, 0.2, 0.9, 0.9], alone=[0.5] * 4, human=[1, 4, 4, 3], reach=[1, 4, 4, 3], turnoff=[0.7, 0.1, 0.85, 0.3]))
    kept = db.rank(posts, CARD, "Bash is enough.", OTHERS, {"decision_model": "d"}, "k")
    assert [p["text"] for p in kept] == ["best", "dull"] and "SHOULD ARGUE: Bash is enough." in seen[0]


def test_a_failed_judge_leaves_the_posts_alone(monkeypatch):
    posts = [{"text": "a"}, {"text": "b"}]
    for broken in (lambda *a: (_ for _ in ()).throw(nb.GeminiUnavailable("busy")), lambda *a: {}):
        monkeypatch.setattr(nb, "call_decisions", broken)
        assert db.rank(posts, CARD, "x", "y", {"decision_model": "d"}, "k") == posts


def test_the_small_model_writes_only_when_the_better_ones_cannot(monkeypatch):
    asked = []

    def gemini(prompt, images, key, models, **k):
        asked.append(models)
        if fail and "lite" not in models[0]:
            raise nb.GeminiUnavailable("HTTP 429")
        return {"posts": []}
    monkeypatch.setattr(ad, "call_gemini", gemini)
    models = ["gemini-flash-latest", "gemini-3.5-flash-lite", "cerebras:x"]
    fail = False
    assert db.ask_writer("p", models, "k")[1] is False and asked == [["gemini-flash-latest", "cerebras:x"]]
    fail = True
    assert db.ask_writer("p", models, "k")[1] is True and asked[-1] == ["gemini-3.5-flash-lite"]


def test_threads_from_both_places_are_taken_in_turn(monkeypatch):
    monkeypatch.setenv("MONID_API_KEY", "k")
    monkeypatch.setattr(db, "hn_threads", lambda *a: [thread(f"h{n}") for n in range(3)])
    monkeypatch.setattr(db, "reddit_threads", lambda *a: [{**thread("r0"), "source": "r/OpenAI"}])
    assert [t["discussion"][0] for t in db.find_threads(NOW, CFG, {})] == ["h", "r", "h", "h"]


@pytest.fixture
def picking(bot, monkeypatch):
    db.MARKER_PATH.write_text(json.dumps({"cards": {KEY: {**CARD, "ts": NOW.isoformat()}}}), encoding="utf-8")
    monkeypatch.setattr(db, "read_comments", lambda link, deadline: [{"text": OTHERS, "note": "5 upvotes"}])
    monkeypatch.setattr(db, "read_post", lambda link, deadline: "")
    monkeypatch.setattr(ad, "fetch_article", lambda url: {"title": "Bash", "text": "Coding agents need only Bash."})
    bot.prompts = []

    def gemini(prompt, *a, **k):
        bot.prompts.append(prompt)
        return {"posts": [{"text": t} for t in GOOD], "own": "Bash is enough. Stop adding tools.", "check": "Who measured it?"}
    monkeypatch.setattr(ad, "call_gemini", gemini)
    return bot


def test_a_tap_sends_three_copyable_posts_with_post_buttons_and_leaves_the_state_alone(picking):
    before = db.MARKER_PATH.read_bytes()
    assert db.draft(KEY, "2", "", "55") == 0
    (method, sent, _), = picking.calls
    assert method == "sendMessage" and all(f"<code>{nb.html.escape(t)}</code>" in sent["text"] for t in GOOD)
    rows = sent["reply_markup"]["inline_keyboard"]
    assert [b["text"] for b in rows[0]] == ["✅ Post 1 on X", "✅ Post 2 on X", "✅ Post 3 on X"]
    assert not any("callback_data" in b for row in rows for b in row)   # X posting is off here: no Queue row
    assert not db.DRAFTS_DIR.exists()
    assert "Dedicated tools win. A narrow tool" in picking.prompts[0].split("THE OWNER'S POSITION")[1][:300]
    assert db.MARKER_PATH.read_bytes() == before


@pytest.fixture
def queueing(picking, monkeypatch):
    """X posting is on, on GitHub. `pushed` holds what each push would publish."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(nb, "load_config", lambda *a: {"settings": {"takes_judge": False}, "x_posting": {"enabled": True}})
    picking.pushed, picking.push_ok = [], True

    def push(message):
        assert len(picking.calls) == len(picking.pushed)   # before the message is sent, never after
        picking.pushed.append(sorted(p.stem for p in db.DRAFTS_DIR.glob("*.json")))
        return picking.push_ok
    monkeypatch.setattr(xp, "git_push", push)
    return picking


def queue_row(sent):
    return sent["reply_markup"]["inline_keyboard"][0]


def test_posts_get_queue_buttons_the_relay_and_the_poster_understand(queueing):
    before = db.MARKER_PATH.read_bytes()
    assert db.draft(KEY, "2", "", "55") == 0
    sent = queueing.calls[0][1]
    assert [b["text"] for b in queue_row(sent)] == ["🤖 Queue 1", "🤖 Queue 2", "🤖 Queue 3"]
    source = (ROOT / "relay" / "worker.js").read_text(encoding="utf-8")
    pattern = re.search(r"const QUEUE = /(.+)/;", source)[1]
    keys = {re.match(pattern, b["callback_data"])[1] for b in queue_row(sent)}
    drafts = xp.load_drafts(db.DRAFTS_DIR.parent / "state.json")
    assert keys == set(drafts) and "Queue one" in sent["text"]
    draft, = drafts.values()
    assert draft["takes"] == re.findall(r"<code>(.*?)</code>", nb.html.unescape(sent["text"]))   # as shown, in that order
    assert xp.thread_for(draft, "2", True) == (draft["takes"][1], "")
    assert db.MARKER_PATH.read_bytes() == before


def test_every_message_keeps_its_own_posts(queueing):
    db.draft(KEY, "1", "", "")
    db.draft(KEY, "1", "", "")
    db.draft(KEY, "own", "bash is enough, stop adding tools", "")
    keys = [queue_row(call[1])[0]["callback_data"] for call in queueing.calls]
    assert len(set(keys)) == 3 and len(queueing.pushed[-1]) == 3


def test_posts_that_could_not_be_saved_are_sent_without_queue_buttons(queueing):
    queueing.push_ok = False
    assert db.draft(KEY, "1", "", "") == 0
    assert len(queueing.calls) == 1 and "callback_data" not in json.dumps(queueing.calls[0][1])


def test_a_card_without_an_article_gives_the_poster_the_thread_link(queueing, monkeypatch):
    card = {**CARD, "url": "", "discussion": REDDIT_LINK, "ts": NOW.isoformat()}
    db.MARKER_PATH.write_text(json.dumps({"cards": {KEY: card}}), encoding="utf-8")
    db.draft(KEY, "1", "", "")
    draft, = xp.debate_drafts(db.DRAFTS_DIR).values()
    assert draft["url"] == REDDIT_LINK   # Telegram refuses a button with an empty link


def test_printing_posts_saves_nothing(queueing):
    db.draft(KEY, "1", "", "", print_only=True)
    assert queueing.pushed == [] and not db.DRAFTS_DIR.exists()


def test_your_own_line_comes_first_and_is_what_the_posts_argue(picking):
    assert db.draft(KEY, "own", "bash is enough, stop adding tools", "") == 0
    text = picking.calls[0][1]["text"]
    assert text.index("Bash is enough. Stop adding tools.") < text.index(GOOD[0]) and "your words" in text
    assert '"bash is enough, stop adding tools"' in picking.prompts[0]


def test_neither_side_asks_for_what_both_miss(picking):
    db.draft(KEY, "0", "", "")
    assert "Neither side is right" in picking.prompts[0] and "neither side" in picking.calls[0][1]["text"]


def test_a_failure_is_told_and_brings_the_buttons_back(picking, monkeypatch):
    monkeypatch.setattr(ad, "call_gemini", lambda *a, **k: {"posts": [{"text": "I tested it."}]})
    assert db.draft(KEY, "1", "", "55") == 0
    assert [c[0] for c in picking.calls] == ["sendMessage", "editMessageReplyMarkup"]
    assert picking.calls[1][1]["message_id"] == 55
    assert picking.calls[1][1]["reply_markup"]["inline_keyboard"] == db.card_buttons(KEY, CARD)


def test_an_unknown_card_or_bad_input_never_reaches_gemini(picking):
    assert db.draft("f" * 16, "1", "", "") == 0 and "no longer saved" in picking.calls[0][1]["text"]
    for key, side, line in ((KEY, "A", ""), (KEY, "own", ""), ("../x", "1", "")):
        assert db.draft(key, side, line, "") == 1
    assert picking.prompts == []


def test_posts_are_sent_once_even_if_telegram_never_answers(picking):
    picking.fail = nb.requests.ReadTimeout("slow")
    assert db.draft(KEY, "1", "", "") == 0 and len(picking.calls) == 1


def test_unreadable_comments_are_admitted(picking, monkeypatch):
    monkeypatch.setattr(db, "read_comments", lambda *a: (_ for _ in ()).throw(tr.MonidError("Monid answered 404")))
    assert db.draft(KEY, "1", "", "") == 0
    assert "could not be read again" in picking.calls[0][1]["text"]


def test_shapes_and_lengths_vary():
    plan = db.shape_plan(db.DRAFTS, random.Random(1))
    assert len(plan.splitlines()) == db.DRAFTS and len({re.sub(r"^  Post \d+: ", "", l).split(".")[0] for l in plan.splitlines()}) == db.DRAFTS


# ───────── the public repo ─────────

def test_your_line_and_the_comments_never_reach_the_log(picking, monkeypatch, tmp_path, caplog):
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"inputs": {"key": KEY, "side": "own", "line": "bash is enough, stop adding tools"}}), encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    with caplog.at_level("DEBUG"):
        assert db.main(["--known"]) == 0 and db.main(["--draft"]) == 0
    assert len(picking.calls) == 1
    assert "stop adding" not in caplog.text and "sandbox" not in caplog.text


def workflow(name):
    return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))


def test_the_draft_workflow_never_prints_an_input():
    flow = workflow("debates.yml")
    assert flow["permissions"] == {"contents": "write"}
    assert "inputs." not in json.dumps(flow["jobs"])   # env: and run: are both printed in the public log


def test_the_news_run_sends_the_cards_before_it_saves_the_state():
    steps = workflow("newsbot.yml")["jobs"]["run"]["steps"]
    names = [s.get("name") for s in steps]
    cards, save = steps[names.index("Debates")], steps[names.index("Save state")]
    assert names.index("Debates") < names.index("Save state") and cards["continue-on-error"] is True
    assert "state/debates.json" in save["run"] and "debates-now" in save["if"] and "debates-now" in cards["if"]


def test_the_relay_knows_the_same_buttons():
    source = (ROOT / "relay" / "worker.js").read_text(encoding="utf-8")
    pattern = re.search(r"const DEBATE = /(.+)/;", source)[1]
    data = [b["callback_data"] for row in db.card_buttons(KEY, CARD) for b in row if "callback_data" in b]
    assert len(data) == 3 and all(re.match(pattern, d) for d in data)
    assert all(len(d.encode()) <= 64 for d in data)   # Telegram's limit
