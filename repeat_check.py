"""Leaves out a story you already got in the last 48 hours under a different headline.

The editorial prompt lists the covered headlines and asks Gemini to skip them, but the small
fallback model sometimes misses a reworded one ("SoftBank halts SB Energy IPO plan", then
"SoftBank pauses SB Energy unit IPO plan" a day later). So a draft whose headline shares most
of its words with a covered one gets a second look from the decision model. So does a draft that
shares several uncommon words with it across headline and post: another outlet's headline can
have no words in common ("Tencent letter outlines ...", then "Tencent announces ..."). That is
weaker evidence, so the model must be surer before the draft is left out. Shared words alone
never drop a story: "resumes IPO plan" is news. If the model fails, the draft is kept.

Switch: repeat_check in config.yaml.
"""

import logging
import re
from collections import Counter

import newsbot as nb

log = logging.getLogger("newsbot")

MIN_SHARED = 3      # shared headline words before a pair is worth asking about
MIN_OVERLAP = 0.6   # shared words / words in the shorter headline
SAME_STORY = 0.6    # at or above this probability the draft is left out (a real repeat once scored 0.68)
MIN_UNCOMMON = 3    # or: uncommon words shared by headline and post together
UNCOMMON_SHARE = 0.1        # uncommon = in at most this share of the covered stories (or in two)
SAME_STORY_BY_POST = 0.8    # the cutoff for a pair found only by its uncommon words
MAX_MATCHES = 3     # covered stories compared with one draft
SMALL_WORDS = set("a ai an and as at by for from in into its of on over the to with".split())


def headline_words(text: str) -> set[str]:
    return set(re.findall(r"\w+(?:\.\w+)*", text.casefold())) - SMALL_WORDS


def similar_covered(headline: str, covered: list[dict]) -> list[dict]:
    """Covered stories whose headline shares most of its words with this one, closest first."""
    words, found = headline_words(headline), []
    for story in covered:
        other = headline_words(story["headline"])
        shared = len(words & other)
        if shared >= MIN_SHARED and shared / min(len(words), len(other)) >= MIN_OVERLAP:
            found.append((shared / min(len(words), len(other)), story))
    found.sort(key=lambda match: match[0], reverse=True)
    return [story for _, story in found[:MAX_MATCHES]]


def similar_posts(pick: dict, covered: list[dict]) -> list[dict]:
    """Covered stories that share uncommon words with this one in headline and post, closest first."""
    def words(story: dict) -> set[str]:
        return headline_words(f"{story['headline']} {story.get('post') or ''}")
    mine, others = words(pick), [words(story) for story in covered]
    seen_in = Counter(word for other in others for word in other)
    limit = max(2, len(covered) * UNCOMMON_SHARE)
    found = []
    for story, other in zip(covered, others):
        shared = sum(seen_in[word] <= limit for word in mine & other)
        if shared >= MIN_UNCOMMON:
            found.append((shared, story))
    found.sort(key=lambda match: match[0], reverse=True)
    return [story for _, story in found]


def matches(pick: dict, covered: list[dict]) -> list[tuple[dict, float]]:
    """The covered stories to compare with this draft, each with the cutoff for leaving it out."""
    close = similar_covered(pick["headline"], covered)
    loose = [story for story in similar_posts(pick, covered) if story not in close]
    return [*((story, SAME_STORY) for story in close),
            *((story, SAME_STORY_BY_POST) for story in loose)][:MAX_MATCHES]


def drop_repeats(picks: list[dict], covered: list[dict], api_key: str, model: str) -> list[dict]:
    """The picks without those the decision model says were already covered."""
    if not model:
        return picks
    pairs = [(pick, story, cutoff) for pick in picks for story, cutoff in matches(pick, covered)]
    if not pairs:
        return picks   # the usual case: no request at all
    texts, questions = [], {}
    for n, (pick, story, _) in enumerate(pairs, 1):
        texts.append(f"PAIR {n}\nALREADY SENT: {story['headline']}. {story.get('post') or ''}\n"
                     f"NEW DRAFT: {pick['headline']}. {pick['post']}")
        questions[f"p{n}"] = {
            "type": "noul",
            "instructions": f"In pair {n}, does the new draft report the same event as the story already "
                            "sent, without a new development? A different product or model version, a "
                            "reversal, a next step or a new decision is a new development. Different "
                            "wording, another outlet or an extra background detail is not."}
    try:
        answers = nb.call_decisions("\n\n".join(texts), questions, api_key, model)
        chances = [float(answers[f"p{n}"]["noul"]) for n in range(1, len(pairs) + 1)]
    except (nb.GeminiUnavailable, KeyError, TypeError, ValueError) as e:
        log.warning("repeat check skipped (%s)", e)
        return picks
    repeats = set()
    for (pick, story, cutoff), chance in zip(pairs, chances):
        log.info("repeat check %.2f: %s = %s", chance, pick["headline"], story["headline"])
        if chance >= cutoff:
            repeats.add(id(pick))
    return [pick for pick in picks if id(pick) not in repeats]
