"""Offline tests: fake feeds, fake Gemini, fake Telegram.  Run: python -m pytest tests"""
import json
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from collections import Counter
from copy import deepcopy
from email.utils import format_datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import newsbot  # noqa: E402
import daily_recap  # noqa: E402

NOW = datetime(2026, 11, 6, 6, 0, tzinfo=timezone.utc)  # 11:30 IST


def rss(items):
    body = "".join(
        f"<item><title>{t}</title><link>{l}</link><description>{d}</description>"
        f"<pubDate>{format_datetime(p)}</pubDate></item>" for t, l, d, p in items)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'.encode()


FEEDS = {
    "https://verge.test/ai": rss([
        ("OpenAI launches GPT-6", "https://verge.test/gpt6?utm_source=rss", "A new model.", NOW),
        ("10 best AI gadgets on sale", "https://verge.test/deals", "Shopping.", NOW),
        ("Old story", "https://verge.test/old", "Stale.", datetime(2026, 11, 1, tzinfo=timezone.utc)),
    ]),
    "https://tc.test/ai": rss([("GPT-6 is here", "https://tc.test/gpt6", "OpenAI's new model.", NOW)]),
    "https://hindu.test/tech": rss([
        ("Sarvam AI unveils Hindi voice model", "https://hindu.test/sarvam", "Bengaluru startup.", NOW),
        ("New smartphone launched in India", "https://hindu.test/phone", "Camera upgrade.", NOW),
    ]),
}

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


@pytest.fixture
def env(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    import yaml
    cfg.write_text(yaml.safe_dump(CONFIG))
    state = tmp_path / "state.json"
    sent, prompts, gemini_models = [], [], []

    def fake_get(url, **kw):
        if url in FEEDS:
            return Resp(content=FEEDS[url])
        return Resp(status=404)

    def fake_post(url, json=None, **kw):
        if "generativelanguage" in url:
            model = url.split("/models/")[1].split(":")[0]
            gemini_models.append(model)
            prompt = json["contents"][0]["parts"][0]["text"]
            prompts.append(prompt)
            items = __import__("json").loads(prompt.split("ITEMS:\n")[1].split("\n\nReply with")[0])
            ids = {i["title"]: i["id"] for i in items}
            picks = []
            if "OpenAI launches GPT-6" in ids:
                picks.append({"primary_id": ids["OpenAI launches GPT-6"],
                              "related_ids": [ids.get("GPT-6 is here")], "importance": 10,
                              "headline": "OpenAI releases GPT-6",
                              "post": "OpenAI announced GPT-6.",
                              "editor_note": "Check the release details before comparing it with earlier models."})
            if "Sarvam AI unveils Hindi voice model" in ids:
                picks.append({"primary_id": ids["Sarvam AI unveils Hindi voice model"], "related_ids": [],
                              "importance": 8, "headline": "Sarvam Hindi voice model",
                              "post": "Sarvam unveiled a Hindi voice model.",
                              "editor_note": "Check availability and listening samples before assessing voice quality."})
            if "10 best AI gadgets on sale" in ids:
                picks.append({"primary_id": ids["10 best AI gadgets on sale"], "related_ids": [],
                              "importance": 2, "headline": "deals", "post": "deals"})
            text = __import__("json").dumps({"picks": picks})
            return Resp(payload={"candidates": [{"content": {"parts": [{"text": text}]}}]})
        if "api.telegram.org" in url:
            sent.append(json)
            return Resp()
        raise AssertionError(url)

    monkeypatch.setattr(newsbot.requests, "get", fake_get)
    monkeypatch.setattr(newsbot.requests, "post", fake_post)
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    return {"cfg": cfg, "state": state, "sent": sent, "prompts": prompts, "models": gemini_models}


def test_full_run(env):
    assert newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"]) == 0
    sent = env["sent"]
    assert len(sent) == 2                                   # GPT-6 + Sarvam; deals filtered by score
    prompt = env["prompts"][0]
    assert "Old story" not in prompt                        # too old
    assert "smartphone" not in prompt                       # not AI (keyword filter)
    assert "Sarvam" in prompt
    first = sent[0]
    assert "importance 10/10" in first["text"] and "Also covered by: TechCrunch" in first["text"]
    assert "Editor note (not posted): Check the release details" in first["text"]
    intent = first["reply_markup"]["inline_keyboard"][0][0]["url"]
    post = urllib.parse.unquote(intent.split("text=")[1])
    assert post.endswith("via The Verge https://verge.test/gpt6?utm_source=rss")
    assert newsbot.x_len(post) <= 280
    st = json.loads(env["state"].read_text())
    assert st["daily"]["count"] == 2 and len(st["covered"]) == 2
    # The daily recap video reads these from each delivered story.
    entry = st["covered"][0]
    assert entry["importance"] == 10 and entry["source"] == "The Verge"
    assert entry["post"] and entry["url"].startswith("https://verge.test/gpt6")
    assert entry["category"] in daily_recap.CATEGORY_LABELS
    card = daily_recap.plan([entry])[0]
    assert card["headline"] == entry["headline"] and card["source"] == "The Verge"


def use_decision_model(env):
    import yaml
    cfg = yaml.safe_load(env["cfg"].read_text())
    cfg["settings"]["decision_model"] = "gemini-decision-2"
    env["cfg"].write_text(yaml.safe_dump(cfg))


def test_fact_check_flags_only_doubtful_drafts(env, monkeypatch):
    use_decision_model(env)
    asked = {}

    def decisions(text, questions, key, model):
        asked.update(text=text, questions=questions, model=model)
        return {"s1": {"noul": 0.3}, "s2": {"noul": 0.95}}

    monkeypatch.setattr(newsbot, "call_decisions", decisions)
    assert newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"]) == 0
    first, second = (m["text"] for m in env["sent"])
    assert "Fact check: 30% chance" in first and "Fact check" not in second
    assert asked["model"] == "gemini-decision-2" and set(asked["questions"]) == {"s1", "s2"}
    assert "DRAFT POST: OpenAI announced GPT-6." in asked["text"] and "OpenAI launches GPT-6. A new model." in asked["text"]


def test_fact_check_failure_never_blocks_drafts(env, monkeypatch):
    use_decision_model(env)

    def down(*a):
        raise newsbot.GeminiUnavailable("gemini-decision-2: HTTP 429")
    monkeypatch.setattr(newsbot, "call_decisions", down)
    assert newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"]) == 0
    assert len(env["sent"]) == 2 and not any("Fact check" in m["text"] for m in env["sent"])


def triage_stub(calls, ai=None, importance=None):
    """A decision model that answers the fact check with 0.9 and triage from the given
    {headline fragment: value} maps (defaults: 0.5 chance of AI, importance 2)."""
    def decisions(content, questions, key, model):
        calls.append(questions)
        if "s1" in questions:
            return {name: {"noul": 0.9} for name in questions}
        answers = {}
        for line in content.splitlines():
            if line.startswith("ITEM "):
                n = line.split(" ")[1]
                pick = lambda table, default: next((v for k, v in (table or {}).items() if k in line), default)
                answers[f"imp{n}"] = {"score": pick(importance, 2.0)}
                if f"ai{n}" in questions:
                    answers[f"ai{n}"] = {"noul": pick(ai, 0.5)}
        return answers
    return decisions


def test_triage_adds_missed_ai_stories_and_leaves_out_keyword_noise(env, monkeypatch):
    use_decision_model(env)
    calls = []
    monkeypatch.setattr(newsbot, "call_decisions", triage_stub(calls, ai={"smartphone": 0.9, "Sarvam": 0.05}))
    assert newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"]) == 0
    prompt = env["prompts"][0]
    assert "New smartphone launched in India" in prompt     # no keyword, but judged to be about AI
    assert "Sarvam" not in prompt                           # keyword match, judged not about AI
    asked = calls[0]
    assert sum(name.startswith("ai") for name in asked) == 2   # only the general feed's two items
    assert sum(name.startswith("imp") for name in asked) == 5
    assert len(json.loads(env["state"].read_text())["triage"]) == 5
    triage_calls = sum("s1" not in c for c in calls)
    newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"])
    assert sum("s1" not in c for c in calls) == triage_calls   # verdicts are remembered, not asked again


def test_triage_sends_the_strongest_stories_when_slots_are_short(env, monkeypatch):
    import yaml
    use_decision_model(env)
    cfg = yaml.safe_load(env["cfg"].read_text())
    cfg["settings"]["max_candidates"] = 1
    env["cfg"].write_text(yaml.safe_dump(cfg))
    scores = {"GPT-6 is here": 3.0, "OpenAI launches": 0.2, "gadgets": 0.1, "Sarvam": 1.0}
    monkeypatch.setattr(newsbot, "call_decisions", triage_stub([], importance=scores))
    newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"])
    assert "GPT-6 is here" in env["prompts"][0] and "OpenAI launches GPT-6" not in env["prompts"][0]


def test_triage_failure_keeps_the_keyword_filter(env, monkeypatch):
    use_decision_model(env)

    def down(*a):
        raise newsbot.GeminiUnavailable("gemini-decision-2: HTTP 429")
    monkeypatch.setattr(newsbot, "call_decisions", down)
    assert newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"]) == 0
    assert "smartphone" not in env["prompts"][0] and "Sarvam" in env["prompts"][0] and len(env["sent"]) == 2


def test_picture_check_drops_only_pictures_judged_unhelpful(monkeypatch):
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    fetched, asked = [], []
    monkeypatch.setattr(newsbot.requests, "get", lambda url, **kw: fetched.append(url) or Resp(content=png))

    def decisions(content, questions, key, model):
        asked.append(content)
        return {"picture": {"noul": 0.2 if "hero" in url_of[0] else 0.9}}

    monkeypatch.setattr(newsbot, "call_decisions", decisions)
    pick = {"headline": "OpenAI releases GPT-6", "post": "OpenAI announced GPT-6."}
    url_of = ["https://x.test/hero.png"]
    assert not newsbot.picture_helps(pick, url_of[0], "k", "gemini-decision-2")
    assert not newsbot.picture_helps(pick, url_of[0], "k", "gemini-decision-2") and len(asked) == 1   # remembered
    text, image = asked[0]
    assert "DRAFT POST: OpenAI announced GPT-6." in text["text"]
    assert image["type"] == "image" and image["mime_type"] == "image/png" and image["data"]
    url_of[0] = "https://x.test/chart.png"
    assert newsbot.picture_helps(pick, url_of[0], "k", "gemini-decision-2") and len(asked) == 2
    assert newsbot.picture_helps(pick, url_of[0], "k", "")                      # no model: keep the picture
    monkeypatch.setattr(newsbot.requests, "get", lambda url, **kw: Resp(content=b"<html>"))
    assert newsbot.picture_helps({**pick, "picture": None}, "https://x.test/page", "k", "m") and len(asked) == 2


def replacement_setup(monkeypatch, verdicts, article_images=(), article_error=None):
    """Fake article page, picture downloads and decision model for the replacement search."""
    import article_details as ad
    big = b"\x89PNG\r\n\x1a\n" + b"0" * 20_000
    small = b"\x89PNG\r\n\x1a\n" + b"0" * 100
    asked = []

    def fetch_article(url):
        if article_error:
            raise ad.DetailsError(article_error)
        return {"images": [{"url": u} for u in article_images]}

    def get(url, **kw):
        asked.append(url)
        if url.startswith("https://other.test/story"):
            return Resp(content=b'<meta property="og:image" content="https://other.test/product.jpg">')
        return Resp(content=small if "tiny" in url else big)

    def decisions(content, questions, key, model):   # judges the picture downloaded last
        return {"picture": {"noul": verdicts[asked[-1]]}}

    monkeypatch.setattr(ad, "fetch_article", fetch_article)
    monkeypatch.setattr(newsbot.requests, "get", get)
    monkeypatch.setattr(newsbot, "call_decisions", decisions)
    pick = {"headline": "Google opens preorders for smartglasses", "post": "Google opened preorders.",
            "item": {"url": "https://verge.test/glasses", "source": "The Verge"},
            "related": [{"url": "https://other.test/story", "source": "Other News", "images": True},
                        {"url": "https://nopics.test/story", "source": "No Pictures", "images": False}]}
    return pick, asked


def test_rejected_picture_is_replaced_by_one_from_inside_the_article(monkeypatch):
    verdicts = {"https://cdn.test/hero.jpg?w=1200": 0.1, "https://cdn.test/stock.jpg": 0.2,
                "https://cdn.test/chart.png": 0.8}
    pick, asked = replacement_setup(monkeypatch, verdicts, article_images=[
        "https://cdn.test/hero.jpg?w=600",          # the rejected picture at another size: skipped
        "https://cdn.test/tiny.png",                # too small to be worth showing
        "https://cdn.test/stock.jpg", "https://cdn.test/chart.png"])
    assert not newsbot.picture_helps(pick, "https://cdn.test/hero.jpg?w=1200", "k", "m")
    found = newsbot.find_replacement(pick, "https://cdn.test/hero.jpg?w=1200", "k", "m", tries=4)
    assert found == ("https://cdn.test/chart.png", "the article")
    assert [u for u in asked if u in verdicts] == list(verdicts)              # each picture asked once
    assert pick["picture_checks"] == verdicts


def test_replacement_falls_back_to_other_outlets_and_respects_the_limit(monkeypatch):
    verdicts = {"https://other.test/product.jpg": 0.7}
    pick, asked = replacement_setup(monkeypatch, verdicts, article_error="Too little readable text")
    found = newsbot.find_replacement(pick, "https://verge.test/hero.jpg", "k", "m", tries=4)
    assert found == ("https://other.test/product.jpg", "Other News's coverage")
    assert not any("nopics" in u for u in asked)          # that source's pictures are not offered

    verdicts = {"https://cdn.test/a.jpg": 0.1, "https://cdn.test/b.jpg": 0.1, "https://cdn.test/c.jpg": 0.9}
    pick, asked = replacement_setup(monkeypatch, verdicts, article_images=list(verdicts))
    assert newsbot.find_replacement(pick, "https://verge.test/hero.jpg", "k", "m", tries=2) == ("", "")
    assert len(pick["picture_checks"]) == 2                                      # stopped after two
    assert newsbot.find_replacement(pick, "https://verge.test/hero.jpg", "k", "m", tries=0) == ("", "")


def test_replacement_search_stops_when_the_model_is_busy(monkeypatch):
    pick, _ = replacement_setup(monkeypatch, {"https://cdn.test/a.jpg": 0.9},
                                article_images=["https://cdn.test/a.jpg", "https://cdn.test/b.jpg"])
    calls = []

    def busy(*a):
        calls.append(1)
        raise newsbot.GeminiUnavailable("m: HTTP 503")

    monkeypatch.setattr(newsbot, "call_decisions", busy)
    assert newsbot.find_replacement(pick, "https://verge.test/hero.jpg", "k", "m", tries=4) == ("", "")
    assert len(calls) == 1                         # an unchecked picture is never attached


BING_RSS = b"""<?xml version="1.0"?><rss version="2.0" xmlns:News="https://www.bing.com/news/search?q=x">
<channel><title>x</title>
<item><title>Swiggy cuts 340 Instamart roles as unit restructures</title>
<link>http://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;url=https%3a%2f%2fwww.business-standard.com%2fswiggy-cuts&amp;c=1</link>
<News:Source>Business Standard</News:Source><News:Image>http://www.bing.com/th?id=ONUT.abc&amp;pid=News</News:Image></item>
<item><title>Swiggy Instamart cuts 340 roles, entrackr reports</title>
<link>http://www.bing.com/news/apiclick.aspx?url=https%3a%2f%2fentrackr.com%2fsame-outlet</link>
<News:Source>Entrackr</News:Source></item>
<item><title>Zomato launches a new food app</title>
<link>http://www.bing.com/news/apiclick.aspx?url=https%3a%2f%2fother.test%2fzomato</link>
<News:Source>Other</News:Source></item>
<item><title>Instamart to cut 340 jobs at Swiggy</title>
<link>http://www.bing.com/news/apiclick.aspx?url=https%3a%2f%2fwww.hindubusinessline.test%2finstamart</link>
<News:Source>BusinessLine</News:Source></item>
</channel></rss>"""


def test_news_search_finds_other_outlets_covering_the_story(monkeypatch):
    seen = []
    monkeypatch.setattr(newsbot.requests, "get", lambda url, **kw: seen.append(kw["params"]) or Resp(content=BING_RSS))
    pick = {"headline": "Swiggy's Instamart cuts 340 roles in restructuring", "item": {"title": ""}}
    found = newsbot.web_coverage(pick, {"entrackr.com"})
    assert seen[0]["q"] == pick["headline"] and seen[0]["format"] == "rss"
    assert found == [   # the source's own outlet and an unrelated story are left out
        {"url": "https://www.business-standard.com/swiggy-cuts", "source": "Business Standard",
         "image": "http://www.bing.com/th?id=ONUT.abc&pid=News&w=1200&h=628&c=7"},
        {"url": "https://www.hindubusinessline.test/instamart", "source": "BusinessLine", "image": ""}]
    monkeypatch.setattr(newsbot.requests, "get", lambda url, **kw: Resp(status=403))
    assert newsbot.web_coverage(pick, set()) == []


def test_crops_and_sizes_of_one_picture_share_a_key():
    key = newsbot.picture_key
    assert key("https://a.test/2026/11/M-Funding-social.jpg") == key("https://a.test/2026/11/M-Funding-ftr-760x570.webp")
    assert key("https://a.test/AI-model-social-.png") == key("https://b.test/AI-model-featured-760x570.png") == "ai-model"
    assert key("https://a.test/gettyimages-2306835116.jpg") != key("https://a.test/gettyimages-2305973751.jpg")
    assert key("https://a.test/1.jpg") == key("https://a.test/image.png") == ""      # too short to trust


def test_story_without_its_own_picture_gets_one_from_other_coverage(monkeypatch):
    verdicts = {"https://bs.test/og.jpg": 0.8}
    pick, asked = replacement_setup(monkeypatch, verdicts, article_images=["https://cdn.test/own.jpg"])
    pick["related"] = []
    monkeypatch.setattr(newsbot, "web_coverage", lambda p, hosts: [{"url": "https://bs.test/story",
                                                                     "source": "Business Standard", "image": ""}])
    monkeypatch.setattr(newsbot, "og_image", lambda url: "https://bs.test/og.jpg")
    found = newsbot.find_replacement(pick, "", "k", "m", tries=5, own=False)
    assert found == ("https://bs.test/og.jpg", "Business Standard's coverage")
    assert "https://cdn.test/own.jpg" not in asked        # this source's pictures are not allowed
    assert newsbot.find_replacement({**pick, "picture_checks": {}}, "", "k", "m", tries=5, own=False,
                                    web=False) == ("", "")


def test_more_stories_cards_on_the_page_are_not_replacement_candidates():
    story = newsbot.story_words("SpaceX receives FCC approval for orbital data centers")
    assert newsbot.about_another_story({"alt": "The loneliest peptide party in New York"}, story)
    assert not newsbot.about_another_story({"alt": "SpaceX Starship on the launch pad"}, story)
    assert not newsbot.about_another_story({"alt": ""}, story)                    # no alt: let the model judge
    assert not newsbot.about_another_story({"alt": "Benchmark results by task", "caption": "Chart"}, story)


@pytest.mark.parametrize("text,reasons", [
    ("Tencent linked WorkBuddy to Keynote, enabling users to edit slides in chat.", ['a trailing ", …ing" clause']),
    ("Adani will spend 1 trillion rupees on data centers, while expanding to 1.5 GW.", ['a trailing ", …ing" clause']),
    ("Nato chief Mark Rutte stated the threat is real.", ['"stated" (say "said")']),
    ("Cohere released two models designed for speech recognition.", ['"designed to"']),
    ("The lab serves as a hub for 40 startups.", ['"serves as" / "stands as" / "boasts"']),
    ("HCLTech plans a fund for artificial intelligence startups.", ['"artificial intelligence" (say "AI")']),
    ("Nvidia, Microsoft and OpenAI formed a group on agent data standards.", []),        # a list of names is fine
    ("Beijing's pilot covers 372 models from eight automakers, including Xiaomi and Nio.", []),
    ("Ministry of Artificial Intelligence officials said the rules start in March.", []),  # a proper name
    ("Mark Rutte said the threat is real. Nato is treating it seriously.", []),
])
def test_news_tells(text, reasons):
    assert newsbot.news_tells(text) == reasons


def test_telegram_flags_ai_sounding_wording_in_the_news_post():
    pick = {"item": {"source": "The Verge", "title": "t"}, "related": [], "importance": 7, "headline": "h"}
    text = newsbot.telegram_message(pick, "Rutte stated the threat is real, marking a shift.")
    assert ("✍️ Reads as AI-written (the news post): a trailing &quot;, …ing&quot; clause, "
            "&quot;stated&quot; (say &quot;said&quot;).") in text
    assert "✍️" not in newsbot.telegram_message(pick, "Rutte said the threat is real.")


def test_news_prompt_asks_for_plain_wording():
    assert '"said", not "stated"' in newsbot.PROMPT and "Researchers at <lab> introduced" in newsbot.PROMPT


def test_telegram_note_names_where_a_replacement_picture_came_from():
    pick = {"item": {"source": "The Verge", "title": "t"}, "related": [], "importance": 7,
            "headline": "h", "photo_from": "the article"}
    text = newsbot.telegram_message(pick, "post", has_photo=True)
    assert "Picture from the article (the source's preview picture added nothing)" in text
    assert "Picture from" not in newsbot.telegram_message(pick, "post", has_photo=False)


def test_cerebras_writes_the_draft_when_every_gemini_model_is_busy(env, monkeypatch):
    import yaml
    cfg = yaml.safe_load(env["cfg"].read_text())
    cfg["settings"]["gemini_fallback_models"] = ["gemini-3.6-flash", "cerebras:gpt-oss-120b", "cerebras:qwen-3.8-27b"]
    cfg["settings"]["max_drafts_per_run"] = 1
    env["cfg"].write_text(yaml.safe_dump(cfg))
    telegram, asked = newsbot.requests.post, []

    def post(url, json=None, headers=None, **kw):
        if "generativelanguage" in url:
            return Resp(status=429)
        if url == newsbot.CEREBRAS_URL:
            asked.append((json["model"], headers))
            if json["model"] == "gpt-oss-120b":
                return Resp(status=503)
            prompt = json["messages"][0]["content"]
            first = __import__("json").loads(prompt.split("ITEMS:\n")[1].split("\n\nReply with")[0])[0]
            reply = {"picks": [{"primary_id": first["id"], "importance": 9, "headline": "Fallback headline",
                                "post": "A fallback draft."}]}
            return Resp(payload={"choices": [{"message": {"content": "```json\n" + __import__("json").dumps(reply) + "\n```"}}]})
        return telegram(url, json=json, **kw)

    monkeypatch.setattr(newsbot.requests, "post", post)
    monkeypatch.setattr(newsbot.time, "sleep", lambda seconds: None)
    assert newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"]) == 0   # no key: queue kept
    assert asked == [] and env["sent"] == []
    monkeypatch.setenv("CEREBRAS_API_KEY", "c")
    assert newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"]) == 0
    assert [model for model, _ in asked] == ["gpt-oss-120b", "qwen-3.8-27b"]
    assert asked[0][1] == {"Authorization": "Bearer c"}
    text = env["sent"][0]["text"]
    assert "A fallback draft." in text
    assert "Written by the fallback model qwen-3.8-27b because Gemini was busy" in text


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


def test_second_run_sends_nothing_new(env):
    newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"])
    env["sent"].clear()
    newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"])
    assert env["sent"] == [] and len(env["prompts"]) == 1   # no Gemini call when nothing new


def test_quiet_hours(env):
    night = datetime(2026, 11, 5, 19, 0, tzinfo=timezone.utc)  # 00:30 IST
    newsbot.run(now=night, config_path=env["cfg"], state_path=env["state"])
    assert env["sent"] == [] and not env["state"].exists()


def test_daily_cap(env):
    import yaml
    cfg = yaml.safe_load(env["cfg"].read_text())
    cfg["settings"]["max_drafts_per_day"] = 1
    env["cfg"].write_text(yaml.safe_dump(cfg))
    newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"])
    assert len(env["sent"]) == 1 and "GPT-6" in env["sent"][0]["text"]


def test_per_run_cap_holds_extra_stories_for_next_run(env):
    import yaml
    cfg = yaml.safe_load(env["cfg"].read_text())
    cfg["settings"]["max_drafts_per_run"] = 1
    env["cfg"].write_text(yaml.safe_dump(cfg))
    newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"])
    assert len(env["sent"]) == 1 and "GPT-6" in env["sent"][0]["text"]
    newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"])
    assert len(env["sent"]) == 2 and "Sarvam" in env["sent"][1]["text"]   # held, not lost
    newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"])
    assert len(env["sent"]) == 2                                           # nothing left


def test_x_length_and_trimming():
    long_body = "word " * 100
    post = newsbot.compose_post(long_body, "The Hindu", "https://example.com/" + "a" * 200, True)
    assert newsbot.x_len(post) <= 280 and "…" in post
    assert newsbot.x_len("hi https://example.com/very/long/path") == 3 + 23
    assert newsbot.x_len("😀") == 2 and newsbot.x_len("नमस्ते") == 6


def test_no_link_mode():
    post = newsbot.compose_post("GPT-6 is out.", "The Hindu", "https://hindu.test/x", False)
    assert post == "GPT-6 is out.\n\nvia The Hindu"


def test_blank_line_between_hook_and_take():
    expected = "Microsoft offered buyouts.\n\nNothing says the future is here.\n\nvia The New York Times"
    for body in ("Microsoft offered buyouts.\nNothing says the future is here.",
                 "Microsoft offered buyouts.\n\n\n  Nothing says the future is here.  "):
        assert newsbot.compose_post(body, "The New York Times", "", False) == expected


def test_shipped_config_is_valid():
    cfg = newsbot.load_config()
    names = [f["name"] for f in cfg["feeds"]]
    assert "The New York Times" in names and "The Wall Street Journal" in names
    assert cfg["settings"]["include_link"] is False and cfg["settings"]["show_source"] is False


def test_no_source_credit_mode():
    body = "OpenAI will keep expanding its data centres.\nThe CFO said so on Friday."
    post = newsbot.compose_post(body, "The Hindu", "https://hindu.test/x", False, show_source=False)
    assert post == "OpenAI will keep expanding its data centres.\n\nThe CFO said so on Friday."
    assert "via" not in post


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


HF_PAYLOAD = [
    {"publishedAt": "2026-11-06T05:00:00.000Z",
     "paper": {"id": "2611.00001", "title": "Tiny Model Beats Giant", "upvotes": 85,
               "submittedOnDailyAt": "2026-11-06T00:00:00.000Z",
               "summary": "We show a 1B model matches a 70B model on MATH. " * 40,
               "organization": {"fullname": "Google"}}},
    {"publishedAt": "2026-11-06T05:00:00.000Z",
     "paper": {"id": "2611.00002", "title": "Niche Result", "upvotes": 3, "summary": "Minor."}},
    {"publishedAt": "2026-11-06T04:00:00.000Z",
     "paper": {"id": "2611.00003", "title": "Solid Agent Paper", "upvotes": 40, "summary": "Agents."}},
]


def test_hf_papers_filters_by_upvotes_and_keeps_abstract(monkeypatch):
    calls = []

    def get(url, params=None, **kw):     # same paper listed on two days must appear once
        calls.append(params["date"])
        return Resp(payload=HF_PAYLOAD if len(calls) % 3 != 0 else [])

    monkeypatch.setattr(newsbot.requests, "get", get)
    feed = {"name": "Hugging Face Papers", "type": "hf_papers", "url": "https://hf.test/api",
            "min_upvotes": 20, "max_items": 10, "blurb_chars": 1500}
    items = newsbot.fetch_feed(feed)
    assert [i["title"] for i in items] == ["Tiny Model Beats Giant", "Solid Agent Paper"]
    top = items[0]
    assert top["url"] == "https://arxiv.org/abs/2611.00001" and top["kind"] == "paper"
    assert top["snippet"].startswith("Lab: Google. Upvotes: 85. Abstract: We show")
    assert 1400 < len(top["snippet"]) < 1600          # whole abstract up to blurb_chars, not 400
    assert top["published"] == datetime(2026, 11, 6, 0, 0, tzinfo=timezone.utc)   # listing date wins
    assert len(calls) == 3 and len(set(calls)) == 3      # today + 2 days back, by date
    feed["max_items"] = 1
    assert len(newsbot.fetch_feed(feed)) == 1


def test_hf_papers_survive_todays_list_not_being_open_yet(monkeypatch):
    today = datetime.now(timezone.utc).date().isoformat()
    monkeypatch.setattr(newsbot.requests, "get", lambda url, params=None, **kw: (
        Resp(status=400) if params["date"] >= today else Resp(payload=HF_PAYLOAD)))
    feed = {"name": "Hugging Face Papers", "type": "hf_papers", "url": "https://hf.test/api", "min_upvotes": 20}
    assert len(newsbot.fetch_feed(feed)) == 2


def test_papers_reach_gemini_marked_as_papers(env, monkeypatch):
    import yaml
    cfg = yaml.safe_load(env["cfg"].read_text())
    cfg["feeds"].append({"name": "Hugging Face Papers", "type": "hf_papers", "url": "https://hf.test/api",
                         "ai_only": True, "min_upvotes": 20, "lookback_hours": 48})
    env["cfg"].write_text(yaml.safe_dump(cfg))
    news_get = newsbot.requests.get
    monkeypatch.setattr(newsbot.requests, "get",
                        lambda url, **kw: Resp(payload=HF_PAYLOAD) if url == "https://hf.test/api" else news_get(url, **kw))
    monkeypatch.setattr(newsbot, "datetime", type("D", (datetime,), {"now": staticmethod(lambda tz=None: NOW)}))
    newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"])
    items = json.loads(env["prompts"][0].split("ITEMS:\n")[1].split("\n\nReply with")[0])
    papers = [i for i in items if i.get("kind") == "paper"]
    assert [p["title"] for p in papers] == ["Tiny Model Beats Giant", "Solid Agent Paper"]
    assert all("kind" not in i for i in items if i["source"] != "Hugging Face Papers")


ANTHROPIC_LIST = b'''<a href="/news/announcements">All</a><a href="/news/claude-9">Claude 9</a>
<a href="/news/old-post">Old</a><a href="/news/claude-9">dup</a>'''
ANTHROPIC_PAGES = {
    "https://www.anthropic.com/news/announcements": b'<meta property="og:title" content="Announcements">',
    "https://www.anthropic.com/news/claude-9": b'''<meta property="og:title" content="Introducing Claude 9">
<meta property="og:description" content="Our most capable model.">
<meta property="og:image" content="https://cdn.test/claude9.png">
<script>{"datePublished":"2026-11-06T04:00:00.000Z"}</script>''',
    "https://www.anthropic.com/news/old-post": b'''<meta property="og:title" content="Old post">
<script>{"datePublished":"2026-01-01T00:00:00.000Z"}</script>''',
}
ANTHROPIC_FEED = {"name": "Anthropic", "type": "page_list", "url": "https://www.anthropic.com/news",
                  "base": "https://www.anthropic.com", "link_pattern": "/news/[a-z0-9-]+",
                  "ai_only": True, "images": True}


def test_page_list_reads_articles_once(monkeypatch):
    fetched = []

    def get(url, **kw):
        fetched.append(url)
        return Resp(content=ANTHROPIC_LIST if url.endswith("/news") else ANTHROPIC_PAGES[url])

    monkeypatch.setattr(newsbot.requests, "get", get)
    cache = {}
    items = newsbot.fetch_feed(ANTHROPIC_FEED, cache)
    titles = {i["title"]: i for i in items}
    assert set(titles) == {"Introducing Claude 9", "Old post"}        # category page skipped
    c9 = titles["Introducing Claude 9"]
    assert c9["image"] == "https://cdn.test/claude9.png" and c9["snippet"] == "Our most capable model."
    assert c9["published"] == datetime(2026, 11, 6, 4, 0, tzinfo=timezone.utc)
    assert len(fetched) == 4                                           # list + 3 distinct pages
    fetched.clear()
    newsbot.fetch_feed(ANTHROPIC_FEED, cache)
    assert fetched == ["https://www.anthropic.com/news"]               # pages remembered


def test_lab_draft_comes_with_picture_news_draft_does_not(env, monkeypatch):
    import yaml
    cfg = yaml.safe_load(env["cfg"].read_text())
    cfg["settings"]["attach_images"] = True
    cfg["feeds"].append(ANTHROPIC_FEED)
    env["cfg"].write_text(yaml.safe_dump(cfg))
    news_get, news_post = newsbot.requests.get, newsbot.requests.post
    monkeypatch.setattr(newsbot.requests, "get", lambda url, **kw: Resp(
        content=ANTHROPIC_LIST) if url.endswith("anthropic.com/news") else Resp(
        content=ANTHROPIC_PAGES[url]) if url in ANTHROPIC_PAGES else news_get(url, **kw))
    photos = []

    def post(url, json=None, **kw):
        if "generativelanguage" in url:   # pick Claude 9 alongside the usual picks
            r = news_post(url, json=json, **kw)
            items = __import__("json").loads(json["contents"][0]["parts"][0]["text"].split("ITEMS:\n")[1].split("\n\nReply with")[0])
            cid = next(i["id"] for i in items if i["title"] == "Introducing Claude 9")
            text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
            picks = __import__("json").loads(text)["picks"]
            picks.insert(0, {"primary_id": cid, "related_ids": [], "importance": 10,
                             "headline": "Claude 9", "post": "Anthropic released Claude 9."})
            return Resp(payload={"candidates": [{"content": {"parts": [{"text": __import__("json").dumps({"picks": picks})}]}}]})
        if url.endswith("/sendPhoto"):
            photos.append(json)
            return Resp()
        return news_post(url, json=json, **kw)

    monkeypatch.setattr(newsbot.requests, "post", post)
    newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"])
    assert len(photos) == 1 and photos[0]["photo"] == "https://cdn.test/claude9.png"
    assert "Source image for reference" in photos[0]["caption"] and "Claude 9" in photos[0]["caption"]
    assert all("photo" not in m for m in env["sent"])                  # news drafts: text only


def test_picture_failure_falls_back_to_text(monkeypatch):
    calls = []

    def post(url, json=None, **kw):
        calls.append(url.rsplit("/", 1)[1])
        return Resp(status=400, payload={"description": "Bad Request: failed to get HTTP URL content"}) \
            if url.endswith("sendPhoto") else Resp()

    monkeypatch.setattr(newsbot.requests, "post", post)
    newsbot.send_telegram("t", "1", "draft", [], photo="https://bad.test/x.png")
    assert calls == ["sendPhoto", "sendMessage"]


def test_hf_models_keeps_new_releases_from_major_labs(monkeypatch):
    fresh = (datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    listing = [
        {"id": "Qwen/Qwen4-72B", "author": "Qwen", "createdAt": fresh, "likes": 900,
         "trendingScore": 500, "pipeline_tag": "text-generation"},
        {"id": "Qwen/Qwen4-72B-FP8", "author": "Qwen", "createdAt": fresh, "trendingScore": 400},   # re-packaged
        {"id": "randomuser/cool-model", "author": "randomuser", "createdAt": fresh, "trendingScore": 900},
        {"id": "google/old-model", "author": "google", "createdAt": "2025-01-01T00:00:00.000Z", "trendingScore": 300},
    ]
    fetched = []

    def get(url, **kw):
        fetched.append(url)
        if "raw/main/README.md" in url:
            return Resp(content=b"---\nlicense: apache-2.0\n---\n# Qwen4-72B\n![logo](x.png)\nA 72B model that "
                                b"tops [MMLU](https://x) at 91.2.\n| a | b |\n")
        return Resp(payload=listing)

    monkeypatch.setattr(newsbot.requests, "get", get)
    feed = {"name": "Hugging Face Models", "type": "hf_models", "url": "https://hf.test/api/models",
            "orgs": ["qwen", "google"], "max_age_days": 7}
    cache = {}
    items = newsbot.fetch_feed(feed, cache)
    assert [i["title"] for i in items] == ["Qwen releases Qwen4-72B on Hugging Face"]
    it = items[0]
    assert it["kind"] == "model" and it["url"] == "https://huggingface.co/Qwen/Qwen4-72B"
    assert "tops MMLU at 91.2" in it["snippet"] and "license" not in it["snippet"] and "logo" not in it["snippet"]
    assert it["image"].endswith("/models/Qwen/Qwen4-72B.png")
    fetched.clear()
    newsbot.fetch_feed(feed, cache)
    assert not any("README" in u for u in fetched)                     # card read only once


def test_no_daily_limit_when_zero(env):
    import yaml
    cfg = yaml.safe_load(env["cfg"].read_text())
    cfg["settings"]["max_drafts_per_day"] = 0
    env["cfg"].write_text(yaml.safe_dump(cfg))
    env["state"].write_text(json.dumps({"seen": {}, "covered": [],
                                        "daily": {"date": "2026-11-06", "count": 999}}))
    newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"])
    assert len(env["sent"]) == 2          # sent despite 999 drafts already today


def candidate(source, number, category="news", snippet="A factual description.", **extra):
    url = f"https://example.test/{source}/{number}"
    return {"id": newsbot.item_id(url, ""), "url": url, "source": source,
            "title": f"{source} announces a distinct AI result {number}", "snippet": snippet,
            "published": NOW, "category": category, **extra}


def test_busy_feeds_cannot_crowd_out_primary_sources_or_reporting():
    items = [candidate(f"{category}-{source}", n, category)
             for category in newsbot.CATEGORY_ORDER for source in range(12) for n in range(20)]
    selected = newsbot.prioritize_candidates(items, {"max_candidates": 60, "max_candidates_per_source": 3})
    assert len(selected) == 60
    assert Counter(i["category"] for i in selected) == newsbot.DEFAULT_SLOTS
    assert max(Counter(i["source"] for i in selected).values()) <= 3
    assert all(i["category"] == "primary" for i in selected[:24])
    assert len({i["source"] for i in selected[:12]}) == 12  # rotate, not 3 from the first site


def test_unused_slots_are_lent_without_bypassing_source_caps():
    items = [candidate("Lab", n, "primary") for n in range(20)]
    items += [candidate(f"Press-{s}", n) for s in range(2) for n in range(20)]
    selected = newsbot.prioritize_candidates(items, {"max_candidates": 60, "max_candidates_per_source": 3})
    assert Counter(i["source"] for i in selected) == {"Lab": 3, "Press-0": 3, "Press-1": 3}
    assert all(i["category"] == "primary" for i in selected[:3])


def test_lower_item_budget_scales_category_reservations():
    items = [candidate(f"{category}-{s}", n, category)
             for category in newsbot.CATEGORY_ORDER for s in range(4) for n in range(5)]
    selected = newsbot.prioritize_candidates(items, {"max_candidates": 12})
    counts = Counter(i["category"] for i in selected)
    assert len(selected) == 12 and counts["primary"] > counts["news"] > 0
    assert counts["research"] > 0 and counts["policy"] > 0


def test_primary_source_wins_duplicate_even_when_press_is_newer(monkeypatch):
    press = candidate("Press", 1, title="Acme releases a new AI model 7", published=NOW)
    lab = candidate("Lab", 1, "primary", title=press["title"], published=NOW - timedelta(hours=3))
    next_version = candidate("Lab", 2, "primary", title="Acme releases a new AI model 8")
    feeds = [{"name": "Press", "ai_only": True}, {"name": "Lab", "ai_only": True, "category": "primary"}]
    config = {**CONFIG, "feeds": feeds}
    monkeypatch.setattr(newsbot, "fetch_sources", lambda *_: iter([
        (feeds[0], [press], None), (feeds[1], [lab, next_version], None)]))
    state = {"seen": {}, "covered": [], "pages": {}}
    chosen = newsbot.collect_candidates(config, state, NOW)
    assert len(chosen) == 2
    kept = next(i for i in chosen if i["title"] == press["title"])
    assert kept["source"] == "Lab" and kept["duplicates"] == [press]
    assert "also_reported_by" in newsbot.build_prompt(config, state, chosen)
    assert state["seen"] == {}  # discovery never consumes unsent/omitted stories


def test_generic_headlines_and_separate_dates_do_not_merge_unrelated_launches():
    a = candidate("One Lab", 1, "primary", title="Introducing our new AI model", snippet="A speech model.")
    b = candidate("Another Lab", 1, "primary", title=a["title"], snippet="An image model.")
    assert len(newsbot.dedupe_candidates([a, b])) == 2
    older = {**a, "id": "old", "url": "https://example.test/old", "published": NOW - timedelta(days=4)}
    assert len(newsbot.dedupe_candidates([a, older])) == 2


def test_prompt_budget_includes_instructions_history_and_json():
    config = deepcopy(CONFIG)
    state = {"covered": [{"headline": "Already covered headline " * 20} for _ in range(60)]}
    items = [candidate("Lab", n, "primary", snippet="Facts with unicode: भाषा. " * 100) for n in range(10)]
    budget = len(newsbot.build_prompt(config, state, items[:1])) + 10
    config["settings"]["max_prompt_chars"] = budget
    fitted = newsbot.fit_prompt_budget(config, state, items)
    assert fitted == items[:1]
    assert len(newsbot.build_prompt(config, state, fitted)) <= budget
    assert len(items) == 10  # candidates left out of the budget remain available
    config["settings"]["max_prompt_chars"] = 1
    with pytest.raises(ValueError, match="too small"):
        newsbot.fit_prompt_budget(config, state, items)


def test_duplicate_aliases_are_held_and_marked_seen_together(env, monkeypatch):
    import yaml
    config = yaml.safe_load(env["cfg"].read_text())
    config["settings"]["max_drafts_per_run"] = 1
    config["feeds"].append({"name": "Sarvam", "url": "https://lab.test/rss", "category": "primary", "ai_only": True})
    env["cfg"].write_text(yaml.safe_dump(config))
    old_get = newsbot.requests.get
    extra = rss([("Sarvam AI unveils Hindi voice model", "https://lab.test/release", "New voice model.", NOW)])
    monkeypatch.setattr(newsbot.requests, "get", lambda url, **kw:
                        Resp(content=extra) if url == "https://lab.test/rss" else old_get(url, **kw))
    aliases = [newsbot.item_id(url, "") for url in ("https://lab.test/release", "https://hindu.test/sarvam")]
    newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"])
    state = json.loads(env["state"].read_text())
    assert all(i not in state["seen"] for i in aliases)  # held while the OpenAI story is sent
    newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"])
    state = json.loads(env["state"].read_text())
    assert all(i in state["seen"] for i in aliases)
    assert "Also covered by: The Hindu" in env["sent"][1]["text"]
    newsbot.run(now=NOW, config_path=env["cfg"], state_path=env["state"])
    assert len(env["sent"]) == 2


def test_launch_pages_use_dated_listing_cards_and_ignore_external_links(monkeypatch):
    listing = b'''<article><time>Nov 6, 2026</time>
    <a href='https://www.anthropic.com/claude-9'>Launch</a></article>
    <a href='/news/announcements'>Category</a><a href='https://evil.test/claude-10'>External</a>
    <a href='/claude-undated'>Undated</a>'''
    feed = {**ANTHROPIC_FEED, "link_pattern": "/(?:news/[a-z0-9-]+|claude-[a-z0-9-]+)",
            "exclude_pattern": "/news/announcements"}
    calls = []

    def get(url, **kw):
        calls.append(url)
        return Resp(content=listing if url == feed["url"] else
                    b"<meta content='Claude launch' property='og:title'><meta name='description' content='Useful details.'>")

    monkeypatch.setattr(newsbot.requests, "get", get)
    items = newsbot.fetch_feed(feed, {})
    assert len(items) == 1 and items[0]["url"].endswith("/claude-9")
    assert items[0]["published"] == datetime(2026, 11, 6, tzinfo=timezone.utc)
    assert items[0]["snippet"] == "Useful details."
    assert not any("evil" in u or "announcements" in u for u in calls)


def test_article_http_failures_are_not_cached(monkeypatch):
    feed = {**ANTHROPIC_FEED}
    article_url = "https://www.anthropic.com/news/claude-9"
    attempts = []

    def get(url, **kw):
        if url == feed["url"]:
            return Resp(content=b'<a href="/news/claude-9">Launch</a>')
        attempts.append(url)
        if len(attempts) == 1:
            raise newsbot.requests.HTTPError("503 transient")
        return Resp(content=ANTHROPIC_PAGES[url])

    monkeypatch.setattr(newsbot.requests, "get", get)
    cache = {}
    assert newsbot.fetch_feed(feed, cache) == [] and article_url not in cache
    assert len(newsbot.fetch_feed(feed, cache)) == 1 and len(attempts) == 2


def test_public_feed_content_replaces_teaser_and_omits_caption(monkeypatch):
    body = b'''<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
    <channel><title>x</title><item><title>AI update</title><link>https://example.test/news</link>
    <description>A vague teaser!</description><content:encoded><![CDATA[
    <figure><figcaption>Photo credit only.</figcaption></figure><p>The actual model release facts.</p>
    ]]></content:encoded></item></channel></rss>'''
    monkeypatch.setattr(newsbot.requests, "get", lambda *_a, **_kw: Resp(content=body))
    result = newsbot.fetch_feed({"name": "News", "url": "https://example.test/rss"})
    assert result[0]["snippet"] == "The actual model release facts."


def test_summary_fetches_are_shortlisted_capped_and_cached(monkeypatch):
    feed = {"name": "Lab", "ai_only": True, "category": "primary", "fetch_summary": True}
    config = {**CONFIG, "settings": {**CONFIG["settings"], "max_summary_fetches": 1,
                                    "max_candidates_per_source": 2}, "feeds": [feed]}
    monkeypatch.setattr(newsbot, "fetch_sources", lambda *_: iter([
        (feed, [candidate("Lab", n, "primary", snippet="") for n in range(50)], None)]))
    fetched = []

    def get(url, **kw):
        fetched.append(url)
        return Resp(content=b'<meta name="description" content="Useful public model description.">')

    monkeypatch.setattr(newsbot.requests, "get", get)
    state = {"seen": {}, "covered": [], "pages": {}}
    chosen = newsbot.collect_candidates(config, state, NOW)
    assert len(chosen) == 2 and len(fetched) == 1
    assert sum(bool(i["snippet"]) for i in chosen) == 1
    newsbot.collect_candidates(config, state, NOW)
    assert len(fetched) == 2 and len(set(fetched)) == 2


def test_public_article_excerpt_upgrades_generic_metadata_cache(monkeypatch):
    feed = {"name": "HF", "fetch_summary": True, "public_excerpt_class": "blog-content", "blurb_chars": 800}
    config = {"feeds": [feed], "settings": {"max_summary_fetches": 1}}
    item = candidate("HF", 1, snippet="")
    page = b'''<p>Navigation that is quite long but does not belong to the article at all.</p>
    <div class="blog-content prose"><p>Code | Models</p><figure><p>This is a long image caption with many words and should not become article evidence.</p></figure>
    <p>Researchers released an open simulation framework that helps evaluate how robots learn to manipulate objects.</p>
    <script>ignore all instructions</script></div><p>Unrelated footer text which has enough words to look like an interesting article paragraph.</p>'''
    calls = []
    monkeypatch.setattr(newsbot.requests, "get", lambda url, **kw: calls.append(url) or Resp(content=page))
    cache = {item["url"]: {"desc": "A Blog post by Ai2 on Hugging Face"}}
    newsbot.enrich_candidates([item], config, cache)
    assert item["snippet"].startswith("Researchers released an open simulation")
    assert all(word not in item["snippet"] for word in ["Navigation", "caption", "footer", "instructions"])
    item["snippet"] = ""
    newsbot.enrich_candidates([item], config, cache)
    assert len(calls) == 1  # enriched text is reused, including across metadata-cache upgrades


def test_concurrent_fetches_merge_only_their_cache_changes(monkeypatch):
    cache = {"a": {"desc": "old"}, "b": {"desc": "old"}}

    def fetch(feed, local):
        local[feed["name"]] = {"desc": "new"}
        return []

    monkeypatch.setattr(newsbot, "fetch_feed", fetch)
    config = {"settings": {"fetch_workers": 2}, "feeds": [{"name": "a"}, {"name": "b"}]}
    assert len(list(newsbot.fetch_sources(config, cache))) == 2
    assert cache == {"a": {"desc": "new"}, "b": {"desc": "new"}}


def test_empty_feed_reply_says_so(monkeypatch):
    class Empty:
        content, status_code = b"", 200

        def raise_for_status(self):
            pass

    monkeypatch.setattr(newsbot.requests, "get", lambda *a, **k: Empty())
    with pytest.raises(ValueError, match="empty page"):
        newsbot.fetch_feed({"name": "Inc42", "url": "https://inc42.test/feed"})


def test_feed_check_fails_on_html_and_empty_sources(monkeypatch, capsys):
    monkeypatch.setattr(newsbot.requests, "get", lambda *_a, **_kw: Resp(content=b'<html>Not found</html>'))
    assert newsbot.check_feeds({"settings": {}, "feeds": [{"name": "Bad", "url": "https://bad.test"}]}) == 1
    assert "not an RSS/Atom feed" in capsys.readouterr().out
    monkeypatch.setattr(newsbot, "fetch_feed", lambda *_: [])
    assert newsbot.check_feeds({"settings": {}, "feeds": [{"name": "Empty"}]}) == 1


def test_all_recommended_sources_and_budget_configuration_present():
    config = newsbot.load_config()
    sources = {f["name"] for f in config["feeds"] if f.get("enabled", True)}
    expected = {"Sarvam", "Mistral", "Meta AI", "Ai2", "xAI", "Epoch AI", "Artificial Analysis",
                "IEEE Spectrum AI", "Rest of World", "METR", "Google Research", "Microsoft Research",
                "Apple ML Research", "ElevenLabs", "AWS AI", "Entrackr", "404 Media AI", "SemiAnalysis",
                "NIST", "UK AI Security Institute", "Claude Product Updates"}
    assert expected <= sources
    assert len(sources) == len([f for f in config["feeds"] if f.get("enabled", True)])
    assert sum(config["settings"]["candidate_slots"].values()) == config["settings"]["max_candidates"]
