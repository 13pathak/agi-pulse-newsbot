# Podcast moments and clips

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

## Video clips (stage 2)

After the moments message, the bot sends one MP4 per moment, ready to upload to X:

- It downloads only that part of the video, plus 15 seconds either side
  (`podcast_clips.py`, using yt-dlp).
- It transcribes the part with word timings (faster-whisper, `base.en`) and moves
  each edge to the nearest sentence boundary within 10 seconds.
- It burns in short subtitles and outputs 720p H.264 under Telegram's 50 MB limit.
- The caption carries the draft post, credits the show, and has **✅ Post on X** and
  **▶ At this point** buttons.
- Downloads usually take 5–70 seconds. Some stall, so a download that runs past
  4 minutes is started again once.
- The second look also shows Gemini the episode's first 90 seconds, so it can tell the
  host (who does the introduction) from the guest by face and voice. In testing this
  caught most host moments but not all.
- If the quote isn't clearly heard in the clip's own transcript, the caption says so.
  Every caption also says to check who is speaking, because the host is sometimes
  mistaken for the guest.

### YouTube cookies (only if your PC doesn't download)

Your PC downloads the videos ([PC downloads](PC_DOWNLOADS.md)), which needs no cookies. The rest of
this section matters only if you set `pc_downloads: enabled: false`.

YouTube refuses downloads from GitHub's servers ("Sign in to confirm you're not a
bot") unless the request carries cookies from a signed-in account. **Use a spare
Google account, never your main one:** heavy downloading can get an account flagged.

1. In Brave, open a **new private window** and sign in to YouTube with the spare account.
2. In the same tab, go to `https://www.youtube.com/robots.txt`.
3. Export the cookies for youtube.com with the **"Get cookies.txt LOCALLY"**
   extension. Avoid the similarly named "Get cookies.txt", which was removed from the
   Chrome Web Store as malware. The file must start with `# Netscape HTTP Cookie File`.
4. **Close the private window without signing out.** Using that session in a browser
   again makes YouTube rotate the cookies, and the export stops working.
5. On GitHub, go to the repo's **Settings → Secrets and variables → Actions → New
   repository secret**. Name it `YT_COOKIES` and paste the whole file.

**Without an extension:** do steps 1–2, then press F12 → **Network**, tick **Disable
cache** and press Ctrl+Shift+R. Click the plain `robots.txt` row (not the one with
⚙), find `cookie` under **Request headers** and copy its value. Close the private
window (step 4) and run `python yt_cookies.py`: it turns the copied header into a
cookies.txt and puts that back on the clipboard, printing only the cookie names.
Paste it into the secret as in step 5. If DevTools says "Provisional headers are
shown", the page came from the cache: reload with Disable cache ticked.

A private window matters because YouTube rotates the cookies of a session that keeps
being used, which breaks the exported copy. Closing the window leaves the session to
the bot alone, so the cookies last much longer.

The workflow writes the cookies to a private temporary file that is never printed,
uploaded or committed. When they expire, the bot says "No video clips: YouTube asked
to sign in" under the moments. Repeat the steps above to refresh them.

Without working cookies, the moments still arrive. Only the clips are skipped.

## Channel watchlist (stage 3)

New episodes from the channels in [`podcasts.yaml`](podcasts.yaml) are clipped
automatically, with no link needed. The watchlist runs as a step of every
main run, about every 15 minutes (`podcast_watch.py`):

1. **Find new uploads.** For each channel it gets the 5 latest uploads through the
   YouTube Data API (`YOUTUBE_API_KEY`). YouTube's robots.txt disallows the public
   channel feeds, so they aren't used. This costs about 16 quota units per run, under
   800 a day out of 10,000.
2. **Filter.** It keeps videos published in the last 48 hours that are at least 20
   minutes long and not live. Each video is judged only once.
3. **Judge.** One Gemini call reads the titles and descriptions and scores each video:
   is it an AI interview with a notable guest (a researcher, scientist, founder, or
   someone from a top lab), and how worth clipping is it, from 1 to 10.
4. **Start the clips.** The best episode scoring 7 or more starts the "Telegram
   requests" workflow with its link, so you get the moments and the clips exactly as if
   you had sent the link. Limits: 1 episode per run and 3 per IST day. Extras wait up to
   3 days.

All of these limits are settings in `podcasts.yaml`. To add a channel, add its
`@handle`, then run **Actions → AGI Pulse NewsBot → Run workflow → check-podcasts**,
which confirms that every handle is found and shows its latest upload. The watchlist
saves what it has seen in `state/podcasts.json`, which holds only video ids and
channel ids. Set `enabled: false` in `podcasts.yaml` to pause it.

## Running it by hand

Go to **Actions → Telegram requests → Run workflow** and paste a YouTube link. The
optional `mode` setting:

- (empty): sends the moments to Telegram;
- `print`: prints them in the Actions log instead;
- `probe`: watches only the first part and logs Gemini's raw reply, the model used
  and how long it took. Use this to test a new model.
- `clip:START-END` (seconds, e.g. `clip:1461-1527`): cuts that one clip on the runner
  and logs the download time, the transcript and how well the quote matched. Sends nothing.

Locally, with `GEMINI_API_KEY` and `YOUTUBE_API_KEY` set:

```bash
python podcast_moments.py --url "https://www.youtube.com/watch?v=VIDEO_ID" --print
python -m pytest tests/test_podcast_moments.py -q
```

## Removing the feature

1. Delete `podcast_moments.py`, `podcast_clips.py`, `requirements-clips.txt`,
   `PODCAST_MOMENTS.md`, `tests/test_podcast_moments.py`, `tests/test_podcast_clips.py`,
   `yt_cookies.py`, `tests/test_yt_cookies.py`
   and the `YT_COOKIES` secret. For the watchlist, also delete `podcast_watch.py`,
   `podcasts.yaml`, `tests/test_podcast_watch.py` and `state/podcasts.json`, and in
   `.github/workflows/newsbot.yml` remove the "Podcast watchlist" step, the
   `check-podcasts` option, `actions: write` and the `state/podcasts.json` line.
   To keep the moments but drop the clips, delete only the clip files and remove the
   three clip steps and `--clips` from the workflow.
2. In `.github/workflows/telegram.yml`, remove the three clip steps and make the step run only
   `python article_details.py --url "$DETAILS_URL"`.
3. Optionally, remove the YouTube reply text from `relay/worker.js`.
