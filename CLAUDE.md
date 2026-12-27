# AGI Pulse NewsBot

Picks AI news, drafts X posts with Gemini and sends them to Telegram, where the owner decides what gets posted. Read `docs/PRODUCT.md` before changing what a post says or how a message looks. `README.md` explains how ranking, queueing and delivery work.

## This repo is live

- `main` is production. cron-job.org starts `newsbot.yml` about every 15 minutes (the timing is set there, not in this repo), so a push is used by the next run. There is no staging.
- GitHub's own `schedule` trigger skipped most runs. Don't add it back.
- The bot commits `state/` to `main` many times a day. Run `git pull --rebase` right before every push, and never edit, reset or hand-merge files in `state/`.
- Never run `python newsbot.py` without a flag to test something: that is a real run. Use the safe modes below.
- Secrets exist only in GitHub Actions. Don't ask for them or write them to a file.

## Commands

```bash
pip install -r requirements.txt pytest
python -m pytest -q                      # offline: fake feeds, fake Gemini, fake Telegram
node --test tests/*.mjs                  # relay and desktop helper
python newsbot.py --inspect-candidates   # real feeds, no Gemini, no Telegram, nothing saved
python newsbot.py --check-feeds          # tests every source
```

On Windows set `PYTHONUTF8=1` first, or printing Chinese headlines crashes.

`gh workflow run newsbot.yml -f mode=dry-run` prints real drafts in the run log without sending or saving anything. It uses Gemini quota, so run it once, not in a loop.

## Where things are

| File | What it does |
|---|---|
| `newsbot.py` | sources, filtering, Gemini ranking, queue, Telegram delivery |
| `repeat_check.py` | leaves out a story already sent under another headline |
| `article_details.py` | takes and detail packs from the full article |
| `podcast_watch.py`, `podcast_moments.py`, `podcast_clips.py` | podcast episodes to subtitled clips |
| `arena_watch.py` | new number ones on Arena's leaderboards, added to the news queue |
| `launch_demos.py` | labs' new demo videos to one 20–60 second clip each |
| `pc_downloads.py` | the owner's PC downloads videos for clips; hand-off through a private draft release |
| `daily_recap.py`, `trending.py` | evening recap video, What's hot |
| `debates.py` | debate cards, and posts for the side the owner taps |
| `x_poster.py`, `x_signals.py` | the optional X queue and reader |
| `config.yaml` | every setting and source; change behaviour here before changing code |

## Rules for code

- A Telegram message must never go out twice. Retry only when the connection never opened, not after a timeout that Telegram may already have accepted.
- One failing step must not stop the state from being saved.
- Tests stay offline and use a fixed clock.
- A new feature goes in its own file with its own switch in `config.yaml`, so it can be removed cleanly. Before removing a feature, list what will be deleted.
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
