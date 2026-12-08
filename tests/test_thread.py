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
    assert text.index("1/ Your post") < text.index("A. <code>Take one") < text.index("2/ Reply")
    assert text.index("2/ Reply") < text.index("<code>OpenAI announced GPT-6.")   # the news is the reply
    assert "A. <code>Take one about GPT-6.</code>" in text
    assert "<code>Take two &amp; &lt;more&gt;.</code>" in text   # escaped for Telegram
    assert "<code>GPT-6 costs $20 a month.</code>" in text and "Is it available today?" in text
    assert "Editor note (not posted)" in text
    keyboard = env["sent"][0]["reply_markup"]["inline_keyboard"]
    assert [b["text"] for b in keyboard[0]] == ["✅ Post A on X", "✅ Post B on X", "✅ Post C on X"]
    assert "Take%20one%20about%20GPT-6." in keyboard[0][0]["url"] and len(keyboard) == 2
    state = json.loads(env["state"].read_text())
    assert state.get("details_queue", []) == []              # nothing left for the follow-up step
    assert state["details_daily"]["takes"] == 2
    assert newsbot.normalize_url(calls[0]) in state["details_done"]


def test_failed_takes_send_the_news_alone_and_queue_them(env, monkeypatch):
    takes_on(env)
    builder(monkeypatch, ad.DetailsError("paywall"))
    assert run(env) == 0
    text = env["sent"][0]["text"]
    assert "2/ Reply" not in text and "AI-assisted draft" in text
    assert env["sent"][0]["reply_markup"]["inline_keyboard"][0][0]["text"] == "✅ Post on X"
    queue = json.loads(env["state"].read_text())["details_queue"]
    assert [e["kind"] for e in queue] == ["takes", "takes"]  # the follow-up step tries again


def test_daily_takes_cap_sends_the_news_alone(env, monkeypatch):
    takes_on(env, takes_max_per_day=1)
    calls = builder(monkeypatch)
    assert run(env) == 0
    assert len(calls) == 1
    assert "2/ Reply" in env["sent"][0]["text"] and "2/ Reply" not in env["sent"][1]["text"]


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


def test_long_message_shows_its_picture_large_at_the_top_of_one_message(monkeypatch):
    calls = []
    monkeypatch.setattr(newsbot.requests, "post", lambda url, **kw: calls.append((url, kw["json"])) or Resp())
    newsbot.send_telegram("t", "1", "x" * 1500, [], photo="https://img.test/a.png")
    assert [url.rsplit("/", 1)[1] for url, _ in calls] == ["sendMessage"]    # one message, not photo + text
    assert calls[0][1]["link_preview_options"] == {"url": "https://img.test/a.png", "prefer_large_media": True,
                                                   "show_above_text": True}
    newsbot.send_telegram("t", "1", "short", [], photo="https://img.test/a.png")
    assert calls[1][0].endswith("/sendPhoto") and calls[1][1]["caption"] == "short"   # short drafts: caption
    newsbot.send_telegram("t", "1", "x" * 1500, [])
    assert calls[2][1]["link_preview_options"] == {"is_disabled": True}             # no picture: no preview


def test_a_refused_picture_preview_never_stops_a_long_message(monkeypatch):
    sent = []

    def post(url, json=None, **kw):
        sent.append(json["link_preview_options"])
        if "url" in json["link_preview_options"]:
            return Resp(status=400, payload={"description": "Bad Request: wrong type of the web page content"})
        return Resp()
    monkeypatch.setattr(newsbot.requests, "post", post)
    newsbot.send_telegram("t", "1", "x" * 1500, [], photo="https://bad.test/a.png")
    assert sent[-1] == {"is_disabled": True} and len(sent) == 2      # the text went out without the picture


def test_a_dropped_long_message_is_sent_again_whole_next_run(env, monkeypatch):
    from test_queue import pick as queued_pick, state as empty_state
    takes_on(env, max_drafts_per_run=1, attach_images=True, picture_check=False)
    builder(monkeypatch, {**TAKES, "check": "A long claim to verify. " * 40})   # past the caption limit
    queued = queued_pick(1, importance=9)
    queued["item"].update(images=True, image="https://img.test/a.png")
    queue = empty_state()
    newsbot.enqueue_picks(queue, [queued], NOW, {"min_importance": 6})
    newsbot.save_state(queue, NOW, env["state"])
    monkeypatch.setattr(newsbot, "fetch_sources", lambda *_: iter([]))
    calls = []

    def post(url, json=None, **kw):
        calls.append((url.rsplit("/", 1)[1], json["link_preview_options"].get("url")))
        if len(calls) == 1:
            raise newsbot.requests.ConnectionError("dropped")
        return Resp()
    monkeypatch.setattr(newsbot.requests, "post", post)
    assert run(env) == 1
    assert "text_only" not in json.loads(env["state"].read_text())["pending"][0]
    assert run(env, NOW + timedelta(minutes=30)) == 0
    assert calls == [("sendMessage", "https://img.test/a.png")] * 2   # one message each time, picture included


def test_every_post_is_tap_to_copy():
    text = newsbot.telegram_message(pick(), "News & more.", takes=TAKES)
    assert "<code>News &amp; more.</code>" in text and "<code>Take three.</code>" in text
    alone = newsbot.telegram_message(pick(), "News & more.")
    assert "<code>News &amp; more.</code>" in alone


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


def test_news_can_still_lead_the_thread(env, monkeypatch):
    takes_on(env, thread_lead="news")
    builder(monkeypatch)
    assert run(env) == 0
    text = env["sent"][0]["text"]
    assert text.index("1/ News") < text.index("<code>OpenAI announced GPT-6.") < text.index("2/ Reply")
    assert env["sent"][0]["reply_markup"]["inline_keyboard"][0][0]["text"] == "✅ Post 1/ on X"


def test_thread_takes_give_the_first_gemini_model_one_try(monkeypatch):
    # Two tries at 90s each would use up the whole wait before any backup model is asked.
    seen = []
    monkeypatch.setattr(ad, "build_for_entry", lambda entry, key, settings, light: seen.append(settings) or TAKES)
    assert ad.thread_takes({"url": "https://verge.test/a"}, {}, {"takes_judge": True}, NOW, "k") is TAKES
    assert seen[0]["first_model_tries"] == 1 and seen[0]["takes_judge"]


def test_a_slow_first_model_moves_on_to_a_backup_after_one_try(monkeypatch):
    tries = []

    def post(url, body, key, model, tries_):
        tries.append((model, tries_))
        if model == "slow":
            raise newsbot.GeminiUnavailable("slow: ReadTimeout")
        return type("R", (), {"ok": True, "json": lambda self: {"candidates": [
            {"content": {"parts": [{"text": '{"posts": []}'}]}}]}})()
    monkeypatch.setattr(newsbot, "_post_gemini", lambda url, body, key, model, tries: post(url, body, key, model, tries))
    ad.call_gemini("p", [], "k", ["slow", "backup"], first_tries=1)
    assert tries == [("slow", 1), ("backup", 1)]
    tries.clear()
    ad.call_gemini("p", [], "k", ["slow", "backup"])          # outside a news run: two tries as before
    assert tries[0] == ("slow", 2)


def test_waiting_for_takes_is_capped_over_a_whole_run(monkeypatch):
    waits = []
    monkeypatch.setattr(ad, "thread_takes", lambda entry, state, s, now, key, wait: waits.append(wait) or TAKES)
    settings = {"takes_for_all_stories": True}
    deadline = newsbot.time.monotonic() + 100
    assert newsbot.takes_for_thread({}, pick(), settings, NOW, deadline)
    assert 90 < waits[0] <= 100                              # less than the full wait: the budget is nearly spent
    assert newsbot.takes_for_thread({}, pick(), settings, NOW, newsbot.time.monotonic() + 30) is None
    assert len(waits) == 1                                   # too little time left: the takes follow separately


def test_takes_wait_out_a_moment_when_every_model_is_busy():
    # Every model refusing at once is usually a per-minute quota: the separate step used to
    # succeed a minute later, after the news draft had already gone out alone.
    calls, naps = [], []

    def busy_then_fine(entry, api_key, settings, light):
        calls.append(1)
        if len(calls) < 3:
            raise newsbot.GeminiUnavailable("gemini-flash-latest: HTTP 429")
        return TAKES
    assert ad.thread_takes({"url": "https://verge.test/a"}, {}, {}, NOW, "k",
                           builder=busy_then_fine, sleep=naps.append) is TAKES
    assert naps == [45, 60] and len(calls) == 3


def test_takes_do_not_retry_without_time_for_gemini_to_answer():
    naps = []

    def busy(entry, api_key, settings, light):
        raise newsbot.GeminiUnavailable("gemini-flash-latest: HTTP 429")
    assert ad.thread_takes({"url": "https://verge.test/a"}, {}, {}, NOW, "k",
                           builder=busy, wait=80, sleep=naps.append) is None
    assert naps == []        # 45s of waiting would leave too little of the 80s for an answer
