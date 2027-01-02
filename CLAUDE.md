# AGI Pulse NewsBot

Finds what people are talking about in AI on Reddit and X, drafts posts about it with Gemini and sends them to Telegram, about 20 a day. The owner decides what gets posted. It sends no news, by the owner's decision. Read `docs/PRODUCT.md` before changing what a post says or how a message looks. `HOT_POSTS.md` explains how topics are found, written and sent.

## This repo is live

- `main` is production. cron-job.org starts `newsbot.yml` about every 15 minutes (the timing is set there, not in this repo), so a push is used by the next run. There is no staging.
- GitHub's own `schedule` trigger skipped most runs. Don't add it back.
- The bot commits `state/` to `main` many times a day. Run `git pull --rebase` right before every push, and never edit, reset or hand-merge files in `state/`.
- Never run `python hot_posts.py` or `python debates.py` without a flag, or with `--force`, to test something: that is a real run. Use the safe modes below.
- Secrets exist only in GitHub Actions. Don't ask for them or write them to a file.

## Commands

```bash
pip install -r requirements.txt pytest
python -m pytest -q                      # offline: fake Reddit, X, Gemini and Telegram
node --test tests/*.mjs                  # relay and desktop helper
python hot_posts.py --print              # what could be picked now; no Gemini, no Telegram, nothing saved
```

On Windows set `PYTHONUTF8=1` first, or printing emoji and Chinese posts crashes. `--print` needs `MONID_API_KEY` for Reddit, which exists only in GitHub Actions, so on the owner's PC it finds nothing: use the dry run. Neither reads X: paid X reads happen only in scheduled batches, `live-test` and `monid-check`.

`gh workflow run newsbot.yml -f mode=dry-run` prints one real batch in the run log without sending or saving anything. It uses Gemini quota, so run it once, not in a loop. Add `--ref <branch>` to try a change before it is on `main`.

## Where things are

| File | What it does |
|---|---|
| `hot_posts.py` | What's hot: picks topics from Reddit and X, writes and sends the posts |
| `trending.py` | reads Reddit through Monid's free tier; shared |
| `hot_feedback.py`, `learning.py` | the feedback buttons under a topic, and what the bot learns from them and from queued posts |
| `monid_x.py` | reads public X lists and trends through Monid, within a monthly budget (`HOT_POSTS.md`) |
| `newsbot.py` | shared helpers: settings, state, Gemini calls, Telegram sending |
| `article_details.py` | detail packs for a link; the voice and the draft checks everything uses |
| `podcast_watch.py`, `podcast_moments.py`, `podcast_clips.py` | podcast episodes to subtitled clips |
| `launch_demos.py` | labs' new demo videos to one 20–60 second clip each |
| `pc_downloads.py` | the owner's PC downloads videos for clips; hand-off through a private draft release |
| `debates.py` | debate cards, and posts for the side the owner taps |
| `x_poster.py` | posts what the owner queues |
| `config.yaml` | every setting; change behaviour here before changing code |

## Rules for code

- A Telegram message must never go out twice. Retry only when the connection never opened, not after a timeout that Telegram may already have accepted.
- One failing step must not stop the state from being saved.
- Tests stay offline and use a fixed clock.
- A new feature goes in its own file with its own switch in `config.yaml`, so it can be removed cleanly. Before removing a feature, list what will be deleted.
- The repo and its run logs are public. Never log or save people's comments, handles or the owner's X timeline.
- Stay on free tiers. Ask before adding anything that costs money.

## Working for the owner

These apply when you work for the owner (GitHub `13pathak`). Anyone else: use a branch and open a pull request.

- When work is done and tests pass, commit and push to `main` without asking.
- If the next step is obvious and reversible, do it. Ask only before deleting, publishing, spending money, or a real design choice.
- Commits credit the owner only. No `Co-Authored-By: Claude`, "Generated with" or session-link lines. If `git config user.name` says `Claude`, as in cloud sessions, run this before the first commit:

  ```bash
  git config user.name "Ram Krishan Pathak"
  git config user.email "229026118+13pathak@users.noreply.github.com"
  ```
