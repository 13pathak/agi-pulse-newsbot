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

## The writing voice

The aim is drafts that read as written by a person, and that do not all look alike. What's hot
and debate posts use the same voice and filters.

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
❔ that the model is unsure. It is left out for stories that are not launches.

## When a pack is made

**On request, for any link.** Send the link to the bot in Telegram. The bot answers
at once ("⏳ Reading the article") and the pack follows as soon as it is written,
usually within a minute or two. This does not wait for the main run:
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

## Removing it

`article_details.py` also holds the writing voice, the filters and the page reader that
`hot_posts.py`, `debates.py` and `launch_demos.py` use, so the file stays. To stop packs, remove the
`details` job from `.github/workflows/telegram.yml` and the link handling in `relay/worker.js`.
