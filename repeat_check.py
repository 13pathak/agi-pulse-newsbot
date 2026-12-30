"""Leaves out a story you already got in the last 48 hours under a different headline.

The editorial prompt lists the covered headlines and asks Gemini to skip them, but the small
fallback model sometimes misses a reworded one ("SoftBank halts SB Energy IPO plan", then
"SoftBank pauses SB Energy unit IPO plan" a day later). So a draft whose headline shares most
of its words with a covered one gets a second look from the decision model. Shared words alone
never drop a story: "resumes IPO plan" is news. If the model fails, the draft is kept.

Switch: repeat_check in config.yaml.
"""

import logging
import re

import newsbot as nb

log = logging.getLogger("newsbot")

MIN_SHARED = 3      # shared headline words before a pair is worth asking about
MIN_OVERLAP = 0.6   # shared words / words in the shorter headline
SAME_STORY = 0.6    # at or above this probability the draft is left out (a real repeat once scored 0.68)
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


def drop_repeats(picks: list[dict], covered: list[dict], api_key: str, model: str) -> list[dict]:
    """The picks without those the decision model says were already covered."""
    if not model:
        return picks
    pairs = [(pick, story) for pick in picks for story in similar_covered(pick["headline"], covered)]
    if not pairs:
        return picks   # the usual case: no request at all
    texts, questions = [], {}
    for n, (pick, story) in enumerate(pairs, 1):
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
    for (pick, story), chance in zip(pairs, chances):
        log.info("repeat check %.2f: %s = %s", chance, pick["headline"], story["headline"])
        if chance >= SAME_STORY:
            repeats.add(id(pick))
    return [pick for pick in picks if id(pick) not in repeats]
