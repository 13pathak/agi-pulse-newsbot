# Detail packs

A detail pack turns one full article into material you can post: the facts and
figures below the headline, five draft posts built around them, and the charts
or pictures from inside the article.

## What arrives in Telegram

1. **The article's pictures** (up to four), as an album. Gemini looks at the
   pictures inside the article body and keeps charts, tables, diagrams,
   screenshots and informative photos; decorative art is left out. If the article
   has no usable picture, its preview image is sent instead.
2. **One message** with:
   - 5–6 details worth posting (prices, benchmark scores, limits, dates), lettered
     A, B, C…, each with its own **✅ Post A on X** button that posts the detail as is;
   - 5 drafts under 280 characters, all opinion takes anchored in a specific detail,
     each with its own **✅ Post on X** button and a note saying which picture
     goes with it;
   - one claim to verify, and a **📖 Read article** button.

The "Post on X" button can only pre-fill text. To use a picture, save it from
Telegram and attach it to the post yourself. The pictures belong to the
publisher: credit them (for example "Chart: Anthropic") and reuse them at your
own judgement.

## Takes for every other story, as a thread

With `takes_for_all_stories: true`, each news draft that does not get a full pack
arrives together with three opinion takes written from the full article, in **one
Telegram message laid out as an X thread**:

- **1/ Your post**: the three takes, A to C. Each carries the news, so it stands on
  its own. Tap one to copy it, or tap **✅ Post A/B/C on X** to open X with it filled in.
- **2/ Reply**: the straight news summary, if you want to add it, plus up to three
  facts from the article for a further reply.
- Every post and fact is tap-to-copy text (shown in monospace), so you can take any of
  them in any order.
- The editor note, the claim to check and the launch checklist, as before.
- **📝 Long version** (stories with importance of at least `long_post_min_importance`,
  7, which is every story): one post of 600–1,000 characters to post on its own instead of the thread. It
  opens with the news and your view, since only the first lines show before "Show
  more", then gives two or three details and what is missing. Posts over 280
  characters need X Premium.

Your take leads because X's open-source For You ranking
([xai-org/x-algorithm](https://github.com/xai-org/x-algorithm), `home-mixer/params/param.rs`)
weighs replies, quotes, DM shares and copied links far above likes, and also counts time
spent reading. A point of view earns those; a headline mostly gets scrolled past.
Set `thread_lead: news` in `config.yaml` to put the news summary first again.

The long version exists for the same reason. Only the first post of a thread can reach
people who don't follow you: X drops replies from accounts a reader doesn't follow
before ranking, and shows one post per conversation. Time spent on a post counts, and
since October 2026 X favours posts read all the way through. So one long post can earn
more reach than a thread, if it holds attention to the end. Gemini writes two versions
in the same request as the takes, and the first that passes keeps it: 500–1,100
characters, only numbers from the article, and none of the machine-written patterns
below. No extra Gemini request is made. Takes written from a summary get no long
version.

**Copied wording.** X labels groups of posts with near-identical text `COPYPASTA_SPAM`
and ranks them lower (`botmaker-rules/scarecrow/bot/BBQDuplicateTextProd.bot` in the same
repository). Copying a sentence from the press release is how many accounts end up
posting the same words. So the prompts ask for the writer's own words, and the bot
checks every draft for 8 or more words in a row taken from the article
(`COPIED_RUN`). Words inside quotation marks don't count, so quoting someone or giving a
paper's full title in quotes is fine.

- a take that copies is dropped if at least two others are left; otherwise it is
  shown last, marked **✏️ reword**;
- a long version that copies is used only if the other one fails, and is marked
  **✏️ reword**;
- a fact that copies is shown with **✏️ reword**;
- the news post gets the same note when it copies the story's title or summary.

An X posting link can fill only one post, and a reply needs the ID of a published
post, which the bot cannot know without the X API. So the thread is put together by
hand: tap a post in Telegram to copy it, paste it into X, then tap **+** in X's
composer for the next one.

- The takes are written by the news run just before it sends the draft: one attempt,
  waited on for at most 210 seconds (`THREAD_TAKES_WAIT`). Inside this attempt the
  first Gemini model gets one try instead of two, so a slow reply (a 90-second
  timeout) moves straight on to a backup model while there is still time for it to
  answer. When every model refuses at once (a per-minute quota, which clears within a
  minute), it waits 45 seconds, then 60, and tries again, as long as at least 45
  seconds of the wait are left for Gemini to answer. One run waits at most 360 seconds in all (`THREAD_RUN_BUDGET`) over its
  drafts, so several slow stories can't push the run past its time limit. If the
  takes cannot be written in time (Gemini busy, an error), the news draft goes out on
  its own as before and the takes follow as a separate **💭 Takes** message from the
  next workflow step, which retries.
- A story never waits on its takes and is never lost over them: if Telegram refuses
  the combined message, the news draft is sent alone and its takes follow separately.
- If the message would pass Telegram's 4,096-character limit, the facts are left
  out; if it is still too long, the news draft goes alone.
- With a picture, the message is too long for a photo caption (1,024 characters), so
  the picture is shown as a large link preview at the top of the same message: each
  story is one message. Tap the preview to open the picture full size and save it.
  Telegram fetches the picture itself; if it refuses it, the text goes out without
  it, and if Telegram can't load it, the message simply has no preview. Short drafts
  still come as a photo with the draft as its caption.
- Official stories below the pack threshold, or past the daily pack limit, get
  takes in the thread instead of a pack. Stories that get a full pack still receive it as separate
  messages after the news draft: a pack (pictures, 5–6 details and 5 drafts) is too
  much for one message.
- If the article cannot be read (paywall, login, browser-only page), the takes are
  written from the feed's summary and the message says so. Treat those as thinner.
- At most `takes_max_per_day` (50) per IST day. Each one is two extra Gemini
  requests: one to write the drafts and one to pick the best.
- Set `takes_for_all_stories: false` to turn this off and keep only the packs.

## The writing voice

The aim is drafts that read as written by a person, and that do not all look alike.

- **Tone.** Measured and critical (the obvious question a sensible reader would ask,
  or what is unproven, missing or hard) or plainly neutral. Never sarcastic, jokey
  or excited. To change it, set `takes_voice` in `config.yaml`; the built-in wording
  is `DEFAULT_VOICE` in `article_details.py`.
- **Context.** Every draft must contain the news itself (who did what, with the key
  figure), so it makes sense on X to someone who has not seen the story. Drafts that
  name nobody and nothing from the article are ranked last.
- **Different shapes.** Each pack draws a fresh mix from eight shapes (news then a
  doubt, question first, view first, one sentence, comparison, what is missing,
  concede then object, who it affects) and three lengths, so a day's posts do not
  share one template. They are `SHAPES` and `LENGTHS` in `article_details.py`.
- **Machine tells are filtered out.** Drafts are checked against over 100 stock
  words and phrases ("signals", "landscape", "the future of", "honestly" and so
  on) and against patterns such as long dashes, semicolons, lists of three, "not
  just X" contrasts, "The catch?" openers and -ing openers. A draft with any of
  them is discarded when at least two clean drafts remain. The lists are
  `TELL_WORDS` and `TELL_PATTERNS`.
- **No reply bait.** X labels posts that fish for replies, shares or clicks, and
  public readings of its ranking code say such a post may lose the points for its
  predicted replies. Takes never ask readers to reply, share, like, follow or click,
  and never end on a question; a question may only open a post. Drafts that end on
  "?" or contain phrases such as "Thoughts?", "Agree?", "let me know" or "repost if
  you" are discarded the same way (`REPLY_BAIT`).
- **A second pass picks the best.** Gemini writes four more drafts than are needed.
  A second Gemini request scores the survivors, and the top three (takes) or five
  (packs) are kept. That request goes to the model named in `decision_model`
  (`gemini-decision-2`), which does not write: it returns a probability for each
  question. It reads the article next to the drafts and answers six questions
  per draft: are its facts supported by the article, is the news clear, how human
  does it read, how would the account's followers respond (replies, quotes, sending
  it on, reading to the end), does it make a point most other accounts posting the
  story would not, and would a follower tap "not interested" or mute. Drafts with
  unsupported facts are ranked last, then unclear ones; the rest are ordered by
  human + response + 2 × distinct − 4 × turn-off. These follow X's ranking: near-
  identical posts are spread apart in a reader's feed, and "not interested" and mute
  weigh about −56 and −59 against +0.7 for a like. The response score is a guess
  from the wording and from `account_profile` in `config.yaml`: the model has no
  engagement data from X. If that model fails or `decision_model` is empty, the writing model judges
  instead, without the fact check. If that fails too, the first-pass order is
  used. Set `takes_judge: false` to skip the second pass.

## Launch checklist

When the decision model judges the drafts, the same request asks whether the
article is about a launch. If it is, the message ends with a line such as:

`🧾 In the article: ✅ price stated · ❌ available now · ❔ independent test cited · ❌ benchmark method given`

✅ means the article says so (70% or more), ❌ that it does not (30% or less) and
❔ that the model is unsure. It is left out for stories that are not launches and
for takes written from a summary.

## Paywalled and blocked pages

Takes and packs are written from the full article. When several outlets covered
the story and the first page cannot be read (a paywall, a login or a block), the
next outlet's page is tried, up to three more. Only if none can be read are takes
written from the feed summary, and the message says so.

## When a pack is made

**Automatically (off by default).** With `details_min_importance` set in `config.yaml`,
when the news bot delivers a draft that includes an official source (the
`category: primary` feeds) and scored at least that much, a pack for that official
article follows in the same run, as a separate message instead of the thread. At most `details_max_per_day` (6) per IST day, never during quiet hours (if any are set), and
never twice for the same article.

**On request, for any link.** Send the link to the bot in Telegram. The bot answers
at once ("⏳ Reading the article") and the pack follows as soon as it is written,
usually within a minute or two. This does not wait for the half-hourly news run:
each link starts its own run of the separate **Telegram requests** workflow. It
needs the one-time relay setup below.

Without the relay, the same thing works by hand: **Actions → Telegram requests →
Run workflow**, paste the article link into `url`. This also works from the GitHub
mobile app.

## Sending links from Telegram: one-time setup

GitHub Actions cannot listen to Telegram, so a small relay passes each message on.
It is `relay/worker.js`, run as a Cloudflare Worker (free plan, no card needed). It
holds no bot token: it only starts the workflow and answers Telegram.

1. **GitHub token.** Create a fine-grained personal access token limited to this
   repository with **Actions: Read and write** (the same kind as the one used by
   the cron-job.org timer; a separate token is easier to revoke).
2. **Worker.** At [dash.cloudflare.com](https://dash.cloudflare.com), create a
   Worker (the "Hello World" starter), replace its code with the contents of
   `relay/worker.js` and deploy. Copy its address (`https://<name>.<you>.workers.dev`).
3. **Worker secrets.** In the Worker's settings, under variables and secrets, add:

   | Name | Value |
   |---|---|
   | `GITHUB_TOKEN` | the token from step 1 |
   | `GITHUB_REPO` | `<owner>/<repo>`, e.g. `13pathak/agi-pulse-newsbot` |
   | `TELEGRAM_CHAT_ID` | the same chat ID the bot already uses |
   | `WEBHOOK_SECRET` | any long random string of letters and digits you make up |

4. **Point Telegram at the Worker.** Open this address once in a browser, with your
   own values filled in:

   ```
   https://api.telegram.org/bot<BOT_TOKEN>/setWebhook?url=<WORKER_ADDRESS>&secret_token=<WEBHOOK_SECRET>&allowed_updates=["message","callback_query"]
   ```

   The reply should be `"Webhook was set"`. Keep the `allowed_updates` part: without
   it Telegram keeps delivering button presses only, and links are never seen.
   `callback_query` is for the X poster's Queue buttons ([X_POSTER.md](X_POSTER.md)).
5. Send the bot a link. It should answer within a second or two.

Only messages from your chat are acted on; anyone else gets no reply. Requests
without the right `WEBHOOK_SECRET` are refused.

**To undo:** open `https://api.telegram.org/bot<BOT_TOKEN>/deleteWebhook` and delete
the Worker.

**If nothing happens:** `https://api.telegram.org/bot<BOT_TOKEN>/getWebhookInfo`
shows the last delivery error. A "Could not start the run" reply means the GitHub
token is wrong, expired or lacks the Actions permission.

## Accuracy checks and limits

- **Numbers are checked against the article text.** A draft whose number appears
  nowhere in the text is removed, unless it is tied to a chart that is being sent;
  those drafts are kept and labelled "number read from a chart, verify".
  Chinese units keep their value: 86万 in the article supports "860,000" in a draft.
- **Charts drawn by the page itself cannot be sent.** Some sites (Anthropic's among
  them) build charts from page code instead of image files. Their benchmark
  *tables* are still read as text, so the numbers reach the drafts, but there is no
  chart picture to attach; take a screenshot yourself if you want one.
- **Some pages cannot be read**: paywalls, logins, and pages that only render in a
  browser. Nothing is bypassed; a requested pack reports the failure in Telegram,
  an automatic one is skipped and logged.
- **It is two extra Gemini requests per pack**: one to write (with up to six
  pictures attached) and one to pick the best drafts.
- Opinion drafts are suggestions for a take, never invented personal experience.
  Read the article and make the post your own.

## Local commands

```bash
python article_details.py --url "https://example.com/article" --extract-only
python article_details.py --url "https://example.com/article" --print
python -m pytest tests/test_article_details.py -q
```

`--extract-only` shows the text and pictures that were read and needs no keys.
`--print` needs `GEMINI_API_KEY`. Without `--print`, the pack is sent to Telegram
(`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`).

## State

The news bot's `state/state.json` gains three small entries: `details_queue`
(official articles waiting for a pack), `details_done` (article links already
handled, kept 14 days) and `details_daily` (today's count).

## Turning it off or removing it

Automatic packs are off unless `details_min_importance` is set in `config.yaml`.

To remove the feature: delete `article_details.py`, `tests/test_article_details.py`
and this file; remove the **Detail packs for official stories** step from
`.github/workflows/newsbot.yml` and the `details` job from
`.github/workflows/telegram.yml`; and remove `queue_details` (the function and its
one call) from `newsbot.py`. The relay (`relay/worker.js`) only serves this
feature: delete the webhook and the Worker as described above.
