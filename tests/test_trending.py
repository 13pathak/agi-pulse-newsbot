"""What's hot: the daily message of AI topics from Hacker News and Hugging Face."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import article_details as ad
import newsbot as nb
import trending as tr

NOW = datetime(2026, 12, 5, 13, 0, tzinfo=timezone.utc)   # 18:30 IST
CFG = {**tr.DEFAULTS}

HN = {"hits": [
    {"title": "OpenAI model disproves a famous conjecture", "url": "https://openai.test/math",
     "objectID": "1", "points": 300, "num_comments": 150},
    {"title": "Google Play locks out other operating systems", "url": "https://x.test/play",
     "objectID": "2", "points": 600, "num_comments": 300},                     # not AI
    {"title": "", "url": "https://x.test/empty", "objectID": "3", "points": 500, "num_comments": 1},
    {"title": "Ask HN: which LLM do you use?", "url": None, "objectID": "4", "points": 90, "num_comments": 80},
]}
HF = [{"id": "Qwen/Qwen4-35B-A3B", "trendingScore": 4000, "likes": 5000, "pipeline_tag": "text-generation"},
      {"id": "unsloth/Qwen4-35B-A3B-GGUF", "trendingScore": 1500, "likes": 1700},
      {"id": "someone/uncensored-nsfw-mix", "trendingScore": 900, "likes": 10},
      {"id": "thinkingmachines/Inkling-2-Mini", "trendingScore": 700, "likes": 3900}]


@pytest.fixture
def sources(monkeypatch):
    def get_json(url, headers=None):
        return HN if "algolia" in url else HF
    monkeypatch.setattr(tr, "get_json", get_json)


def test_sources_keep_only_ai_items_and_merge_repackaged_models(sources):
    items = tr.dedupe_models(tr.gather(NOW, CFG))
    titles = [i["title"] for i in items]
    assert titles[0] == "OpenAI model disproves a famous conjecture"
    assert not any("Play" in t or "nsfw" in t for t in titles)
    assert [i["key"] for i in items if i["source"] == "Hugging Face"] == ["Qwen4-35B-A3B", "Inkling-2-Mini"]
    assert items[0]["discussion"] == "https://news.ycombinator.com/item?id=1"


def test_one_failing_source_leaves_the_other(monkeypatch):
    def get_json(url, headers=None):
        if "algolia" in url:
            raise nb.requests.ConnectionError("down")
        return HF
    monkeypatch.setattr(tr, "get_json", get_json)
    assert {i["source"] for i in tr.gather(NOW, CFG)} == {"Hugging Face"}


def test_already_delivered_or_recently_sent_topics_are_left_out(sources):
    items = tr.dedupe_models(tr.gather(NOW, CFG))
    covered = [{"headline": "Alibaba releases Qwen4-35B-A3B", "post": "", "url": "https://qwen.test"}]
    sent = {"https://openai.test/math": NOW.isoformat()}
    left = [i["url"] for i in tr.fresh(items, covered, sent)]
    assert left == ["https://huggingface.co/thinkingmachines/Inkling-2-Mini"]


def test_it_is_due_once_a_day_after_the_time_with_two_tries_at_most():
    today = "2026-12-05"
    assert tr.time_has_come(CFG, {}, NOW)
    assert not tr.time_has_come(CFG, {}, NOW - timedelta(hours=2))              # 16:30 IST
    assert not tr.time_has_come(CFG, {"date": today, "done": True}, NOW)
    assert tr.time_has_come(CFG, {"date": today, "tries": 1}, NOW)
    assert not tr.time_has_come(CFG, {"date": today, "tries": 2}, NOW)
    assert not tr.time_has_come({**CFG, "enabled": False}, {}, NOW)


def test_sent_topics_are_remembered_for_a_week():
    marker = {"sent": {"a": (NOW - timedelta(days=2)).isoformat(), "b": (NOW - timedelta(days=8)).isoformat()}}
    assert list(tr.recent_sent(marker, NOW)) == ["a"]


def pack(*texts, **extra):
    return {"posts": [{"text": t} for t in texts], "check": "", **extra}


def test_message_shows_each_topic_with_copyable_posts_and_buttons():
    pick = {"topic": "OpenAI <math> result", "why": "People doubt it.", "source": "Hacker News",
            "url": "https://openai.test/math", "discussion": "https://news.ycombinator.com/item?id=1",
            "signal": "300 points, 150 comments on Hacker News"}
    text, buttons = tr.message([(pick, pack("Take one.", "Take two.", summary_only=True))], NOW)
    assert "What tech people are discussing" in text and "not X's own trends" in text
    assert "OpenAI &lt;math&gt; result" in text and "<code>Take one.</code>" in text
    assert "listing only" in text and "discussion</a>" in text
    assert [b["text"] for b in buttons[0]] == ["✅ Post 1A on X", "✅ Post 1B on X"]


def test_with_x_posting_each_topic_gets_a_queue_row_above_its_post_row():
    pick = {"topic": "T", "source": "HN", "url": "https://x.test/a", "signal": "s"}
    keys = ["0" * 16, "1" * 16]
    _, buttons = tr.message([(pick, pack("A.", "B.", "C.")), (pick, pack("D."))], NOW, keys=keys)
    assert [b["callback_data"] for b in buttons[0]] == [f"xa:{'0' * 16}:{x}" for x in "ABC"]
    assert [b["text"] for b in buttons[1]] == ["✅ Post 1A on X", "✅ Post 1B on X", "✅ Post 1C on X"]
    assert [b["callback_data"] for b in buttons[2]] == [f"xa:{'1' * 16}:A"]
    assert [b["text"] for b in buttons[3]] == ["✅ Post 2A on X"]


def test_topic_keys_are_hex_and_change_with_the_day():
    key = tr.x_key("https://x.test/a", NOW)
    assert len(key) == 16 and int(key, 16) >= 0
    assert key == tr.x_key("https://x.test/a/", NOW) != tr.x_key("https://x.test/a", NOW + timedelta(days=1))
    assert key != ad.x_key("https://x.test/a")


def test_topics_are_dropped_from_the_end_to_fit_telegram():
    pick = {"topic": "T", "why": "w" * 200, "source": "HN", "url": "https://x.test", "signal": "s"}
    topics = [(pick, pack("p" * 270, "q" * 270, "r" * 270, check="c" * 200))] * 5
    text, buttons = tr.message(topics, NOW)
    assert len(text) <= nb.TELEGRAM_TEXT_LIMIT and 1 <= len(buttons) < 5


@pytest.fixture
def run(monkeypatch, tmp_path, sources):
    sent = []
    monkeypatch.setattr(tr, "MARKER_PATH", tmp_path / "trending.json")
    monkeypatch.setattr(tr, "X_LOCAL_FILE", tmp_path / "x_signals.json")   # never this PC's own X data
    monkeypatch.delenv("X_SIGNALS", raising=False)
    monkeypatch.delenv("MONID_API_KEY", raising=False)   # never a real Monid call
    monkeypatch.setattr(nb, "load_config", lambda: {"settings": {}, "trending": {}})
    monkeypatch.setattr(nb, "load_state", lambda path: {"covered": []})
    monkeypatch.setattr(nb, "send_telegram", lambda token, chat, text, buttons: sent.append(text))
    monkeypatch.setattr(ad, "build_pack", lambda url, key, s, source, light, summary: pack("A take."))
    for name, value in (("TELEGRAM_BOT_TOKEN", "t"), ("TELEGRAM_CHAT_ID", "c"), ("GEMINI_API_KEY", "k")):
        monkeypatch.setenv(name, value)
    return sent


def test_a_forced_run_sends_and_remembers_the_topics(run, monkeypatch):
    monkeypatch.setattr(ad, "call_gemini", lambda prompt, imgs, key, models: {
        "picks": [{"n": 1, "topic": "Math", "why": "Big claim."}, {"n": 1}, {"n": 99}]})
    assert tr.main(["--force"]) == 0
    assert len(run) == 1 and "Math" in run[0]
    marker = tr.load_marker()
    assert marker["done"] and list(marker["sent"]) == ["https://openai.test/math"]


def test_with_x_posting_the_shown_topics_are_saved_for_the_x_poster(run, monkeypatch, tmp_path):
    monkeypatch.setattr(nb, "load_config", lambda: {"settings": {}, "trending": {}, "x_posting": {"enabled": True}})
    monkeypatch.setattr(nb, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(nb, "load_state", lambda path: {"covered": [], "seen": {}})
    sent_buttons = []
    monkeypatch.setattr(nb, "send_telegram", lambda token, chat, text, buttons: sent_buttons.append(buttons))
    monkeypatch.setattr(ad, "call_gemini", lambda prompt, imgs, key, models: {
        "picks": [{"n": 1, "topic": "Math", "why": "Big claim."}]})
    assert tr.main(["--force"]) == 0
    key = sent_buttons[0][0][0]["callback_data"].split(":")[1]
    assert sent_buttons[0][0][0]["callback_data"] == f"xa:{key}:A" and len(key) == 16
    draft = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["x_drafts"][key]
    assert draft["kind"] == "trending" and draft["n"] == 1 and draft["group"] == [key]
    assert draft["takes"] == ["A take."] and draft["post"] == "" and draft["headline"] == "Math"


def test_a_day_with_nothing_picked_is_done_without_a_message(run, monkeypatch):
    monkeypatch.setattr(ad, "call_gemini", lambda prompt, imgs, key, models: {"picks": []})
    assert tr.main(["--force"]) == 0
    assert run == [] and tr.load_marker()["done"] is True


def test_a_gemini_failure_counts_as_a_try(run, monkeypatch):
    def broken(*args):
        raise RuntimeError("busy")
    monkeypatch.setattr(ad, "call_gemini", broken)
    assert tr.main(["--force"]) == 1
    marker = tr.load_marker()
    assert marker["tries"] == 1 and not marker["done"] and run == []


def test_sources_take_turns_since_their_scores_differ_in_scale():
    items = [{"source": "Hugging Face", "score": 4000, "n": 1}, {"source": "Hugging Face", "score": 3000, "n": 2},
             {"source": "Hacker News", "score": 300, "n": 3}, {"source": "Hacker News", "score": 600, "n": 4}]
    assert [i["n"] for i in tr.interleave(items)] == [4, 1, 3, 2]


def test_an_unreadable_hacker_news_story_is_skipped_but_a_model_uses_its_listing(monkeypatch):
    calls = []
    monkeypatch.setattr(ad, "build_pack", lambda url, key, s, source, light, summary: calls.append(summary) or pack("x"))
    tr.write_posts({"source": "Hacker News", "title": "Rumour", "url": "u", "text": "Rumour", "why": "w" * 200}, {}, "k")
    tr.write_posts({"source": "Hugging Face", "title": "m", "url": "v", "text": "Open model m."}, {}, "k")
    assert calls == [None, {"title": "m", "text": "Open model m."}]


# ───────── Reddit through Monid ─────────
# The shape of a real answer from Monid's free endpoint (sft /free/reddit/subreddit-posts),
# seen with --reddit-check on 8 Dec 2026, trimmed and with made-up posts. `url` is the
# post's own Reddit page, never the article it links to; `text` is always null here.
HOUR = 3600


def at(hours_ago):
    return (NOW - timedelta(hours=hours_ago)).isoformat().replace("+00:00", "Z")


def post(pid, title, likes, comments, hours_ago=3, **extra):
    return {"id": pid, "url": f"https://www.reddit.com/r/LocalLLaMA/comments/{pid}/",
            "author": {"handle": "someone", "displayName": None}, "title": title, "subreddit": "LocalLLaMA",
            "text": None, "likes": likes, "comments": comments, "postedAt": at(hours_ago), "thumbnailUrl": None, **extra}


REDDIT = {"subreddit": "LocalLLaMA", "posts": [
    post("a1", "Qwen4-35B-A3B was updated with a better MTP module", 480, 107),
    post("a2", "What do you run locally?", 400, 300, 5),
    post("a3", "An uncensored RP merge is out", 900, 100),        # blocked words
    post("a4", "Low score", 20, 1),
    post("a5", "Old news", 3000, 1, 30),
    post("a6", "Pinned rules", 3000, 1, stickied=True),
]}
# Reddit's own listing shape, where a link post does carry the article's URL.
LINKED = {"data": {"children": [{"kind": "t3", "data": {
    "title": "New open model beats GPT-6 on coding", "subreddit": "LocalLLaMA", "score": 900, "num_comments": 200,
    "likes": True, "url": "https://lab.test/blog/model?utm_source=reddit", "permalink": "/r/LocalLLaMA/comments/b1/x/",
    "created_utc": NOW.timestamp() - 3 * HOUR}}]}}


def test_monids_reddit_posts_become_talk_after_the_filters():
    items, talk = tr.reddit_items(tr.reddit_posts(REDDIT), "LocalLLaMA", NOW, 100)
    assert items == []   # every url is the post's own Reddit page
    assert [p["title"] for p in talk] == ["Qwen4-35B-A3B was updated with a better MTP module", "What do you run locally?"]
    assert talk[0]["url"] == "https://www.reddit.com/r/LocalLLaMA/comments/a1/" and talk[0]["score"] == 480


def test_a_post_linking_to_an_article_becomes_a_candidate():
    items, _ = tr.reddit_items(tr.reddit_posts(LINKED), "LocalLLaMA", NOW, 100)
    assert items[0]["url"] == "https://lab.test/blog/model?utm_source=reddit" and items[0]["link_label"] == "lab.test"
    assert items[0]["score"] == 1300   # "likes": True is the reader's vote, not a count
    assert items[0]["discussion"] == "https://www.reddit.com/r/LocalLLaMA/comments/b1/x/"
    assert items[0]["signal"] == "900 upvotes, 200 comments on r/LocalLLaMA"


def test_a_model_named_in_top_reddit_posts_is_marked():
    talk = [{"subreddit": "LocalLLaMA", "title": "Qwen4-35B-A3B was updated", "score": 480, "comments": 107},
            {"subreddit": "singularity", "title": "qwen4-35b-a3b is great", "score": 100, "comments": 5}]
    items = [{"source": "Hugging Face", "key": "Qwen4-35B-A3B", "signal": "trending", "score": 10},
             {"source": "Hacker News", "signal": "300 points", "score": 300}]
    marked = tr.apply_reddit_talk(items, talk)
    assert marked[0]["signal"] == "trending · 2 top posts on r/LocalLLaMA, r/singularity" and marked[0]["score"] == 590
    assert marked[1]["signal"] == "300 points"


class Answer:
    def __init__(self, status, body):
        self.status_code, self.body, self.text = status, body, str(body)

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise nb.requests.HTTPError(str(self.status_code))


def test_a_monid_run_is_polled_until_done(monkeypatch):
    polls = [Answer(200, {"status": "RUNNING", "runId": "r1"}),
             Answer(200, {"status": "COMPLETED", "providerResponse": {"httpStatus": 200}, "output": REDDIT})]
    monkeypatch.setattr(tr.requests, "post", lambda *a, **k: Answer(202, {"status": "RUNNING", "runId": "r1"}))
    monkeypatch.setattr(tr.requests, "get", lambda *a, **k: polls.pop(0))
    monkeypatch.setattr(tr, "MONID_POLL", 0)
    assert tr.monid_run("p", "/free/reddit/x", {}, "k", tr.time.monotonic() + 10) == REDDIT


def test_only_free_endpoints_are_ever_called(monkeypatch):
    monkeypatch.setattr(tr.requests, "post", lambda *a, **k: pytest.fail("called a paid endpoint"))
    with pytest.raises(tr.MonidError):
        tr.monid_run("litescrape", "/reddit/subreddit-posts", {}, "k", tr.time.monotonic() + 10)


def test_a_provider_error_inside_a_completed_run_is_a_failure(monkeypatch):
    monkeypatch.setattr(tr.requests, "post", lambda *a, **k: Answer(200, {
        "status": "COMPLETED", "providerResponse": {"httpStatus": 404}, "output": {"error": "no such subreddit"}}))
    with pytest.raises(tr.MonidError) as e:
        tr.monid_run("p", "/free/reddit/x", {}, "k", tr.time.monotonic() + 10)
    assert "404" in str(e.value) and "no such subreddit" not in str(e.value)   # Monid's answer stays out of logs


def test_reddit_is_left_out_without_a_key_and_stops_on_a_bad_one(monkeypatch):
    monkeypatch.delenv("MONID_API_KEY", raising=False)
    assert tr.load_reddit(NOW, CFG) == ([], [])
    calls = []
    monkeypatch.setenv("MONID_API_KEY", "bad")
    monkeypatch.setattr(tr.requests, "post", lambda *a, **k: calls.append(1) or Answer(401, {"code": 401}))
    assert tr.load_reddit(NOW, CFG) == ([], []) and len(calls) == 1


def test_a_reddit_link_already_on_hacker_news_adds_to_it(monkeypatch):
    monkeypatch.setenv("MONID_API_KEY", "k")
    monkeypatch.setattr(tr, "monid_run", lambda *a: LINKED)
    reddit, talk = tr.load_reddit(NOW, {**CFG, "reddit_subreddits": ["LocalLLaMA", "OpenAI"]})
    assert len(reddit) == 1 and talk == []   # the same link in two subreddits counts once
    hn = [{"source": "Hacker News", "url": "https://lab.test/blog/model", "signal": "300 points", "score": 300}]
    merged = tr.merge_reddit(hn, reddit)
    assert len(merged) == 1 and "900 upvotes" in merged[0]["signal"] and merged[0]["score"] > 300
    assert len(tr.merge_reddit([], reddit)) == 1


def test_reddit_shows_in_the_prompt_and_message_only_when_used():
    assert "subreddits" not in tr.prompt_sources(False, False)
    assert "subreddits" in tr.prompt_sources(True, True)
    pick = {"topic": "T", "why": "w", "source": "Reddit", "url": "https://x.test", "signal": "s"}
    assert "Hacker News, Hugging Face and Reddit" in tr.message([(pick, pack("A."))], NOW, reddit_used=True)[0]
    assert "Reddit" not in tr.message([(pick, pack("A."))], NOW)[0].split("\n")[1]


def test_an_unreadable_reddit_link_is_skipped(monkeypatch):
    calls = []
    monkeypatch.setattr(ad, "build_pack", lambda url, key, s, source, light, summary: calls.append(summary) or pack("x"))
    tr.write_posts({"source": "Reddit", "title": "Claim", "url": "u", "text": "Claim"}, {}, "k")
    assert calls == [None]
