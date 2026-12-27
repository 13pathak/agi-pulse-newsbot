"""Offline checks for detail packs: article reading, number checks, queue and rendering."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import article_details as ad
import newsbot as nb

NOW = datetime(2026, 11, 10, 6, 0, tzinfo=timezone.utc)  # 11:30 IST, outside quiet hours
SETTINGS = {"quiet_hours_ist": ["23:00", "06:30"], "details_max_per_day": 2, "details_min_importance": 7}

PAGE = """<html><head><title>Fallback title</title>
<meta property="og:title" content="Model 5.2 launch"><meta property="og:image" content="https://x.test/hero.jpg">
</head><body>
<nav><p>Navigation text that must not be read because it is in the nav bar.</p></nav>
<a href="/other"><img src="/img/other-story.png" alt="Another story"></a>
<article>
 <header><img src="/img/site-logo.png" alt="logo"></header>
 <h2>Pricing<span>and</span><span>speed</span></h2>
 <p>The model costs $8 per million input tokens and is up to 30% faster than before, the company says. """ + "Filler sentence for length. " * 30 + """</p>
 <table><tr><th>Bench</th><th>New</th></tr><tr><td><span>Coding</span><span>v2</span></td><td>69.9%</td></tr></table>
 <figure><img src="/img/chart.png?w=640" srcset="/img/chart.png?w=640 640w, /img/chart.png?w=1920 1920w" alt="Scores">
  <figcaption>Benchmark scores by model</figcaption></figure>
 <img src="/img/avatar-jane.png" alt="Jane"><img src="/img/tiny.png" width="40" alt="dot">
 <img src="data:image/png;base64,AAAA" alt="inline"><img src="/img/diagram.svg" alt="vector">
</article>
<footer><p>Footer text.</p><img src="/img/footer-art.png"></footer></body></html>"""


def test_article_text_prefers_body_and_keeps_tables():
    text = ad.ArticleHTML(PAGE).text()
    assert "## Pricing and speed" in text
    assert "$8 per million input tokens" in text
    assert "Bench | New" in text and "Coding v2 | 69.9%" in text
    assert "Navigation text" not in text and "Footer text" not in text


def test_candidate_images_keep_only_in_article_pictures():
    parsed = ad.ArticleHTML(PAGE)
    images = ad.candidate_images(parsed.images, "https://x.test/news/launch")
    assert [i["url"] for i in images] == ["https://x.test/img/chart.png?w=1920"]
    assert images[0]["caption"] == "Benchmark scores by model" and images[0]["alt"] == "Scores"


def test_image_key_merges_cdn_sizes():
    a = "https://x.test/_next/image?url=%2Fa.png&w=640"
    b = "https://x.test/_next/image?url=%2Fa.png&w=1920"
    assert ad.image_key(a) == ad.image_key(b) == "/a.png"
    assert ad.image_key("https://x.test/a.png?w=1") == "https://x.test/a.png"


@pytest.mark.parametrize("post,missing", [
    ("Costs $8 per million tokens and is 30% faster.", []),
    ("Scores 69.9% on coding.", []),
    ("Scores 71.2% on coding.", ["71.2"]),
    ("Used by 1,200 firms.", []),
    ("Now 9 times cheaper.", ["9"]),          # "9" only appears inside 69.9 in the source
    ("No figures at all.", []),
])
def test_unsupported_numbers(post, missing):
    source = "It costs $8 per million tokens, is 30% faster, scores 69.9% and has 1200 customers."
    assert ad.unsupported_numbers(post, source) == missing


@pytest.mark.parametrize("post,missing", [
    ("Data on 860,000 people may have leaked.", []),
    ("Data on 860K people may have leaked.", []),
    ("Data on 0.86 million people may have leaked.", []),
    ("It raised 105 million yuan.", []),
    ("It plans to spend $1.2 trillion.", []),
    ("Data on 860 million people may have leaked.", ["860"]),    # the right digits, the wrong unit
    ("Data on 870,000 people may have leaked.", ["870000"]),
    ("Data on 8,600,000 people may have leaked.", ["8600000"]),
    ("Version 5.6.1 is out.", ["5.6.1"]),
])
def test_chinese_units_keep_their_value(post, missing):
    source = "约86万人个人信息疑似泄露。公司融资1.05亿元，计划投入1.2万亿美元。"
    assert ad.unsupported_numbers(post, source) == missing


def article():
    return {"url": "https://x.test/news/launch", "title": "Model 5.2 launch", "desc": "",
            "preview": "https://x.test/hero.jpg",
            "text": "It costs $8 per million tokens, is 30% faster and scores 69.9% on Coding v2."}


def images():
    return [{"id": "i1", "url": "https://x.test/hero.png", "alt": "", "caption": "", "mime": "image/png", "data": b"h"},
            {"id": "i2", "url": "https://x.test/chart.png", "alt": "Scores", "caption": "", "mime": "image/png", "data": b"c"}]


def raw():
    return {"details": [{"text": "Costs $8 per million input tokens", "image": None},
                        {"text": "Tops rivals on agentic coding", "image": "i2"}, "junk"],
            "posts": [{"kind": "fact", "text": "The model costs $8 per million tokens.", "image": None},
                      {"kind": "take", "text": "I think 30% faster matters more than the score.", "image": "i1"},
                      {"kind": "fact", "text": "It scores 88.1% on the hardest test.", "image": "i2", "from_chart": True},
                      {"kind": "fact", "text": "It beats rivals by 12 points.", "image": None},
                      {"kind": "fact", "text": "x" * 281, "image": None}],
            "images": [{"id": "i1", "kind": "decorative", "caption": "abstract art"},
                       {"id": "i2", "kind": "chart", "caption": "Benchmark scores"},
                       {"id": "i9", "kind": "chart", "caption": "not attached"}],
            "check": "Benchmark conditions"}


def test_validate_drops_invented_numbers_and_decorative_pictures():
    pack = ad.validate(raw(), article(), images())
    assert [i["id"] for i in pack["album"]] == ["i2"]
    assert pack["details"] == [{"text": "Costs $8 per million input tokens", "picture": None, "unverified": False, "copied": 0},
                               {"text": "Tops rivals on agentic coding", "picture": 1, "unverified": False, "copied": 0}]
    assert [p["text"] for p in pack["posts"]] == ["The model costs $8 per million tokens.",
                                                  "I think 30% faster matters more than the score.",
                                                  "It scores 88.1% on the hardest test."]
    assert pack["posts"][1]["picture"] is None            # decorative picture is not offered
    assert pack["posts"][2] == {"text": "It scores 88.1% on the hardest test.",
                                "picture": 1, "verify_chart": True}
    assert pack["dropped"] == 1                           # "12 points" is in neither text nor chart


def test_validate_requires_a_usable_draft():
    with pytest.raises(ad.DetailsError):
        ad.validate({"posts": [{"text": "Up 55% overall."}]}, article(), [])


def pack():
    result = ad.validate(raw(), article(), images())
    result.update(url="https://x.test/news/launch", title="Model <5.2> launch", source="Example Lab",
                  preview="https://x.test/hero.jpg")
    return result


def test_render_labels_chart_numbers_and_builds_buttons():
    text, keyboard = ad.render(pack())
    assert "Model &lt;5.2&gt; launch" in text and "Example Lab" in text
    assert "goes with picture 1" in text and "number read from a chart, verify" in text
    assert "1 draft(s) removed" in text and "Chart: Example Lab" in text
    assert len(text) <= ad.TELEGRAM_LIMIT
    assert [[b["text"] for b in row] for row in keyboard] == [
        ["✅ Post A on X", "✅ Post B on X"],                 # one button per listed detail
        ["✅ Post 1 on X", "✅ Post 2 on X"], ["✅ Post 3 on X"], ["📖 Read article"]]
    assert "A. Costs $8 per million input tokens" in text
    assert keyboard[0][0]["url"] == "https://x.com/intent/tweet?text=Costs%20%248%20per%20million%20input%20tokens"
    assert keyboard[1][0]["url"].startswith("https://x.com/intent/tweet?text=The%20model")


def pick(importance=8, category="primary", related=()):
    item = {"id": "a", "url": "https://lab.test/news/x", "source": "Lab", "category": category}
    return {"item": item, "related": list(related), "importance": importance}


def test_newsbot_queues_only_important_official_stories():
    state = {}
    nb.queue_details(state, pick(), SETTINGS, NOW)
    nb.queue_details(state, pick(importance=6), SETTINGS, NOW)
    nb.queue_details(state, pick(category="news"), SETTINGS, NOW)
    nb.queue_details(state, pick(), {}, NOW)  # setting absent: feature off
    official = {"id": "b", "url": "https://lab.test/official", "source": "Lab", "category": "primary"}
    nb.queue_details(state, pick(category="news", related=[official]), SETTINGS, NOW)
    assert [e["url"] for e in state["details_queue"]] == ["https://lab.test/news/x", "https://lab.test/official"]
    assert {e["kind"] for e in state["details_queue"]} == {"pack"}

    state, everything = {}, {**SETTINGS, "takes_for_all_stories": True}
    story = pick(importance=7, category="news")
    story["item"].update(title="Chip maker posts loss", snippet="A long summary. " * 200)
    nb.queue_details(state, story, everything, NOW)
    nb.queue_details(state, pick(importance=6), everything, NOW)   # official but below the pack threshold
    nb.queue_details(state, pick(importance=9), everything, NOW)
    assert [e["kind"] for e in state["details_queue"]] == ["takes", "takes", "pack"]
    assert state["details_queue"][0]["title"] == "Chip maker posts loss"
    assert len(state["details_queue"][0]["summary"]) <= 1501


def entry(url, hours_ago=0):
    return {"url": url, "source": "Lab", "queued_at": (NOW - timedelta(hours=hours_ago)).isoformat()}


def test_process_queue_sends_once_and_respects_limits():
    sent = []
    state = {"details_queue": [entry("https://a.test/1"), entry("https://a.test/old", 13),
                               entry("https://a.test/2"), entry("https://a.test/3")],
             "details_done": {"stale": (NOW - timedelta(days=20)).isoformat()}}
    build = lambda item, key, settings, light: {"url": item["url"], "light": light}
    send = lambda t, c, p: sent.append((p["url"], p["light"]))
    count = ad.process_queue(state, SETTINGS, NOW, "t", "c", "k", build, send)
    assert count == 2 and sent == [("https://a.test/1", False), ("https://a.test/2", False)]
    assert [e["url"] for e in state["details_queue"]] == ["https://a.test/3"]   # two per run
    assert "stale" not in state["details_done"] and state["details_daily"]["count"] == 2
    state["details_queue"].append(entry("https://a.test/1"))                  # already done: dropped silently
    assert ad.process_queue(state, SETTINGS, NOW, "t", "c", "k", build, send) == 1
    assert sent[-1] == ("https://a.test/3", True)          # pack limit of 2 reached: lighter takes instead
    assert state["details_queue"] == [] and state["details_daily"] == {
        "date": "2026-11-10", "count": 2, "takes": 1}


def test_takes_entries_are_light_and_capped():
    sent = []
    state = {"details_queue": [{**entry(f"https://a.test/{n}"), "kind": "takes"} for n in range(3)]}
    settings = {**SETTINGS, "takes_max_per_day": 1}
    build = lambda item, key, s, light: {"url": item["url"], "light": light}
    assert ad.process_queue(state, settings, NOW, "t", "c", "k", build, lambda t, c, p: sent.append(p)) == 1
    assert sent == [{"url": "https://a.test/0", "light": True}] and len(state["details_queue"]) == 2
    assert state["details_daily"]["takes"] == 1 and state["details_daily"]["count"] == 0


def test_light_pack_uses_summary_when_article_is_unreadable(monkeypatch):
    seen = {}

    def unreadable(url):
        raise ad.DetailsError("paywall")

    monkeypatch.setattr(ad, "fetch_article", unreadable)
    monkeypatch.setattr(ad, "download_images", lambda c: pytest.fail("takes send no pictures"))
    monkeypatch.setattr(ad, "call_gemini", lambda prompt, imgs, key, models, first_tries=2: seen.update(prompt=prompt) or raw())
    item = {"url": "https://paywall.test/a", "source": "Paper", "title": "Model 5.2 launch",
            "summary": "It costs $8 per million tokens, is 30% faster and scores 69.9% on Coding v2, the firm says."}
    result = ad.build_for_entry(item, "k", {}, True)
    assert result["summary_only"] and result["light"] and result["details"] == [] and len(result["posts"]) <= 3
    assert "exactly 7 opinion takes; the best 3 are kept" in seen["prompt"]
    text, _ = ad.render(result)
    assert text.startswith("💭 <b>Takes</b> · Paper") and "Written from the summary only" in text
    with pytest.raises(ad.DetailsError):                   # a full pack never falls back to a summary
        ad.build_for_entry(item, "k", {}, False)
    with pytest.raises(ad.DetailsError):                   # nor do takes when there is no real summary
        ad.build_for_entry({**item, "summary": "", "title": "Short"}, "k", {}, True)


def test_takes_are_written_from_the_first_outlet_that_can_be_read(monkeypatch):
    tried = []

    def fetch(url):
        tried.append(url)
        if "paywalled" in url:
            raise ad.DetailsError("paywall")
        return {**article(), "url": url, "images": []}

    monkeypatch.setattr(ad, "fetch_article", fetch)
    monkeypatch.setattr(ad, "call_gemini", lambda *a, **kw: {"posts": [{"text": "Model 5.2 costs $8. Is that enough?"}]})
    item = {"url": "https://paywalled.test/a", "source": "Paper", "title": "Model 5.2 launch",
            "summary": "Model 5.2 costs $8 per million tokens, the company says. " * 3,
            "alternates": [{"url": "https://paywalled.test/b", "source": "Other paper"},
                           {"url": "https://open.test/c", "source": "Open outlet"}]}
    result = ad.build_for_entry(item, "k", {}, True)
    assert tried == ["https://paywalled.test/a", "https://paywalled.test/b", "https://open.test/c"]
    assert result["source"] == "Open outlet" and result["url"] == "https://open.test/c"
    assert not result["summary_only"]
    item["alternates"] = item["alternates"][:1]              # nobody readable: the summary, as before
    assert ad.build_for_entry(item, "k", {}, True)["summary_only"]


def test_pack_written_by_a_fallback_model_says_so(monkeypatch):
    calls = []

    def cerebras(prompt, model, pictures=(), temperature=0.8):
        calls.append((model, [p["label"] for p in pictures]))
        if model == "cerebras:gpt-oss-120b":
            raise nb.GeminiUnavailable(f"{model}: cannot read pictures")
        return {"posts": [{"text": "Model 5.2 costs $8. Is that enough?"}], "written_by": model}

    monkeypatch.setattr(nb, "_post_gemini", lambda *a, **kw: (_ for _ in ()).throw(nb.GeminiUnavailable("busy")))
    monkeypatch.setattr(nb, "call_cerebras", cerebras)
    monkeypatch.setattr(ad, "fetch_article", lambda url: {**article(), "images": []})
    monkeypatch.setattr(ad, "download_images", lambda candidates: images())
    settings = {"gemini_fallback_models": ["cerebras:gpt-oss-120b", "cerebras:qwen-3.8-27b"], "takes_judge": False}
    result = ad.build_pack("https://x.test/a", "k", settings)
    assert [model for model, _ in calls] == ["cerebras:gpt-oss-120b", "cerebras:qwen-3.8-27b"]
    assert len(calls[1][1]) == len(images()) and calls[1][1][0].startswith("PICTURE i1")
    assert result["written_by"] == "cerebras:qwen-3.8-27b"
    assert "Written by the fallback model qwen-3.8-27b" in ad.render(result)[0]
    assert "fallback model" not in ad.render(pack())[0]


def test_render_shows_the_launch_checklist():
    text, _ = ad.render({**pack(), "checklist": ["✅ price stated", "❌ available now"]})
    assert "🧾 <b>In the article:</b> ✅ price stated · ❌ available now" in text
    assert "In the article" not in ad.render(pack())[0]


def test_process_queue_failures_and_quiet_hours():
    state = {"details_queue": [entry("https://a.test/unreadable"), entry("https://a.test/busy")]}

    def build(item, key, settings, light):
        url = item["url"]
        if "unreadable" in url:
            raise ad.DetailsError("no text")
        raise nb.GeminiUnavailable("busy")

    waits = []
    for attempt in (1, 2):
        assert ad.process_queue(state, SETTINGS, NOW, "t", "c", "k", build, None, sleep=waits.append) == 0
        assert [e["url"] for e in state["details_queue"]] == ["https://a.test/busy"]
        assert state["details_queue"][0]["attempts"] == attempt
    assert waits == [*ad.RETRY_WAITS] * 2                  # each run waits and retries before postponing
    ad.process_queue(state, SETTINGS, NOW, "t", "c", "k", build, None, sleep=waits.append)
    assert state["details_queue"] == []                    # given up after three attempts

    night = datetime(2026, 11, 10, 19, 0, tzinfo=timezone.utc)  # 00:30 IST
    state = {"details_queue": [entry("https://a.test/1")]}
    assert ad.process_queue(state, SETTINGS, night, "t", "c", "k", lambda *a: pytest.fail("quiet hours"), None) == 0
    assert len(state["details_queue"]) == 1


def test_process_queue_retries_a_busy_gemini_in_the_same_run(monkeypatch):
    calls, waits, sent = [], [], []

    def build(item, key, settings, light):
        calls.append(item["url"])
        if len(calls) == 1:
            raise nb.GeminiUnavailable("busy")
        return {"url": item["url"], "light": light}

    state = {"details_queue": [{**entry("https://a.test/1"), "kind": "takes"}]}
    assert ad.process_queue(state, SETTINGS, NOW, "t", "c", "k", build, lambda t, c, p: sent.append(p),
                            sleep=waits.append) == 1
    assert len(calls) == 2 and waits == [ad.RETRY_WAITS[0]] and len(sent) == 1
    assert state["details_queue"] == []                    # sent in this run, not postponed to the next

    # Out of time: no further wait, the entry is postponed as before.
    monkeypatch.setattr(ad, "RETRY_BUDGET", 0)
    calls.clear(), waits.clear()
    state = {"details_queue": [{**entry("https://a.test/2"), "kind": "takes"}]}
    assert ad.process_queue(state, SETTINGS, NOW, "t", "c", "k", build, None, sleep=waits.append) == 0
    assert waits == [] and state["details_queue"][0]["attempts"] == 1


def test_requested_pack_retries_once_then_reports_gemini_overload(monkeypatch):
    calls, notices = [], []
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "c")
    monkeypatch.setattr(ad.time, "sleep", lambda seconds: calls.append(("sleep", seconds)))

    def busy(url, key, settings):
        calls.append("build")
        raise nb.GeminiUnavailable("all models: HTTP 503")

    monkeypatch.setattr(ad, "build_pack", busy)
    monkeypatch.setattr(nb, "send_telegram", lambda token, chat, text, buttons: notices.append(text))
    assert ad.main(["--url", "https://x.test/a"]) == 2
    assert calls == ["build", ("sleep", 45), "build"]
    assert "overloaded" in notices[0] and "https://x.test/a" in notices[0]

    calls.clear()
    results = iter([nb.GeminiUnavailable("busy"), pack()])

    def recovers(url, key, settings):
        result = next(results)
        if isinstance(result, Exception):
            raise result
        return result

    sent = []
    monkeypatch.setattr(ad, "build_pack", recovers)
    monkeypatch.setattr(ad, "send_pack", lambda token, chat, p: sent.append(p["url"]))
    assert ad.main(["--url", "https://x.test/a"]) == 0 and sent == ["https://x.test/news/launch"]


def test_calculated_figures_in_details_are_flagged():
    data = raw()
    data["details"] = [{"text": "Found 10.2% more bugs than before", "image": None}]
    result = ad.validate(data, article(), images())
    assert result["details"][0]["unverified"] is True
    result.update(url="https://x.test/a", title="T", source="Lab", preview="")
    text, _ = ad.render(result)
    assert "figure not found in the article text" in text and "📌" not in text
    assert "opinion takes" in ad.PROMPT and '"kind": "fact"' not in ad.PROMPT


@pytest.mark.parametrize("text,reason", [
    ("How do you cool a shipping container full of GPUs? Torus raised $500M to find out.", None),
    ("Grid hookups take years. That's the case for Torus's $500M raise, and it's a fair one.", None),
    ("Signal's protocol was verified by a DeepMind tool. Who checks the tool?", "reply bait"),
    ("Torus raised $500M for container data centers. How do you cool that? ", "reply bait"),
    ('OpenAI cut prices by half. Agree?"', "reply bait"),
    ("OpenAI cut prices by half. Thoughts? Nobody priced the latency.", "reply bait"),
    ("OpenAI cut prices by half, let me know if you switch.", "reply bait"),
    ("Repost if you think $8 per million tokens is cheap.", "reply bait"),
    ("Mistral's new model lands next week. Follow for more.", "reply bait"),
    ("Token prices drop a third again, and OpenAI won't share this data.", None),
    ("It looks like if prices fall again, startups switch.", None),
    ("This signals a new era for enterprise AI.", "stock wording"),
    ("Honestly, $8 per million tokens is cheap.", "stock wording"),
    ("The price cut is real — the benchmark gap is small.", "dash"),
    ("Cheaper tokens; slower answers.", "semicolon or exclamation mark"),
    ("Fable 5.2 is not just faster, it costs less.", "contrast frame"),
    ("The launch isn't about speed. It's about price.", "contrast frame"),
    ("Fable 5.2 is faster, cheaper and safer than before.", "list of three"),
    ("The catch? Nobody verified the 49.1% score.", "label opener"),
    ("The takeaway: prices fell again.", "label opener"),
    ("Slashing prices to $8 looks like a land grab.", "-ing opener"),
    ("Pricing at $8 per million tokens undercuts the last model.", None),
    ("Nothing in the post says who verified the 49.1% score.", None),
    ("Big launch from Anthropic #AI", "hashtag, mention or emoji"),
    ("The new lab serves as Sarvam's answer to OpenAI.", "stock wording"),
    ("Fable 5.2 boasts a 2M token context.", "stock wording"),
    ("The update should enhance coding.", "stock wording"),
    ("OpenAI cut prices in half, marking a shift in strategy.", "significance tail"),
    ("OpenAI cut prices in half, making the old model pointless.", None),
    ("Who stands to gain from $8 tokens is the cloud resellers.", None),
])
def test_machine_tells(text, reason):
    assert ad.machine_tells(text) == ([reason] if reason else [])


def test_drafts_with_tells_are_discarded_when_enough_clean_ones_remain():
    data = raw()
    data["posts"] = [{"text": "This signals a new era for enterprise AI."},
                     {"text": "Embedding apps highlights the shift."}] + [
                     {"text": f"Not sure take {n} holds up."} for n in "abcdef"]
    posts = ad.validate(data, article(), images())["posts"]
    assert len(posts) == 5 and not any(ad.machine_tells(p["text"]) for p in posts)
    assert posts[0]["text"] == "Not sure take a holds up."
    data["posts"] = data["posts"][:3]                    # only one clean draft: keep the rest, last
    posts = ad.validate(data, article(), images())["posts"]
    assert [bool(ad.machine_tells(p["text"])) for p in posts] == [False, True, True]


def test_shape_plan_gives_every_post_its_own_shape():
    import random
    plan = ad.shape_plan(7, random.Random(1)).splitlines()
    assert len(plan) == 7 and plan[0].startswith("  Post 1: ")
    shapes = [line.split(": ", 1)[1].split(".")[0] for line in plan]
    assert len(set(shapes)) == 7                          # no shape repeats within a pack
    assert {length for length in ad.LENGTHS if any(length in line for line in plan)} == set(ad.LENGTHS)
    assert ad.shape_plan(7, random.Random(1)) != ad.shape_plan(7, random.Random(2))
    assert len(ad.shape_plan(9, random.Random(3)).splitlines()) == 9


def test_judge_reorders_and_survives_failures(monkeypatch):
    posts = [{"text": "a"}, {"text": "b"}, {"text": "c"}]
    scores = {"scores": [{"n": 1, "human": 9, "clear": False}, {"n": 2, "human": 4, "clear": True},
                         {"n": 3, "human": 8, "clear": True}]}
    monkeypatch.setattr(ad, "call_gemini", lambda prompt, imgs, key, models, first_tries=2: scores)
    assert ad.judge(posts, "k", ["m"]) and [p["text"] for p in posts] == ["c", "b", "a"]
    monkeypatch.setattr(ad, "call_gemini", lambda *a, **kw: {"scores": [{"n": 1, "human": 9}]})   # incomplete
    assert not ad.judge(posts, "k", ["m"]) and [p["text"] for p in posts] == ["c", "b", "a"]

    def busy(*a):
        raise nb.GeminiUnavailable("busy")
    monkeypatch.setattr(ad, "call_gemini", busy)
    assert not ad.judge(posts, "k", ["m"]) and [p["text"] for p in posts] == ["c", "b", "a"]


def test_decision_judge_puts_unsupported_drafts_last_and_falls_back(monkeypatch):
    asked = {}

    def decisions(text, questions, key, model):
        asked.update(text=text, questions=questions, model=model)
        answer = {"facts": [0.9, 0.2, 0.8], "clear": [0.9, 0.9, 0.3], "human": [1.0, 4.0, 3.5],
                  "reach": [2.0, 4.0, 0.5]}
        checks = {"launch": 0.9, "price": 0.95, "available": 0.1, "independent": 0.5, "method": 0.2}
        return {**{key: {"noul": value} for key, value in checks.items()},
                **{f"{name}{n}": {"score" if name in ("human", "reach") else "noul": values[n - 1]}
                   for name, values in answer.items() for n in (1, 2, 3)}}

    def no_writer(*a):
        raise AssertionError("the writing model must not judge when the decision model answered")

    monkeypatch.setattr(nb, "call_decisions", decisions)
    monkeypatch.setattr(ad, "call_gemini", no_writer)
    posts = [{"text": "a"}, {"text": "b"}, {"text": "c"}]
    notes = {}
    assert ad.judge(posts, "k", ["m"], "Article body.", "gemini-decision-2", "AI news for Indian founders.", notes)
    assert [p["text"] for p in posts] == ["a", "c", "b"]      # b reads best but its facts are unsupported
    assert asked["model"] == "gemini-decision-2" and len(asked["questions"]) == 6 * 3 + len(ad.CHECKS)
    assert "Article body." in asked["text"] and "DRAFT 2: b" in asked["text"]
    assert asked["text"].startswith("ACCOUNT: AI news for Indian founders.")
    assert notes["checklist"] == ["✅ price stated", "❌ available now", "❔ independent test cited",
                                  "❌ benchmark method given"]
    assert ad.checklist({**{key: {"noul": 0.9} for key, _, _ in ad.CHECKS}, "launch": {"noul": 0.2}}) == []
    assert asked["questions"]["human1"]["criteria"] == ad.HUMAN_LEVELS

    def down(*a):
        raise nb.GeminiUnavailable("gemini-decision-2: HTTP 404")
    monkeypatch.setattr(nb, "call_decisions", down)
    monkeypatch.setattr(ad, "call_gemini", lambda *a, **kw: {"scores": [{"n": n, "human": n, "clear": True}
                                                                   for n in (1, 2, 3)]})
    assert ad.judge(posts, "k", ["m"], "Article body.", "gemini-decision-2")
    assert [p["text"] for p in posts] == ["b", "c", "a"]      # judged by the writing model instead


def test_build_pack_judges_only_when_there_is_a_choice(monkeypatch):
    prompts = []
    many = {"posts": [{"text": f"Model 5.2 costs $8. Not sure point {n} holds."} for n in "abcdefg"], "check": ""}

    def gemini(prompt, imgs, key, models, first_tries=2):
        prompts.append(prompt)
        if "DRAFTS:" in prompt:
            return {"scores": [{"n": n, "human": n, "clear": True} for n in range(1, 8)]}
        return many

    monkeypatch.setattr(ad, "fetch_article", lambda url: {**article(), "images": []})
    monkeypatch.setattr(ad, "call_gemini", gemini)
    result = ad.build_pack("https://x.test/a", "k", {}, light=True)
    assert len(prompts) == 2 and "Post 7: " in prompts[0] and "Post 8: " not in prompts[0]
    assert [p["text"][-8:-7] for p in result["posts"]] == ["g", "f", "e"]      # highest judged first
    prompts.clear()
    ad.build_pack("https://x.test/a", "k", {"takes_judge": False}, light=True)
    assert len(prompts) == 1


def test_drafts_without_the_news_in_them_go_last():
    story = {"url": "u", "title": "Startup raises $500 million", "desc": "", "preview": "",
             "text": "Utah company Torus raised $500 million to build modular data centers in containers."}
    data = {"posts": [{"text": "Shipping containers packed with batteries sound like a thermal nightmare."},
                      {"text": "Torus just raised $500 million for container data centers. Cooling is the hard part."},
                      {"text": "The grid is the bottleneck here, I think."},
                      {"text": "A Utah startup got $500 million to put compute in containers. Makes sense to me."}]}
    posts = ad.validate(data, story, [], keep=3)["posts"]
    assert [p["text"].split()[0] for p in posts] == ["Torus", "A", "The"]   # the -ing opener is discarded
    assert ad.has_context("Torus is onto something.", {"Torus"}) and not ad.has_context("Big if true.", {"Torus"})
    assert "Every post must contain the news itself" in ad.PROMPT


def test_voice_can_be_set_in_config(monkeypatch):
    seen = {}
    monkeypatch.setattr(ad, "fetch_article", lambda url: {**article(), "images": []})
    monkeypatch.setattr(ad, "download_images", lambda candidates: [])
    monkeypatch.setattr(ad, "call_gemini", lambda prompt, imgs, key, models, first_tries=2: seen.update(prompt=prompt) or raw())
    ad.build_pack("https://x.test/a", "k", {"takes_voice": "Write like a pirate."})
    assert "Write like a pirate." in seen["prompt"] and "types a thought on their phone" not in seen["prompt"]
    ad.build_pack("https://x.test/a", "k", {})
    assert "types a thought on their phone" in seen["prompt"]


def test_judge_prefers_distinct_drafts_and_penalises_turn_offs(monkeypatch):
    def decisions(text, questions, key, model):
        answer = {"facts": [0.9] * 3, "clear": [0.9] * 3, "human": [3.0] * 3, "reach": [3.0] * 3,
                  "distinct": [0.1, 0.9, 0.9], "turnoff": [0.0, 0.0, 0.8]}
        return {**{key: {"noul": 0.5} for key, _, _ in ad.CHECKS},
                **{f"{name}{n}": {"score" if name in ("human", "reach") else "noul": values[n - 1]}
                   for name, values in answer.items() for n in (1, 2, 3)}}
    monkeypatch.setattr(nb, "call_decisions", decisions)
    posts = [{"text": "a"}, {"text": "b"}, {"text": "c"}]
    assert ad.judge(posts, "k", ["m"], "Article.", "gemini-decision-2")
    assert [p["text"] for p in posts] == ["b", "a", "c"]   # c stands out but would make people mute
    assert "angles most of them will miss" in ad.PROMPT


def test_a_bare_list_is_accepted_only_where_the_caller_names_it(monkeypatch):
    class Answer:
        ok, status_code = True, 200

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": '[{"n": 1}]'}]}}]}
    monkeypatch.setattr(nb, "_post_gemini", lambda *a, **k: Answer())
    assert ad.call_gemini("p", [], "k", ["m"], list_key="debates") == {"debates": [{"n": 1}]}
    with pytest.raises(nb.GeminiUnavailable):
        ad.call_gemini("p", [], "k", ["m"])
