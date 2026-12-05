"""Who-to-tag lines on drafts, and fresh big stories that skip the per-run limit."""
import json
from datetime import timedelta

import yaml

from test_newsbot import NOW, Resp, candidate, env  # noqa: F401
from test_queue import pick, state
import newsbot

HANDLES = {"OpenAI": "OpenAI", "Sam Altman": "@sama"}


def test_gemini_names_become_a_tag_line():
    cands = [candidate("Lab", 1, "primary")]
    result = {"picks": [{"primary_id": "c0", "importance": 8, "post": "OpenAI did a thing.",
                         "tag": ["@OpenAI", "openai", "Jane Doe & Co", "Sam Altman", 5, "Extra"]}]}
    picked = newsbot.select_picks(result, cands, 6, 5)[0]
    assert picked["tag"] == ["OpenAI", "openai", "Jane Doe & Co"]      # @ stripped, at most 3
    line = newsbot.tag_line(picked["tag"], HANDLES)
    assert line.startswith('🏷 <b>Tag:</b> <code>@OpenAI</code> <a href="https://x.com/OpenAI">↗</a> · '
                           '<code>@OpenAI</code>')   # any case
    assert '<a href="https://x.com/search?f=user&amp;q=Jane%20Doe%20%26%20Co">Jane Doe &amp; Co 🔍</a>' in line
    assert newsbot.tag_line(["Sam Altman"], HANDLES) == '🏷 <b>Tag:</b> <code>@sama</code> <a href="https://x.com/sama">↗</a>'
    assert newsbot.tag_line([], HANDLES) == ""


def test_tag_is_queued_and_shown_in_telegram():
    queue = state()
    newsbot.enqueue_picks(queue, [pick(1, tag=["OpenAI"])], NOW, {"min_importance": 6})
    queued = queue["pending"][0]
    assert queued["tag"] == ["OpenAI"]
    assert "🏷 <b>Tag:</b> <code>@OpenAI</code> <a" in newsbot.telegram_message(queued, "post", handles=HANDLES)
    assert "Tag:" not in newsbot.telegram_message({**queued, "tag": []}, "post", handles=HANDLES)
    assert "Tag:" not in newsbot.telegram_message({k: v for k, v in queued.items() if k != "tag"}, "post")


def test_paper_authors_reach_gemini(monkeypatch):
    payload = [{"paper": {"id": "2611.00009", "title": "A paper", "upvotes": 50, "summary": "We show x.",
                          "authors": [{"name": "Ada Lovelace"}, {"name": "Alan Turing"}, {"name": ""},
                                      {"name": "Grace Hopper"}, {"name": "Fourth Person"}],
                          "submittedOnDailyAt": "2026-11-06T00:00:00Z"}}]
    monkeypatch.setattr(newsbot.requests, "get", lambda url, **kw: Resp(payload=payload))
    feed = {"name": "Hugging Face Papers", "type": "hf_papers", "url": "https://hf.test/api", "days": 1}
    item = newsbot.fetch_feed(feed)[0]
    assert item["snippet"].startswith("Authors: Ada Lovelace, Alan Turing, Grace Hopper. Upvotes: 50.")
    assert "never @handles" in newsbot.PROMPT and "first author" in newsbot.PROMPT


def queued_story(number, importance=9, urgency="timely", age=1):
    story = pick(number, importance=importance, urgency=urgency, age=age)
    queue = state()
    newsbot.enqueue_picks(queue, [story], NOW - timedelta(hours=age), {"min_importance": 6})
    return queue["pending"][0]


def test_only_fresh_big_stories_are_instant():
    settings = {"instant_min_importance": 9, "breaking_window_hours": 6}
    assert newsbot.instant_story(queued_story(1), settings, NOW)
    assert newsbot.instant_story(queued_story(2, importance=8, urgency="breaking"), settings, NOW)
    assert not newsbot.instant_story(queued_story(3, importance=8), settings, NOW)        # not big enough
    assert not newsbot.instant_story(queued_story(4, age=10), settings, NOW)              # no longer fresh
    assert not newsbot.instant_story(queued_story(5), {}, NOW)                            # setting off
    future = {**queued_story(6), "published_at": (NOW + timedelta(hours=2)).isoformat()}
    assert not newsbot.instant_story(future, settings, NOW)                               # bad date


def test_fresh_big_stories_go_out_beyond_the_per_run_limit(env, monkeypatch):
    config = yaml.safe_load(env["cfg"].read_text())
    config["settings"].update(max_drafts_per_run=1, instant_min_importance=9)
    env["cfg"].write_text(yaml.safe_dump(config))
    queue = state()
    stories = [pick(n, importance=9) for n in range(1, 6)] + [pick(9, importance=7)]
    newsbot.enqueue_picks(queue, stories, NOW, config["settings"])
    newsbot.save_state(queue, NOW, env["state"])
    monkeypatch.setattr(newsbot, "fetch_sources", lambda *_: iter([]))
    assert newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"]) == 0
    assert len(env["sent"]) == 1 + newsbot.INSTANT_EXTRA_PER_RUN     # the limit, plus at most 3 more
    left = json.loads(env["state"].read_text())["pending"]
    assert sorted(p["importance"] for p in left) == [7, 9]           # the routine story still waits


def test_india_and_china_stories_get_a_niche_boost():
    cands = [candidate("Lab", 1, "primary"), candidate("Lab", 2, "primary")]
    result = {"picks": [{"primary_id": "c0", "importance": 8, "post": "Sarvam did a thing.", "region": "india"},
                        {"primary_id": "c1", "importance": 8, "post": "Someone did a thing.", "region": "mars"}]}
    picks = newsbot.select_picks(result, cands, 6, 5)
    assert [p["region"] for p in picks] == ["india", "global"]          # unknown regions become global
    queue = state()
    settings = {"min_importance": 6, "niche_regions": ["india", "china"], "niche_boost": 0.5}
    newsbot.enqueue_picks(queue, picks, NOW, settings)
    india, other = sorted(queue["pending"], key=lambda p: p["region"] != "india")
    gap = newsbot.story_priority(india, NOW, settings)[0] - newsbot.story_priority(other, NOW, settings)[0]
    assert abs(gap - 0.5) < 1e-6
    assert "India story, few accounts cover it" in newsbot.story_priority(india, NOW, settings)[1]
    assert newsbot.story_priority(india, NOW, {"min_importance": 6})[0] == newsbot.story_priority(
        other, NOW, {"min_importance": 6})[0]                              # off without the setting
    assert '"region": "global"' in newsbot.PROMPT
