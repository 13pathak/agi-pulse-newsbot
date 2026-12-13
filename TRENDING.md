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

With the [X reader](X_READER.md) set up on your PC, a third source joins them:

- **Your X timeline**: AI links shared by the accounts you follow, with how many shared
  them. Hacker News and Hugging Face topics that are also on your timeline are marked as
  such. What people are saying without a link, and the AI trends X shows you, tell
  Gemini what is hot on X today.

With a Monid key (see [Reddit](#reddit) below), a fourth joins:

- **Reddit**: the hot posts of the last day in a few AI subreddits, with at least
  `reddit_min_score` (100) upvotes. Monid's free endpoint gives each post's Reddit page,
  not the article it links to, so Reddit posts aren't topics of their own (a post alone
  can be a rumour anyway). Instead:
  - a Hugging Face model named in top posts is marked, for example "2 top posts on
    r/LocalLLaMA", and ranks higher;
  - the top posts tell Gemini what Reddit is talking about today.

  If a post ever does come with an article's link, it becomes a candidate, or adds its
  upvotes to the same link from Hacker News.

Without the reader, or when its data is more than `x_max_age_hours` old, the topics are
**not X's own trends**. Those need X's paid API (about $0.005 per post read) or xAI's X
Search (about $5 per 1,000 posts). AI talk on X mostly follows Hacker News and Hugging
Face, so a topic hot there is usually being discussed on X too.

GitHub's new-repository search was tried and left out: in testing, its top AI results
were mostly star-farmed "free API" and "community fork" repos, which an account should
never point people to. Notable repos still arrive through Hacker News.

## How a message is made

1. The sources are read; one failing leaves the others.
2. Topics are left out if the news bot already sent them (the same link, or a model
   named in a delivered story) or if What's hot offered them in the last 7 days.
3. Gemini picks up to `topics` (3) that suit the account (the `account_profile` in
   `config.yaml`), skipping recent headlines. Fewer is fine; on a quiet day, none.
4. Each topic's posts are written from its full page, exactly like the takes
   (`article_details.build_pack`): the same voice, number check, machine-tell filter
   and copied-wording check. If the page can't be read, a Hugging Face model is written
   from its listing and the message says so; a Hacker News story or a link from X is
   skipped, since a title or a post alone can be a rumour.
5. One Telegram message: each topic with why people are talking about it, how much
   attention it has, links to the source and the discussion (the X post, for a link from
   your timeline), posts A to C (tap to copy) and a ✅ Post button for each. With X
   posting on (X_POSTER.md), a 🤖 Queue A / B / C row above each topic's Post row hands
   that post to the X poster. A problem
   with the X reader is noted at the top, or sent on its own on a day with no topics.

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
  x_signals: true      # use the X reader's data (X_READER.md); false = ignore it
  x_max_age_hours: 14  # older X data is ignored
  reddit: true         # needs the MONID_API_KEY secret; false = leave Reddit out
  reddit_min_score: 100
  reddit_subreddits: [LocalLLaMA, MachineLearning, OpenAI, ClaudeAI, singularity]
```

## Reddit

Reddit often blocks GitHub's servers, so What's hot reads it through
[Monid](https://monid.ai/lp/free-social-api), whose free tier allows 50 calls an hour
and 200 a day. What's hot makes one call per subreddit, once a day. Only Monid's
`/free/` endpoints are ever called, so a wrong setting can't cost money. Without the
key, or when Monid fails, What's hot is made from the other sources and the run log
says why (never Monid's answer: the logs are public).

Setup:

1. Create a free key at [app.monid.ai](https://app.monid.ai/access/api-keys).
2. Check it in your own terminal. This shows what Monid's Reddit endpoint expects and
   returns, and uses one free call:
   ```
   $env:MONID_API_KEY = "<your key>"
   python trending.py --reddit-check
   ```
3. Add it to GitHub as the repository secret **MONID_API_KEY**. This asks for the key,
   so it never appears in a command:
   ```
   gh secret set MONID_API_KEY
   ```

## Running locally

```
python trending.py --print    # today's candidates after filtering; no Gemini, no Telegram
python trending.py --force    # send one now (needs GEMINI_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID)
python trending.py --reddit-check   # test MONID_API_KEY and see Monid's Reddit answer
```
