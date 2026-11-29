# Podcast moments (stage 1 of podcast clips)

Send the Telegram bot a YouTube link to an AI podcast or interview. A few minutes
later you get 3–5 moments of 30–90 seconds that would work as clips on X. Each one has:

- a clickable start–end time that opens the video at that point;
- the speaker and the key quote;
- a one-line reason it was picked, and a 1–10 score;
- a draft post with its own **✅ Post on X** button.

This stage doesn't download or cut anything yet. It shows whether the moments are
worth clipping. Later stages add a watchlist of channels, cut clips with subtitles,
and the PC fallback.

## How it works

- **Gemini watches the video from its YouTube link.** Google fetches the video, so
  YouTube never sees a download from GitHub's servers. This is why it works where the
  old caption-reading feature was blocked.
- **The YouTube Data API** (the `YOUTUBE_API_KEY` secret) supplies the title,
  channel, description and true length. Live, private and age-restricted videos are
  refused with a message.
- **Episodes are watched in 15-minute parts,** each a separate Gemini call at low
  resolution and one frame every 5 seconds, because talk shows need the sound, not the
  pixels. Short parts spread the picks across the episode and keep the times accurate.
  In a test with 45-minute parts, a time late in a part was 12 minutes off. Episodes
  over 4 hours are watched only up to 4 hours.
- **Every finalist is checked.** Gemini rewatches the moment with a minute either side
  and must find the point there, said by the guest and not the host. Its closer look
  sets the final times and quote. A moment that fails is dropped, and the message says
  how many were.
- **Only Gemini models are used.** A text-only fallback such as Cerebras can't see
  the video. The model is `VIDEO_GEMINI_MODEL` (repo variable) if it is set, then
  `podcast_model` in `config.yaml`, then the Gemini fallbacks. The news bot's main model comes last, because both features share one Gemini quota.
- **First-pass moments with unbelievable times are dropped.** That covers times past
  the end, outside the part watched, or shorter than 25 or longer than 100 seconds.
  Overlapping moments keep the higher score.
- **The closer look can pad a clip.** If it finds only the key line (often 10–20
  seconds), the clip is widened to about 45 seconds starting just before the line. The
  message marks these moments, because the edges are a guess: trim them when you cut.
- **Moments said by the host are dropped.** The closer look reports whether the
  speaker is the host. A speaker whose name matches a channel named after its host
  (Dwarkesh Patel, Lex Fridman) is also dropped. **Limit:** on a solo channel, where
  the channel owner is the one speaking, that second rule would drop every moment.
- **Sponsor reads are dropped.** The closer look reports ads, and ad wording such as
  "try it at", "brought to you by" or a product link is also caught in code.
- **Moments where neither look can name the speaker are dropped.** In testing, the
  unnamed speaker was always the host.
- **If the draft doesn't name the confirmed speaker, the moment is flagged.** So is a
  speaker who isn't in the title or description: in testing, that was someone the
  host only mentioned.

**Accuracy in testing** (two Dwarkesh Patel episodes, checked against their transcripts):
- Most moments start within about 5 seconds of the right spot. The same moment's start
  varied by up to about 15 seconds between runs, and results differ from run to run.
- Some clips open with the host's question before the guest's answer.
- Host monologues and ads were the main errors; both are now filtered.
- Expect 3–5 moments per episode.

**Times and quotes are Gemini's reading of the video.** Tap a time to check it before
you clip. Credit the show and link the full episode.

## Running it by hand

Go to **Actions → Telegram requests → Run workflow** and paste a YouTube link. The
optional `mode` setting:

- (empty): sends the moments to Telegram;
- `print`: prints them in the Actions log instead;
- `probe`: watches only the first part and logs Gemini's raw reply, the model used
  and how long it took. Use this to test a new model.

Locally, with `GEMINI_API_KEY` and `YOUTUBE_API_KEY` set:

```bash
python podcast_moments.py --url "https://www.youtube.com/watch?v=VIDEO_ID" --print
python -m pytest tests/test_podcast_moments.py -q
```

## Removing the feature

1. Delete `podcast_moments.py`, `PODCAST_MOMENTS.md` and `tests/test_podcast_moments.py`.
2. In `.github/workflows/telegram.yml`, make the step run only
   `python article_details.py --url "$DETAILS_URL"`.
3. Optionally, remove the YouTube reply text from `relay/worker.js`.
