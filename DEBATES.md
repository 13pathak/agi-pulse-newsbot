# Debates (pilot)

Once a day the bot looks for arguments people are having about AI and sends up to three,
each as its own Telegram message: the question, both sides, and a button for each. You pick
a side, and three posts that argue it arrive a minute or two later.

News is what happened, and takes are Gemini's view of an article. Here the view is yours:
nothing is drafted until you choose it.

## Using a card

- **Tap a side**, or **✋ Neither**. The button gets a ✍️ and the posts follow.
- **Swipe the card to reply with your own line.** The first post is your line with its
  spelling tidied; the others argue the same point. A reply of just `1` or `2` picks that side.
- Tap a post to copy it, or use its ✅ Post button. Nothing is queued for X from here.

The sides are numbers on purpose. A reply of just a letter queues a news take for X.

## Where the debates come from

| Source | What is read | Cost |
|---|---|---|
| Hacker News | AI threads of the last 36 hours with 40+ comments: the busiest 5 | free, no key |
| Reddit, through Monid | The same from five AI subreddits: the busiest 6, two per subreddit | about 11 of 200 free calls a day, plus 2 per tap |

"Busiest" favours threads with more comments than upvotes: people write where they disagree
and upvote where they agree (`heat` in `debates.py`).

Gemini reads the comments and may return fewer than three debates, or none. A debate is
dropped unless each side points to comments of its own and every number in it is in the thread.

**Reddit may stop working.** Reddit is reported to close its public API in March 2027, and
its terms restrict scraping. Monid's free endpoint also answers 404 now and then for a thread
that exists, so each call is tried twice. Without Reddit, the cards come from Hacker News alone.

## Checks on the posts

They use the takes' voice, machine-tell filter and judge. A draft is also dropped if it:

- claims first-hand experience ("I tested", "my team"), unless your own line does;
- shares eight words in a row with a comment or the article;
- uses a number that is in neither the thread, the article nor your line;
- mentions Reddit, Hacker News or the thread.

Comments are opinions, and some are wrong. Each message ends with the claim most worth checking.

## What is public

This repository and its run logs are public. `state/debates.json` holds Gemini's summary of
each debate and its links, for 30 days. Comments, usernames, Monid's answers and your own line
are never saved or logged. The workflow reads your line from GitHub's event file, because
GitHub prints a step's `env:` in the log.

## Turning it on (once)

1. **Update the relay.** In the Cloudflare dashboard, open the Worker, replace its code with
   the new `relay/worker.js` and deploy. The secrets and the token stay as they are. Until
   then, a tap on a card only answers "This button is no longer in use".
2. Set `debates.enabled: true` in `config.yaml`.

To send cards now, run **AGI Pulse NewsBot** with mode `debates-now`. It works while the
switch is off.

## Settings (`config.yaml`)

```yaml
debates:
  enabled: false
  at_ist: "17:00"
  cards: 3
  min_comments: 40
  max_age_hours: 36
  hn_threads: 5
  reddit: true
  reddit_threads: 6
  reddit_subreddits: [LocalLLaMA, ClaudeAI, OpenAI, singularity, MachineLearning]
```

## Judging the pilot

It started on 27 December 2026. After two weeks, compare in X Analytics the posts that came
from cards with news posts and takes, by replies and profile visits as well as views.

## Running locally

```bash
python debates.py --print      # today's busy threads; no Gemini, no Telegram
python debates.py --preview    # the cards Gemini would make (needs GEMINI_API_KEY); nothing sent
python debates.py --draft --print --key KEY --side own --line "your line"
```

## Removing it

Delete `debates.py`, `tests/test_debates.py`, `.github/workflows/debates.yml`,
`state/debates.json` and this file; the **Debates** step, the `debates-now` mode and the
`git add state/debates.json` line in `newsbot.yml`; the `debates:` block in `config.yaml`; the
debate parts of `relay/worker.js` and its test (then update the Worker); and the Debates
section of `docs/PRODUCT.md`.
