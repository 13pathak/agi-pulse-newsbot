# Debates (pilot)

Once a day the bot looks for arguments people are having about AI and sends up to three,
each as its own Telegram message: the question, both sides, and a button for each. You pick
a side, and three posts that argue it arrive a minute or two later.

[What's hot](HOT_POSTS.md) drafts posts on what people are saying. Here the view is yours:
nothing is drafted until you choose it.

## Using a card

- **Tap a side**, or **✋ Neither**. The button gets a ✍️ and the posts follow.
- **Swipe the card to reply with your own line.** The first post is your line with its
  spelling tidied; the others argue the same point. A reply of just `1` or `2` picks that side.
- Tap a post to copy it, use its ✅ Post button, or tap **🤖 Queue 1 / 2 / 3** to have the X
  poster post it for you, in the same queue as your other posts ([X_POSTER.md](X_POSTER.md)).
  One post per message can be queued, and Undo takes it back.

The sides are numbers on purpose. A reply of just a letter queues a What's hot post for X.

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
- mentions Reddit, Hacker News or the thread;
- opens with the side's label or reuses its sentence from the card;
- doesn't argue the side you picked, or would probably be muted (`MAX_TURNOFF` in
  `debates.py`: 0.8, where the median live take scored 0.63 on 27 December 2026).

Comments are opinions, and some are wrong. Each message ends with the claim most worth checking.

## Gemini's daily limit

The free tier gives each of the two better models 20 requests a day, shared with What's hot.
They reset at midnight Pacific time (13:30 IST in winter, 12:30 in summer) and were both used
up by about 18:30 IST when this was built. So the cards come at 14:00, and picking a side
before the evening gets the better models. After that a small backup model writes: the message
says so, and if its drafts are weak you are told instead of sent them. Each day uses one
request for the cards and one per side you pick, plus the decision model, which has its own limit.

## What is public

This repository and its run logs are public. `state/debates.json` holds Gemini's summary of
each debate and its links, for 30 days. `state/debate_drafts/` holds the posts as they were sent
to you, so the X poster can post one you queue. The files are deleted after two days, but Git's
history keeps them.

**That includes your own line**, tidied up as post 1, even if you never post it. So don't reply
to a card with anything you wouldn't want public. With `x_posting` off, no posts are saved.

Comments, usernames, Monid's answers and your line as you typed it are never saved or logged.
The workflow reads your line from GitHub's event file, because GitHub prints a step's `env:` in
the log.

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
  enabled: true
  at_ist: "14:00"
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
from cards with What's hot posts, by replies and profile visits as well as views.

## Running locally

```bash
python debates.py --print      # today's busy threads; no Gemini, no Telegram
python debates.py --preview    # the cards Gemini would make (needs GEMINI_API_KEY); nothing sent
python debates.py --draft --print --key KEY --side own --line "your line"
```

## Removing it

`hot_posts.py` uses this file's comment reading and draft checks (`db.`): move those first. Then
delete `debates.py`, `tests/test_debates.py`, `.github/workflows/debates.yml`,
`state/debates.json`, `state/debate_drafts/` and this file; `debate_drafts` and its uses in
`x_poster.py` (`load_drafts` can go back to reading only `state.json`); the **Debates** step, the `debates-now` mode and the
`git add state/debates.json` line in `newsbot.yml`; the `debates:` block in `config.yaml`; the
debate parts of `relay/worker.js` and its test (then update the Worker); and the Debates
section of `docs/PRODUCT.md`.
