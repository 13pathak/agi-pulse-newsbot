"""A news draft and its takes arrive as one thread-ready Telegram message."""
import json
from datetime import timedelta

import yaml

from test_newsbot import NOW, Resp, env  # noqa: F401
import article_details as ad
import newsbot

TAKES = {"url": "https://verge.test/gpt6", "source": "The Verge", "light": True, "summary_only": False,
         "posts": [{"text": "Take one about GPT-6.", "picture": None, "verify_chart": False},
                   {"text": "Take two & <more>.", "picture": None, "verify_chart": False},
                   {"text": "Take three.", "picture": None, "verify_chart": False}],
         "details": [{"text": "GPT-6 costs $20 a month.", "picture": None, "unverified": False}],
         "check": "Is it available today?", "checklist": ["✅ price stated"], "album": [], "dropped": 0}


def takes_on(env, **extra):
    config = yaml.safe_load(env["cfg"].read_text())
    config["settings"].update(takes_for_all_stories=True, **extra)
    env["cfg"].write_text(yaml.safe_dump(config))


def run(env, when=NOW):
    return newsbot.run(now=when, config_path=env["cfg"], state_path=env["state"])


def builder(monkeypatch, result=TAKES):
    calls = []

    def build(entry, api_key, settings, light):
        calls.append(entry["url"])
        if isinstance(result, Exception):
            raise result
        return {**result, "url": entry["url"]}
    monkeypatch.setattr(ad, "build_for_entry", build)
    return calls


def test_news_and_takes_arrive_as_one_thread_message(env, monkeypatch):
    takes_on(env)
    calls = builder(monkeypatch)
    assert run(env) == 0
    assert len(env["sent"]) == 2 and len(calls) == 2         # one message per story, not two
    text = env["sent"][0]["text"]
    assert "1/ News" in text and "2/ Reply" in text
    assert "A. <code>Take one about GPT-6.</code>" in text
    assert "<code>Take two &amp; &lt;more&gt;.</code>" in text   # escaped for Telegram
    assert "<code>GPT-6 costs $20 a month.</code>" in text and "Is it available today?" in text
    assert "Editor note (not posted)" in text
    keyboard = env["sent"][0]["reply_markup"]["inline_keyboard"]
    assert keyboard[0][0]["text"] == "✅ Post 1/ on X" and len(keyboard) == 2
    state = json.loads(env["state"].read_text())
    assert state.get("details_queue", []) == []              # nothing left for the follow-up step
    assert state["details_daily"]["takes"] == 2
    assert newsbot.normalize_url(calls[0]) in state["details_done"]


def test_failed_takes_send_the_news_alone_and_queue_them(env, monkeypatch):
    takes_on(env)
    builder(monkeypatch, ad.DetailsError("paywall"))
    assert run(env) == 0
    text = env["sent"][0]["text"]
    assert "1/ News" not in text and "AI-assisted draft" in text
    assert env["sent"][0]["reply_markup"]["inline_keyboard"][0][0]["text"] == "✅ Post on X"
    queue = json.loads(env["state"].read_text())["details_queue"]
    assert [e["kind"] for e in queue] == ["takes", "takes"]  # the follow-up step tries again


def test_daily_takes_cap_sends_the_news_alone(env, monkeypatch):
    takes_on(env, takes_max_per_day=1)
    calls = builder(monkeypatch)
    assert run(env) == 0
    assert len(calls) == 1
    assert "1/ News" in env["sent"][0]["text"] and "1/ News" not in env["sent"][1]["text"]


def test_rejected_thread_still_delivers_the_news_draft(env, monkeypatch):
    takes_on(env, max_drafts_per_run=1)
    builder(monkeypatch)
    send, texts = newsbot.send_telegram, []

    def picky(token, chat, text, buttons, photo=""):
        texts.append(text)
        if "2/ Reply" in text:
            raise newsbot.TelegramError(400, "Bad Request: can't parse entities")
        return send(token, chat, text, buttons, photo)
    monkeypatch.setattr(newsbot, "send_telegram", picky)
    assert run(env) == 0
    assert len(texts) == 2 and "2/ Reply" not in texts[1]
    state = json.loads(env["state"].read_text())
    assert state["daily"]["count"] == 1                       # delivered, not retired
    assert [e["kind"] for e in state["details_queue"]] == ["takes"]


def test_takes_are_kept_when_telegram_is_down(env, monkeypatch):
    takes_on(env, max_drafts_per_run=1)
    calls = builder(monkeypatch)
    send = newsbot.send_telegram

    def offline(*_):
        raise newsbot.requests.ConnectionError("Offline")
    monkeypatch.setattr(newsbot, "send_telegram", offline)
    assert run(env) == 1
    assert json.loads(env["state"].read_text())["pending"][0]["takes_pack"]["posts"]
    monkeypatch.setattr(newsbot, "send_telegram", send)
    monkeypatch.setattr(newsbot, "fetch_sources", lambda *_: iter([]))
    assert run(env, NOW + timedelta(minutes=30)) == 0
    assert len(calls) == 1 and "2/ Reply" in env["sent"][-1]["text"]   # not written twice


def pick():
    item = {"source": "The Verge", "title": "GPT-6", "url": "https://verge.test/gpt6"}
    return {"item": item, "related": [], "importance": 9, "headline": "GPT-6"}


def test_facts_are_dropped_before_the_message_gets_too_long():
    long = {**TAKES, "details": [{"text": "x" * 1500, "unverified": True}] * 3}
    text = newsbot.telegram_message(pick(), "News.", takes=long)
    assert len(text) <= newsbot.TELEGRAM_TEXT_LIMIT
    assert "Facts for another reply" not in text and "Take three." in text
    short = newsbot.telegram_message(pick(), "News.", takes={**TAKES, "details": [{"text": "y", "unverified": True}]})
    assert "Facts for another reply" in short and "verify" in short


def test_long_message_with_picture_shows_it_as_a_preview(monkeypatch):
    calls = []
    monkeypatch.setattr(newsbot.requests, "post", lambda url, **kw: calls.append((url, kw["json"])) or Resp())
    newsbot.send_telegram("t", "1", "x" * 1500, [], photo="https://img.test/a.png")
    url, body = calls[0]
    assert url.endswith("/sendMessage")
    assert body["link_preview_options"] == {"url": "https://img.test/a.png", "prefer_large_media": True,
                                            "show_above_text": True}
    newsbot.send_telegram("t", "1", "short", [], photo="https://img.test/a.png")
    assert calls[1][0].endswith("/sendPhoto")                # short drafts keep the normal photo
    newsbot.send_telegram("t", "1", "x" * 1500, [])
    assert calls[2][1]["link_preview_options"] == {"is_disabled": True}


def test_official_story_past_the_pack_limit_gets_its_takes_in_the_thread(monkeypatch):
    calls = builder(monkeypatch)
    official = {"source": "OpenAI", "title": "GPT-6", "url": "https://openai.test/gpt6", "category": "primary"}
    story = {**pick(), "item": official}
    settings = {"takes_for_all_stories": True, "details_min_importance": 7, "details_max_per_day": 2}
    state = {}
    assert newsbot.takes_for_thread(state, story, settings, NOW) is None    # a full pack follows instead
    state["details_daily"]["count"] = 2                                     # today's packs are used up
    takes = newsbot.takes_for_thread(state, story, settings, NOW)
    assert takes["posts"] and calls == ["https://openai.test/gpt6"]
    assert takes["entry_url"] == "https://openai.test/gpt6"


def test_slow_takes_do_not_hold_up_the_news_draft():
    import threading
    release = threading.Event()

    def slow(entry, api_key, settings, light):
        release.wait(5)
        return TAKES
    entry = {"url": "https://verge.test/gpt6"}
    assert ad.thread_takes(entry, {}, {}, NOW, "k", builder=slow, wait=0.05) is None
    release.set()
    assert ad.thread_takes(entry, {}, {}, NOW, "k", builder=lambda *a: TAKES, wait=1) is TAKES
