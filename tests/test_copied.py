"""Drafts that copy a run of words from the source are flagged or set aside: X labels
clusters of near-identical posts COPYPASTA_SPAM and downranks them."""
import article_details as ad
import newsbot as nb

SOURCE = ("Acme today released Model 5.2, its fastest and most capable reasoning model yet, "
          "available to all paid subscribers starting this week.")
COPIED = "Big news: its fastest and most capable reasoning model yet, available to all paid subscribers."
OWN = "Acme's Model 5.2 is out for paying users this week. Faster, and the maker says smarter."


def test_copied_run_counts_the_longest_shared_run():
    assert nb.copied_run(OWN, SOURCE) == 0
    assert nb.copied_run(COPIED, SOURCE) == 13
    assert nb.copied_run(COPIED, nb.word_grams(SOURCE)) == 13          # precomputed grams work too
    assert nb.copied_run("capable reasoning model yet available to all", SOURCE) == 0   # 7 words
    assert nb.copied_run("Most capable reasoning model yet, available to ALL paid", SOURCE) == 9


def pick(title="Acme releases Model 5.2", snippet=SOURCE):
    return {"item": {"source": "Acme", "title": title, "url": "https://acme.test/5-2", "snippet": snippet},
            "related": [], "importance": 8, "headline": "Model 5.2"}


def test_news_draft_warns_when_it_copies_the_source():
    assert "reword" in nb.telegram_message(pick(), COPIED)
    assert "reword" not in nb.telegram_message(pick(), OWN)
    assert "reword" not in nb.telegram_message(pick(snippet=None), COPIED)


def test_thread_flags_copied_takes_and_facts():
    takes = {"posts": [{"text": OWN}, {"text": COPIED, "copied": 13}],
             "details": [{"text": "A fact.", "unverified": False, "copied": 9}], "url": "https://acme.test/5-2"}
    text = nb.telegram_message(pick(), "News.", takes=takes)
    assert text.count("reword: ") == 2 and "13 words in a row" in text and "9 words in a row" in text


def article(text=SOURCE):
    return {"url": "https://acme.test/5-2", "title": "Model 5.2", "desc": "", "text": text,
            "preview": "", "images": []}


def test_copied_takes_are_dropped_when_enough_others_are_left():
    raw = {"posts": [{"text": COPIED}, {"text": OWN}, {"text": "Model 5.2 for paid users. Faster, they say."}],
           "details": [{"text": COPIED}]}
    result = ad.validate(raw, article(), {})
    assert COPIED not in [p["text"] for p in result["posts"]]
    assert result["details"][0]["copied"] == 13


def test_copied_takes_are_kept_last_and_flagged_when_too_few_are_clean():
    raw = {"posts": [{"text": COPIED}, {"text": OWN}]}
    result = ad.validate(raw, article(), {})
    assert [p["text"] for p in result["posts"]] == [OWN, COPIED]
    assert result["posts"][1]["copied"] == 13 and "copied" not in result["posts"][0]
    pack = {"source": "Acme", "title": "Model 5.2", "url": "https://acme.test/5-2", "light": True,
            "posts": [{**p, "picture": None, "verify_chart": False} for p in result["posts"]],
            "details": [], "check": "", "album": [], "dropped": 0}
    text, _ = ad.render(pack)
    assert "reword: 13 words" in text


def test_quotes_and_quoted_titles_do_not_count():
    quoted = 'Acme calls it "its fastest and most capable reasoning model yet, available to all".'
    assert nb.copied_run(quoted, SOURCE) == 0
    # words on either side of a quote do not join into one run
    assert nb.copied_run('its fastest and most "x" capable reasoning model yet', SOURCE) == 0


LONG_SOURCE = SOURCE + " " + " ".join(f"Detail number {n} matters for teams." for n in range(40))
LONG_OWN = ("Acme's new model is out for paying users this week and the pitch is speed. " * 8).strip()
LONG_COPYING = LONG_OWN + " Its fastest and most capable reasoning model yet, available to all paid subscribers."


def test_a_copying_long_version_is_a_last_resort_and_is_marked():
    assert ad.LONG_MIN <= nb.x_len(LONG_COPYING) <= ad.LONG_MAX
    assert ad.pick_long_post({"long_posts": [LONG_COPYING, LONG_OWN]}, LONG_SOURCE) == LONG_OWN
    assert ad.pick_long_post({"long_posts": [LONG_COPYING]}, LONG_SOURCE) == LONG_COPYING
    lines = nb.long_lines(LONG_COPYING, 13)
    assert "reword: 13 words" in lines[-1]


def test_copied_flags_survive_build_pack(monkeypatch):
    def gemini(prompt, imgs, key, models, first_tries=2):
        return {"posts": [{"text": COPIED}, {"text": OWN}], "check": "", "long_posts": [LONG_COPYING],
                "details": [{"text": COPIED}]}
    monkeypatch.setattr(ad, "fetch_article", lambda url: {
        "url": url, "title": "Model 5.2", "desc": "", "preview": "", "images": [], "text": LONG_SOURCE})
    monkeypatch.setattr(ad, "call_gemini", gemini)
    pack = ad.build_pack("https://acme.test/5-2", "k", {"takes_judge": False}, light=True, long=True)
    assert [p.get("copied", 0) for p in pack["posts"]] == [0, 13]
    assert pack["details"][0]["copied"] == 13 and pack["long_copied"] == 13
    text = nb.telegram_message(pick(), OWN, takes=pack)
    assert text.count("reword: 13 words") == 3
