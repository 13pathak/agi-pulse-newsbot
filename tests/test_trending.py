"""What's hot: the daily message of AI topics from Hacker News and Hugging Face."""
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
