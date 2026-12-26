# Launch demos

When an AI lab or robot maker posts a video of something new working, the bot sends the best
20–60 seconds of it to Telegram as a clip, with a post ready for X. Nothing is posted
automatically.

```
 new uploads on      ──►  Gemini judges  ──►  Gemini watches the   ──►  Telegram: the clip
 the channels in          the titles          video and picks the       + a post to copy
 config.yaml                                  best 20–60 seconds        [✅ Post on X]
```

## What you get

One message per demo:

- **The clip:** up to 1080p, H.264, ready to upload to X. Vertical videos stay vertical.
- **The post:** straight news on what the clip shows, ending with "Video: OpenAI" (or whoever
  made it). Tap it to copy, or use **✅ Post on X**. The button fills in the text only, so attach
  the clip yourself.
- **The lab's handle,** if it is in `x_handles` in `config.yaml`.
- **Warnings, when there are any:** footage that isn't what it seems ("4x speed", "simulated", a
  clock on screen that jumps), a number the title, description and speech don't contain, or a post
  that was corrected on the second look.

The footage belongs to the lab. Keep the credit line.

## How a clip is chosen

1. **The watcher** (`launch_demos.py`, a step of every news run) gets each channel's latest
   uploads through the YouTube Data API. It keeps finished videos of up to `max_minutes` (15)
   from the last 48 hours. Each is judged once.
2. **Gemini judges the titles and descriptions.** Labs mostly post customer stories, adverts,
   tutorials and talks; those are rejected. A video showing something new working gets a score,
   and 7 or higher joins the queue.
3. **The best one starts a clip run,** within `max_per_day`, `max_per_channel` and
   `min_gap_minutes`. The gap is there because YouTube blocks bursts of downloads. A demo still
   waiting after two days is dropped.
4. **Gemini watches the video** and picks the stretch that best shows the thing working. If the
   video turns out to show nothing (only people talking, slides or logos), no message is sent.
5. **The clip is cut.** If someone speaks English in it, the edges move to whole sentences and
   subtitles are added, unless the video already has its own. If nobody speaks, the edges move to
   the nearest shot change. Music and other languages get no subtitles, because speech recognition
   would invent words; songs with dense lyrics can slip through. Subtitles are automatic, so check
   them, names above all.
6. **Gemini rewatches only the clip,** with the post and the speech beside it, and corrects clear
   mistakes. Demos are often sped up or shortened, so it also looks for signs of that, such as a
   clock on screen that jumps. If Gemini is busy, the message says the post wasn't checked.

The whole video is downloaded, not just the part needed: a partial download starts at the
nearest keyframe, which can be seconds away from the chosen moment.

## Sending a link yourself

Send the bot a YouTube link of up to `link_minutes` (8) and you get a demo clip, from any channel.
Longer links get [podcast moments](PODCAST_MOMENTS.md), as before. The bot's first reply says
"Watching the episode" in both cases.

## When something fails

- **YouTube refuses the download** (expired cookies): you still get the post, with a link to the
  right moment in the video. The cookies are the same `YT_COOKIES` secret the podcast clips use;
  see [YouTube cookies](PODCAST_MOMENTS.md#youtube-cookies-needed-on-github).
- **Gemini is busy:** a short message says so. Send the link to try again.

## Settings (`config.yaml` → `launch_demos`)

| Setting | Default | Meaning |
|---|---|---|
| `enabled` | `false` | `false` turns off the watcher and the handling of short links |
| `max_per_day` | `6` | clips per IST day, best score first |
| `max_per_channel` | `2` | of those, at most this many from one channel |
| `min_gap_minutes` | `45` | wait between two clips |
| `min_score` | `7` | Gemini's 1–10 score needed to qualify |
| `max_minutes` | `15` | longer uploads are skipped; keep it under the podcasts' 20 |
| `link_minutes` | `8` | links you send count as demos up to this length |
| `model` | `gemini-3.6-flash` | the Gemini model that watches the videos |
| `channels` | 22 | YouTube handles to watch |

xAI, Mistral, Qwen and World Labs are missing because no YouTube channel of theirs was found under
an obvious name. Add the handle if you know it.

## Testing

- **Channels and choices:** Actions → AGI Pulse NewsBot → Run workflow → `check-demos`. It lists
  every channel with its latest upload, then shows what the watcher would start. Nothing is
  started or saved.
- **One video, nothing sent:** `gh workflow run telegram.yml -f url=<link> -f mode=demo-print`,
  then read the run log.
- **One video to Telegram:** the same with `mode=demo`.
- **Offline:** `python -m pytest tests/test_launch_demos.py -q`

## Removing the feature

1. Delete `launch_demos.py`, `LAUNCH_DEMOS.md`, `tests/test_launch_demos.py` and
   `state/demos.json`.
2. In `.github/workflows/newsbot.yml`, remove the "Launch demos" step, the `check-demos` option and
   its line in the "Run bot" step, and the `state/demos.json` line in "Save state".
3. In `.github/workflows/telegram.yml`, remove the "Launch demos" lines (from the comment to the
   second `fi`).
4. Remove the `launch_demos:` block from `config.yaml`, and the entries in `README.md` and
   `CLAUDE.md`.
5. Optionally, in `podcast_clips.py`, remove the `whole` and `size` options. They are
   harmless if left.
