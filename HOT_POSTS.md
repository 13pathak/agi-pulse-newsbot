# What's hot

About 20 times a day the bot sends one thing people are talking about in AI, from **Reddit and
X only**, with three posts about it ready to use. It replaced the news drafts on 2 January 2027.

## What a message holds

- A category and a short question or headline, followed by engagement and age when available.
- What people are saying, opposing views when supported, and an angle you could explore.
- Up to three copyable drafts labeled by approach. Tap Post to open X, tap Queue to use
  the [X poster](X_POSTER.md), or swipe and reply with the letter.
- A claim to verify, source links and the daily X count when available.

## Feedback buttons

Deploy the updated [relay/worker.js](relay/worker.js) to your existing Cloudflare Worker
with its current settings. GitHub alone does not deploy the relay. Set `hot_posts.feedback`
to false to hide these buttons.

On cards up to 48 hours old, Regenerate asks the writer for fresh options from the saved
summary without another Monid scan. It leaves the original queue choices intact.
More like this and Skip topic say what you think of the subject. Weak drafts means a good topic,
badly written. The last of the three you tap counts, and none of them changes the queue.
The picker also sees the titles of your latest 15 taps from the last seven days.
Card summaries and topic preferences are saved in Git under `state/` and visible to repo readers.
The seven-day limit applies to selection, not Git history.

## How it learns

`learning.py` remembers what each sent topic was about: the company or tool, the category, the
subreddit or X list, and the style of each draft. Two things score those:

| You do this | It counts |
|---|---|
| tap More like this or Skip topic | once, for or against |
| queue a post that then goes out | twice, for; its style is preferred over the other drafts' |

A month-old choice counts half, one tap moves a score only a little, and a topic you ignore teaches
nothing. Gemini offers about twice as many topics as are needed, in the same request, and the best
scored are written. Nothing is scraped less: it is ranked lower. **One topic in five is a wildcard**,
the one you have judged least, so the feed doesn't shrink to three subjects. Until you have tapped
or queued something, the topics come in Gemini's own order.

The ✅ Post buttons open X on your side, so the bot can't see those: only queued posts count.

`python learning.py` prints what it has learned, and how learned picks did next to wildcards. The
weights are constants at the top of the file; nothing changes them by itself. `state/learning.json`
is public and holds topic names, subjects and sources, for 90 days if you reacted and 14 if not.

To remove it: set `hot_posts.learning: false`, or delete `learning.py`, `tests/test_learning.py`,
`state/learning.json`, its `git add` line in `newsbot.yml` and the calls in `hot_posts.py`.

One topic is one message. Only the first message of a batch makes a sound.

## Where the topics come from

| Source | What is read |
|---|---|
| Reddit | The hot posts of 12 AI subreddits with 100+ upvotes or 50+ comments, at most 30 hours old, through Monid's free tier |
| X | Recent AI posts from five public lists plus worldwide trends through Monid. No PC, X session, or X developer account is needed. |

Gemini gets the hottest 30 threads and 40 posts, and picks topics people have feelings about,
not announcements or memes. It joins a Reddit thread and X posts on the same thing into one
topic. Reddit and X take turns, so neither fills the day. A thread or post isn't used again for
7 days, and the topics of the last 3 days are named so Gemini doesn't repeat them. A thread that
already gave a debate card is left out.

## How the posts are written

From what people said: the thread's opening post and comments, the posts on X and, if one of them
links to an article, that article. A topic with too little of this is skipped. The posts use the
same voice, machine-tell filter and judge as link detail packs. A draft is also dropped if it:

- claims first-hand experience ("I tested", "my team");
- shares eight words in a row with what someone wrote;
- uses a number that is not in the material;
- mentions Reddit or the thread.

What people say is a claim, not a fact, and some of it is wrong. Read the thread before you post.

## When they are sent

`per_day` is spread over `times_ist`: two every two hours from 04:00 to 22:00 IST. The bot runs about every 15
minutes, so a batch arrives within that long of its time. Posts missed earlier are caught up, at
most three a run. Two runs per time of day may try, so a bad hour can't use up the day's requests.

To send a batch now, run **AGI Pulse NewsBot** with mode `hot-now`. Mode `dry-run` prints one in
the run log and sends nothing. The log is public, so it shows the posts but not their X sources.

## Monid budget

Set `MONID_API_KEY` in GitHub Actions secrets. The paid reader uses Monid's account
balance. Use a dedicated low-balance key or workspace, keep automatic recharge off,
and check the minimum top-up before adding funds. Reading X requires no X login.
The separate X poster still uses your own login if you choose to queue a draft.

The five list IDs come from [AI Notes](https://github.com/swyxio/ai-notes),
[Awesome AI X](https://github.com/LichAmnesia/awesome-ai-x) and
[Rajesh’s lists](https://github.com/rajeshb62/rajesh62-x-lists). Replace them under
`hot_posts.x_lists` if a list goes quiet. Posts must be at most 24 hours old with
at least 30 engagement points (likes + 4 × replies + 3 × reposts). A trend needs
a supporting post or thread. External article URLs from Monid are never fetched.

The ten scans share 15 list pages and three trends pages. At $0.000556 per call, 18 calls/day cost about
$0.30 in 30 days. Each request specifies a maximum cost. The bot checks the
[lists](https://api.monid.ai/odp/offerings/everyinfra--~twitter~list_posts) and
[trends](https://api.monid.ai/odp/offerings/everyinfra--~twitter~trending) account
prices before spending and skips any endpoint that exceeds the limit.

Only the main branch can reserve paid reads. Before spending, Actions pushes the
slot’s maximum cost in millionths of a US dollar to `state/monid_x.json`. Retrying
the slot uses Reddit only. Failed reads stay reserved. The $0.40 cap resets each
calendar month in India. That is ₹50 at ₹125/USD, excluding tax, payment fees,
currency changes, other tools and the provider’s minimum deposit. Set
`hot_posts.monid_x: false` to turn off paid calls. Leave the ledger intact.

Use **monid-check** on main for a live source test with no Telegram delivery or
Gemini calls. It reserves six X calls ($0.003336) once per IST day within the
same cap and logs counts only. Normal previews, `--print` and `hot-now` skip paid X
reads.

## Free limits

- **Gemini:** one request to pick and one per topic, so about 30 a day. The two better models give
  20 each and reset at 13:30 IST (12:30 in summer). When both are used up a small backup model
  writes, and the message says so.
- **Monid:** 70 scheduled calls a day for the subreddits and up to 80 for threads, of 200. These Reddit endpoints are free and share Monid's workspace limits.

Reddit is reported to close its public API in March 2027, which could stop Monid too. Then the
posts come from X alone, and the bot tells you once a day.

## When a source is missing

The feed carries on with the other one. A short note says what is wrong, once a day: Monid found no eligible X posts or Reddit returned no threads.

## What is public

This repository and its run logs are public. `state/hot_posts.json` holds hashed links and the
short topic names. `state/state.json` holds the posts as sent to you, for two days, so the X poster
can post one. X links are saved without the author's handle. Comments, and usernames
are never saved or logged.

## Settings (`config.yaml`)

```yaml
hot_posts:
  enabled: true
  per_day: 20
  times_ist: ["04:00", "06:00", "08:00", "10:00", "12:00", "14:00", "16:00", "18:00", "20:00", "22:00"]
  reddit: true
  reddit_min_score: 100
  reddit_min_comments: 50
  reddit_max_age_hours: 30
  reddit_subreddits: [LocalLLaMA, ClaudeAI, OpenAI, ChatGPT, ...]
  monid_x: true
  x_lists: ["1585430245762441216", "2054086475990684084"]  # up to five
```

Seven subreddits rotate through each batch.

## Running locally

```bash
python hot_posts.py --print     # what could be picked now; no Gemini, nothing sent
python hot_posts.py --preview   # the posts Gemini would write (needs GEMINI_API_KEY); nothing sent
```

Local previews need `MONID_API_KEY` for Reddit. The default local preview does not spend on X.

## Removing it

Delete `hot_posts.py`, `tests/test_hot_posts.py`, `state/hot_posts.json` and this file, the
**What's hot** step, the `hot-now` and `dry-run` modes and the `git add state/hot_posts.json` line
in `newsbot.yml`, and the `hot_posts:` block in `config.yaml`. It borrows its comment reading and
draft checks from `debates.py` and its source reading from `trending.py`; those stay.

The **live-test** Actions mode on main reserves six X calls once per IST day. It allows one additional attempt if the daily delivery count is zero. It uses either source and sends one real Telegram batch that counts toward the daily target.
