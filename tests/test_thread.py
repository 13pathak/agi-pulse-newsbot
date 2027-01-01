"""Long messages with a picture, and Gemini backups."""
from test_newsbot import Resp
import article_details as ad
import newsbot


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
    ad.call_gemini("p", [], "k", ["slow", "backup"])          # two tries by default
    assert tries[0] == ("slow", 2)
