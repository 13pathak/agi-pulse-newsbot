# What's hot

Once a day the bot sends a **🔥 What tech people are discussing** message: up to three
AI topics that are getting attention right now, with three posts for each, ready to
copy. It complements the news drafts. News is what happened; this is what people are
talking about, which is where replies and quotes come from on X.

## Where the topics come from

Two free sources, no key needed:

- **Hacker News**: stories from the last 24 hours with at least `hn_min_points` (60)
  points whose title looks like AI. Points and comments show how much people are
  talking about it.
- **Hugging Face**: the models trending right now. Re-packaged copies of a model
  (GGUF, FP8 and the like) count as the model itself.

These are **not X's own trends**. Those need X's paid API (about $0.005 per post read)
or xAI's X Search (about $5 per 1,000 posts). AI talk on X mostly follows these places,
so a topic hot here is usually being discussed there too.

GitHub's new-repository search was tried and left out: in testing, its top AI results
were mostly star-farmed "free API" and "community fork" repos, which an account should
never point people to. Notable repos still arrive through Hacker News.

## How a message is made

1. Both sources are read; one failing leaves the other.
2. Topics are left out if the news bot already sent them (the same link, or a model
   named in a delivered story) or if What's hot offered them in the last 7 days.
3. Gemini picks up to `topics` (3) that suit the account (the `account_profile` in
   `config.yaml`), skipping recent headlines. Fewer is fine; on a quiet day, none.
4. Each topic's posts are written from its full page, exactly like the takes
   (`article_details.build_pack`): the same voice, number check, machine-tell filter
   and copied-wording check. If the page can't be read, a Hugging Face model is written
   from its listing and the message says so; a Hacker News story is skipped, since a
   title alone can be a rumour.
5. One Telegram message: each topic with why people are talking about it, how much
   attention it has, links to the source and the discussion, posts A to C (tap to copy)
   and a ✅ Post button for each.

Gemini requests: one to pick, then one or two per topic (writing, and the judge if
`takes_judge` is on). These don't count against `takes_max_per_day`.

## When it is sent

The first news run at or after `at_ist` (18:00 IST) sends it. At most two runs a day
try (a Gemini outage, say), so a bad day can't spend requests every half hour. A day
with nothing new is marked done. Topics sent are kept in `state/trending.json` for a
week.

To send one now: run the **AGI Pulse NewsBot** workflow with mode `trending-now`.

## Settings (`config.yaml`)

```yaml
trending:
  enabled: true        # false turns it off
  at_ist: "18:00"
  topics: 3
  hn_min_points: 60
```

## Running locally

```
python trending.py --print    # today's candidates after filtering; no Gemini, no Telegram
python trending.py --force    # send one now (needs GEMINI_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID)
```
