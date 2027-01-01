# AGI Pulse NewsBot

It finds what people are talking about in AI on **Reddit and X**, drafts posts about it with Google Gemini, and sends them to Telegram, about 12 a day. You decide what gets posted. Despite the name, it no longer sends news: that was removed on 2 January 2027.

```
 AI subreddits (Monid)   ──►  Gemini picks the   ──►  posts written from   ──►  Telegram
 public X lists and           topics people           what people said          [🤖 Queue A B C]
 trends (Monid)               care about                                        [✅ Post on X] [💬 Thread]
```

## What it sends

- **What's hot:** about 12 topics a day from Reddit and X only, two at each of six times. Each is one message: what people are saying, three posts to copy, post or queue, and links to the threads ([details](HOT_POSTS.md)). Monid reads public X lists and trends in Actions. The reader needs no PC or X login.
- **Debates (pilot):** once a day, up to three arguments people are having about AI on Hacker News and Reddit. Tap a side or reply with your own line, and three posts that argue it arrive ([details](DEBATES.md)).
- **Launch demos:** when an AI lab or robot maker posts a video of something new working, the best 20–60 seconds arrive as a clip with a draft post ([details](LAUNCH_DEMOS.md)).
- **Podcast clips:** new AI episodes from a channel watchlist, or any YouTube link you send, become 3–5 subtitled clips with draft posts ([details](PODCAST_MOMENTS.md)).
- **Detail packs:** send the bot any article link to get its facts, figures, charts and five drafts ([details](ARTICLE_DETAILS.md)).

Nothing is posted that you didn't pick. With the optional **X poster**, 🤖 Queue posts a draft for you through your own X login, spaced out over the day. It's against X's rules and the account can be restricted ([details and setup](X_POSTER.md)). The optional [Brave/Chrome/Edge helper](desktop/x-tab-reuse/README.md) reuses an open X tab when you post by hand.

Switched off, because both are made from news: the [daily recap video](DAILY_RECAP.md) and [Arena leaderboards](ARENA.md).

Reddit reads use Monid’s free endpoints. Public X reads cost about $0.30 for 30 days, with a $0.40 monthly application budget ([costs and checks](HOT_POSTS.md#monid-budget)).

## The decision model

`decision_model` (Gemini Decision 2) does not write. It reads the material next to the drafts and returns a probability for each question asked: does a draft state a claim as a fact, can a stranger follow it, how human does it read, how would your followers respond, and would they mute it. The best drafts are kept. If a request fails, the drafts keep the order they were written in.

## Setup

### 1. Gemini API key
Create a key at [Google AI Studio](https://aistudio.google.com) (**Get API key → Create API key**). A dedicated project keeps this bot's free quota separate from other uses.

### 2. Telegram bot
1. In Telegram, message **@BotFather**, send `/newbot`, and copy the **token**.
2. Send any message to the new bot.
3. Open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy the `chat.id` value. This is the **chat ID**.

### 3. Repository and secrets
1. Fork or copy this repository. A **public** repository gets unlimited free GitHub Actions minutes; a private one is limited to 2,000 minutes a month on the free plan, which this schedule can exceed.
2. Under **Settings → Secrets and variables → Actions**, add:

| Secret | Value |
|---|---|
| `GEMINI_API_KEY` | Gemini API key |
| `TELEGRAM_BOT_TOKEN` | Telegram bot token |
| `TELEGRAM_CHAT_ID` | Telegram chat ID |
| `MONID_API_KEY` | [Monid](https://app.monid.ai/access/api-keys) key for free Reddit reads and funded X reads |
| `CEREBRAS_API_KEY` | Optional. A [Cerebras](https://cloud.cerebras.ai) API key, used only when every Gemini model is busy. |

Optionally, add a repository **variable** `GEMINI_MODEL` to override the model in `config.yaml`.

### 4. Scheduling
GitHub's built-in `schedule` trigger runs on a best-effort basis and often skips slots, so the workflow is started from outside through the GitHub API. Any cron service works; [cron-job.org](https://cron-job.org) is free.

1. Create a fine-grained personal access token limited to this repository, with **Actions: Read and write** permission.
2. Create a cron job (for example every 15 minutes) that sends:

```
POST https://api.github.com/repos/<OWNER>/<REPO>/actions/workflows/newsbot.yml/dispatches

Authorization: Bearer <TOKEN>
Accept: application/vnd.github+json
X-GitHub-Api-Version: 2022-11-28
Content-Type: application/json

{"ref":"main","inputs":{"mode":"normal"}}
```

A `204 No Content` response means the run started.

### 5. Verify
From the **Actions** tab, run the **AGI Pulse NewsBot** workflow manually:

| Mode | What it does |
|---|---|
| `dry-run` | Prints one batch of What's hot posts in the run log; sends and saves nothing |
| `hot-now` | Sends one batch of What's hot posts now |
| `debates-now` | Sends new debate cards now |
| `check-podcasts` / `check-demos` | Tests that every YouTube channel is found |
| `normal` | What the timer starts: everything that is due |

## Configuration

All settings live in [`config.yaml`](config.yaml), each with a comment. The ones to know:

| Setting | What it does |
|---|---|
| `hot_posts` | How many topics a day, when, and which subreddits |
| `settings.account_profile` | Who follows the account and what they respond to. Gemini reads it when it picks topics and ranks drafts |
| `settings.takes_voice` | Replaces the built-in writing voice |
| `settings.gemini_model`, `gemini_fallback_models` | The writing model, and what is tried when it is busy, used up or retired |
| `debates`, `launch_demos`, `pc_downloads`, `x_posting` | One switch and its settings per feature |

## Running locally

```bash
pip install -r requirements.txt pytest
python -m pytest -q             # offline: fake Gemini, Reddit, X and Telegram
node --test tests/*.mjs
python hot_posts.py --print     # what could be picked now; no Gemini, nothing sent
```

## Project structure

```
hot_posts.py                  What's hot: topics from Reddit and X, and the posts about them (HOT_POSTS.md)
monid_x.py                    public X lists and trends, with budget reservations
trending.py                   Reddit and shared Monid helpers
x_signals.py                  optional legacy reader for local use
debates.py                    daily debate cards, and posts for the side you pick (DEBATES.md)
article_details.py            detail packs, and the voice and checks every draft goes through
launch_demos.py               clips of labs' demo videos (LAUNCH_DEMOS.md)
podcast_*.py                  podcast episodes to subtitled clips (PODCAST_MOMENTS.md)
pc_downloads.py               your PC downloads the videos for clips (PC_DOWNLOADS.md)
x_poster.py                   posts the drafts you queue (X_POSTER.md)
newsbot.py                    shared helpers: settings, state, Gemini, Telegram
arena_watch.py, daily_recap.py, repeat_check.py   switched off with the news
relay/worker.js               Telegram to GitHub, on Cloudflare
config.yaml                   every setting
state/                        what was sent and queued (committed by the workflows; don't edit)
```

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Fewer topics than usual | Quiet day, or Gemini was busy. Later runs catch up, three at a time. |
| Only Reddit topics | Check the Monid wallet, X list activity and the budget reservation step. |
| "Written by a small backup model" | Gemini's two better models used up their free requests. They reset at 13:30 IST (12:30 in summer). |
| `r/… skipped` in the log | Monid sometimes answers 404 for a subreddit that exists. The others carry on. |
| `model … not found` | Google retired a model. Update `gemini_fallback_models` from the [models page](https://aistudio.google.com/docs/models). |
| No runs at all | Check the external cron job and that its access token hasn't expired. |

## Before you post

People's claims are not checked facts. Read the thread, check the claim the message names, and make the post yours.

### X Original Content Rewards

As checked on 7 November 2026, [X's guidance](https://help.x.com/en/using-x/original-content-rewards) values substantive personal commentary over minimal rewrites or aggregation. It excludes content created or posted through automation, and discourages repeated engagement solicitation. The bot is therefore an editorial aid, not a rewards-eligibility solution. Prompt changes or manually clicking Post do not establish eligibility. Current entry criteria include 500 **verified** followers, 500,000 verified-user Home Timeline impressions over 90 days and a qualifying subscription, among other conditions; acceptance is not guaranteed.
