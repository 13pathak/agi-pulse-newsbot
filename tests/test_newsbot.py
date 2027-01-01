"""Offline tests: fake feeds, fake Gemini, fake Telegram.  Run: python -m pytest tests"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import newsbot  # noqa: E402

NOW = datetime(2026, 11, 6, 6, 0, tzinfo=timezone.utc)  # 11:30 IST


CONFIG = {
    "settings": {"max_drafts_per_run": 3, "max_drafts_per_day": 10, "min_importance": 6,
                 "lookback_hours": 18, "max_candidates": 50,
                 "quiet_hours_ist": ["23:00", "06:30"], "include_link": True,
                 "gemini_model": "gemini-flash-latest",
                 "gemini_fallback_models": ["gemini-3.6-flash", "gemini-3.5-flash-lite"]},
    "persona": "Factual AI news writer.",
    "keywords": ["artificial intelligence", "OpenAI", "Sarvam"],
    "feeds": [
        {"name": "The Verge", "url": "https://verge.test/ai", "ai_only": True},
        {"name": "TechCrunch", "url": "https://tc.test/ai", "ai_only": True},
        {"name": "The Hindu", "url": "https://hindu.test/tech", "ai_only": False},
        {"name": "Broken", "url": "https://broken.test/feed", "ai_only": True},
    ],
}


class Resp:
    def __init__(self, status=200, content=b"", payload=None):
        self.status_code, self.content, self._payload = status, content, payload
        self.ok = status < 400
        self.text = content.decode(errors="ignore")

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def test_cerebras_pictures_go_only_to_a_model_that_can_read_them(monkeypatch):
    bodies = []
    monkeypatch.setenv("CEREBRAS_API_KEY", "c")
    monkeypatch.setattr(newsbot.requests, "post", lambda url, json=None, **kw: bodies.append(json) or Resp(
        payload={"choices": [{"message": {"content": '{"posts": []}'}}]}))
    pictures = [{"label": "PICTURE i1", "mime": "image/png", "data": b"png"},
                {"label": "PICTURE i2", "mime": "image/webp", "data": b"webp"}]
    with pytest.raises(newsbot.GeminiUnavailable, match="cannot read pictures"):
        newsbot.call_cerebras("prompt", "cerebras:gpt-oss-120b", pictures)
    reply = newsbot.call_cerebras("prompt", "cerebras:qwen-3.8-27b", pictures)
    assert reply == {"posts": [], "written_by": "cerebras:qwen-3.8-27b"}
    content = bodies[0]["messages"][0]["content"]
    assert [part["type"] for part in content] == ["text", "text", "image_url"]        # WebP is not accepted
    assert content[2]["image_url"]["url"].startswith("data:image/png;base64,")
    assert bodies[0]["response_format"] == {"type": "json_object"}
    monkeypatch.setattr(newsbot.requests, "post", lambda url, **kw: Resp(payload={"choices": []}))
    with pytest.raises(newsbot.GeminiUnavailable, match="incomplete response"):
        newsbot.call_cerebras("prompt", "cerebras:gpt-oss-120b")


def test_call_decisions_request_and_errors(monkeypatch):
    calls = []
    replies = [Resp(payload={"answers": {"q": {"type": "noul", "noul": 0.8, "confidence": 0.8}}}),
               Resp(payload={"answers": {}}), Resp(status=400, content=b'{"error": {"code": "safety"}}')]

    def post(url, json=None, headers=None, **kw):
        calls.append((url, json, headers))
        return replies[len(calls) - 1]

    monkeypatch.setattr(newsbot.requests, "post", post)
    question = {"q": {"type": "noul", "instructions": "Is it?"}}
    assert newsbot.call_decisions("text", question, "k", "gemini-decision-2")["q"]["noul"] == 0.8
    url, body, headers = calls[0]
    assert url == "https://generativelanguage.googleapis.com/v1beta/decisions"
    assert body == {"model": "gemini-decision-2", "input": "text", "questions": question}
    assert headers == {"x-goog-api-key": "k"}
    for _ in range(2):                                      # a missing answer, then a refused request
        with pytest.raises(newsbot.GeminiUnavailable):
            newsbot.call_decisions("text", question, "k", "gemini-decision-2")


def test_shipped_config_is_valid_and_has_no_news_feeds():
    cfg = newsbot.load_config()
    assert cfg["settings"]["gemini_model"] and cfg["settings"]["account_profile"].strip()
    assert "feeds" not in cfg and "keywords" not in cfg


def test_url_normalization_dedupes_tracking():
    a = newsbot.item_id("https://Site.com/story/?utm_source=x", "t")
    b = newsbot.item_id("https://site.com/story", "t")
    assert a == b


def fake_gemini(monkeypatch, replies):
    """replies: model name -> status code (200 = valid empty answer)."""
    calls = []
    ok = {"candidates": [{"content": {"parts": [{"text": '{"picks": []}'}]}}]}

    def post(url, **kw):
        model = url.split("/models/")[1].split(":")[0]
        calls.append(model)
        return Resp(payload=ok) if replies[model] == 200 else Resp(status=replies[model])

    monkeypatch.setattr(newsbot.requests, "post", post)
    monkeypatch.setattr(newsbot.time, "sleep", lambda s: None)
    return calls


def test_gemini_skips_overloaded_and_retired_models(monkeypatch):
    calls = fake_gemini(monkeypatch, {"main": 503, "retired": 404, "good": 200})
    assert newsbot.call_gemini("p", "k", ["main", "retired", "good"]) == {"picks": []}
    assert calls == ["main", "main", "retired", "good"]   # 2 tries on main, 1 on each backup


def test_gemini_busy_everywhere_means_try_next_run(monkeypatch):
    fake_gemini(monkeypatch, {"main": 503, "retired": 404})
    with pytest.raises(newsbot.GeminiUnavailable):
        newsbot.call_gemini("p", "k", ["main", "retired"])


def test_gemini_all_models_retired_fails_loudly(monkeypatch):
    fake_gemini(monkeypatch, {"old1": 404, "old2": 404})
    with pytest.raises(RuntimeError, match="none of the configured Gemini models exist"):
        newsbot.call_gemini("p", "k", ["old1", "old2", "old1", None])


def test_a_reply_that_is_not_one_json_object_moves_on_to_the_next_model(monkeypatch):
    # A backup model once answered with a bare list, which crashed the run in select_picks.
    def reply(text):
        return Resp(payload={"candidates": [{"content": {"parts": [{"text": text}]}}]})
    replies = {"lister": reply('[{"n": 1}]'), "broken": reply("{not json"), "good": reply('{"picks": []}')}
    calls = []

    def post(url, **kw):
        model = url.split("/models/")[1].split(":")[0]
        calls.append(model)
        return replies[model]
    monkeypatch.setattr(newsbot.requests, "post", post)
    assert newsbot.call_gemini("p", "k", ["lister", "broken", "good"]) == {"picks": []}
    assert calls == ["lister", "broken", "good"]
    with pytest.raises(newsbot.GeminiUnavailable, match="unexpected JSON"):
        newsbot.call_gemini("p", "k", ["lister", "broken"])   # the run keeps its candidates for next time


def test_picture_failure_falls_back_to_text(monkeypatch):
    calls = []

    def post(url, json=None, **kw):
        calls.append(url.rsplit("/", 1)[1])
        return Resp(status=400, payload={"description": "Bad Request: failed to get HTTP URL content"}) \
            if url.endswith("sendPhoto") else Resp()

    monkeypatch.setattr(newsbot.requests, "post", post)
    newsbot.send_telegram("t", "1", "draft", [], photo="https://bad.test/x.png")
    assert calls == ["sendPhoto", "sendMessage"]


def candidate(source, number, category="news", snippet="A factual description.", **extra):
    url = f"https://example.test/{source}/{number}"
    return {"id": newsbot.item_id(url, ""), "url": url, "source": source,
            "title": f"{source} announces a distinct AI result {number}", "snippet": snippet,
            "published": NOW, "category": category, **extra}
