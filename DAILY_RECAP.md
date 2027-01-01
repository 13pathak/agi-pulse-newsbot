# Daily recap video

> **Off since 2 January 2027.** It is made from the news the bot delivered, and the bot no longer
> sends any. Its steps are out of `newsbot.yml`.

Once a day the bot turns the strongest stories it delivered into one short, silent video
with captions, ready to upload to X. It arrives in Telegram with a ready-made X post.
Nothing is posted automatically.

```
 stories delivered since    ──►  top 5 by      ──►  Pillow draws    ──►  Telegram: video
 the last recap (state.json)     importance          the cards,           + X post with
                                                     ffmpeg encodes       [✅ Post on X]
```

## What you get

- **The video:** an opening card ("Today in AI · 5 stories in 50 seconds"), one card per
  story and a closing card. Each story card shows its rank, its category (announcement,
  research, policy, paper, open model or news), the headline, one sentence from the draft
  and the source. Story-style bars at the top show progress. Each card stays up for as long
  as it takes to read, 5 to 12 seconds, so a recap of five stories runs about 45–60 seconds.
  The video is 1080 × 1350 (4:5), H.264 with a silent sound track, and uses the same encoder
  settings as the podcast clips.
- **The caption:** the numbered headlines with their sources, and a reminder to check every
  line before you post.
- **The X post:** a second message with a post that lists as many headlines as fit in 280
  characters ("+ 2 more in the video"), links to each source and a **Post on X** button. The
  button fills in the text only. Download the video from Telegram and attach it in X yourself.

## Where the words come from

The text on screen is **your reviewed text**: the headline Gemini wrote for the draft, word
for word, and the sentence of the draft that adds most to it, such as a figure or a name. No
extra Gemini request is made, so the recap costs no quota.

- Stories the fact check doubted (under 50%) are left out, because burned-in text can't be
  corrected after posting.
- "Delivered" means the draft reached Telegram, not that you posted it. Check the caption
  list and remove the recap from your plans if it includes a story you decided not to run.
- No third-party pictures or footage are used, so there are no image rights to check.

## When it runs

The news run checks once every half hour. The first run at or after `recap.at_ist`
(21:00 IST by default, which is US morning) sends the recap. It covers the stories delivered
since the last recap, or the last 24 hours if none was sent, and never more than 36 hours.

- If fewer than `min_stories` (3) qualify, the recap waits and later runs that day try
  again. After midnight IST it starts over the next day.
- ffmpeg, the DejaVu fonts and Pillow are installed only on the run that makes the
  video, so other runs pay nothing. Installing takes under a minute (the podcast
  clips' install of the same tools does) and drawing the video about 20 seconds.
- `state/recap.json` remembers the day of the last recap. It is written only after
  Telegram accepts the video.
- A failure is logged and never fails the news run or keeps its state from being saved.

Stories delivered before this feature existed carry only a headline. They rank below
the others and appear without a detail line, so the first full recap is the day after
the update.

## Settings (`config.yaml` → `recap`)

| Setting | Default | Meaning |
|---|---|---|
| `enabled` | `true` | `false` turns the recap off |
| `at_ist` | `"21:00"` | earliest time (IST) for the day's recap |
| `stories` | `5` | stories in the video, best first |
| `min_stories` | `3` | wait for at least this many |
| `width`, `height` | `1080`, `1350` | `1080` × `1920` for full-screen vertical |
| `brand` | `"AI NEWS TODAY"` | small label at the top of every card |
| `handle` | `""` | your X handle, shown on the closing card |

Stories are ranked by the writing model's 1–10 importance, then by the decision model's
rating, then by delivery time.

## Testing

- **On GitHub:** Actions → AGI Pulse NewsBot → Run workflow → mode `recap-now`. It sends a
  recap of the last 24 hours to Telegram at once and leaves `state/recap.json` alone, so the
  evening recap still comes.
- **Locally:** render a file from a copy of the state, with nothing sent or saved. You need
  Pillow, ffmpeg (on the PATH, or `pip install imageio-ffmpeg`) and DejaVu Sans
  (`fonts-dejavu-core`, `pip install matplotlib`, or a folder in `RECAP_FONT_DIR`):

```bash
python daily_recap.py --out artifacts/recap.mp4
python -m pytest tests/test_daily_recap.py -q
```

## Removing the feature

1. Delete `daily_recap.py`, `requirements-recap.txt`, `DAILY_RECAP.md`,
   `tests/test_daily_recap.py` and `state/recap.json`.
2. In `.github/workflows/newsbot.yml`, remove the "Daily recap video" step, the `recap-now`
   option and its line in the "Run bot" step, and the `state/recap.json` line in "Save state".
3. Remove the `recap:` block from `config.yaml` and the Features bullet from `README.md`.
4. Optionally, in `newsbot.py`, shrink the `covered` entry back to `headline` and `ts`.
   The extra fields are harmless if left.
