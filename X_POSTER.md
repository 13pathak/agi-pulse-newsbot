# X poster

Tap **🤖 Queue** under a news draft in Telegram to publish one post on X.
With `reply: false`, the optional reply stays in Telegram.

```
Telegram draft  ──tap 🤖 Queue B──►  relay (Cloudflare)  ──►  GitHub "X poster"
                                                               │ saves the tap
                                                               ▼
                                        next queued post, if a slot is free
                                                               │
                                 take B (with the picture) ◄───┘
```

- **Queue A / B / C** publishes the selected take with the current `thread_lead: take`
  setting. Without takes, **Queue for X** publishes the news summary alone.
- **Takes** and **detail pack** messages that arrive on their own get **🤖 Queue 1 / 2 / 3**:
  the numbered draft is posted on its own, with no reply. (Packs you ask for by sending
  the bot a link don't get Queue buttons.)
- **Debate posts** (DEBATES.md) get **🤖 Queue 1 / 2 / 3** too: that post goes out on its own.
- The daily **What's hot** message (TRENDING.md) gets a **🤖 Queue A / B / C** row above
  each topic's ✅ Post row: that topic's post is posted on its own, with no reply. Each
  topic is queued apart, so you can queue one post from each.
- The row turns into **⏳ Queued B for X · tap to undo**. Tap it to take the thread back.
  A thread waits at least 5 minutes after its tap, so an Undo in that time always wins.
  After that, Undo still works unless the thread is already being posted.
- Threads are posted oldest first, one at a time. The wait before each next post is a
  random number of minutes between `min_gap_minutes` and `max_gap_minutes` (15 and 40 by
  default), drawn fresh each time: say 22, then 37, then 16. Five taps at lunch become
  five posts over the next couple of hours, never on a fixed beat.
- When a thread is posted, its buttons change to **✅ On X ↗** and a quiet message links
  to it.
- The **Post on X** buttons are still there, so you can always post by hand instead.

## Queue from the notification

Telegram's notifications only offer **Reply** and **Mark as read**: a bot can't add its own
buttons there. So the bot treats a reply of just a take's letter as a Queue tap:

- Tap **Reply** on the notification, send `B` (or `N` for a draft without takes). The relay
  answers **⏳ Queueing B for X** at once.
- A reply from a notification quotes nothing, so the X poster takes the **newest news draft
  sent before your reply**. If a news run is still going, it waits for that run to finish
  first (up to 35 minutes), so it never picks the story before the one you meant.
- A message then names the story and the take, with **⏳ Queued B for X · tap to undo**.
  Check it: the usual 5 minutes for Undo apply.
- It refuses rather than guess: when one run sent several drafts together (it lists their
  headlines), when What's hot arrived after the draft (its topics use the same letters),
  when the draft has no such letter, or when it is too old or already done.
  Then swipe the draft in the chat to reply to it with the letter (that names it exactly),
  or tap its 🤖 Queue button.
- Numbered drafts (Takes and detail packs) and What's hot topics can't be picked from the
  notification: swipe-reply to the message with the number, or tap the button.

## How many are left today

Telegram shows the day's count (IST) in three places:

- under every new draft,
- in the quiet message after each Queue or Undo tap,
- in each "✅ Posted on X" message.

It reads like `🐦 X today: 27 of 30 posted · 2 queued · 1 slot left`. "Queued" counts toward
the day, so "slots left" is what you can still tap. With one slot left it says
**⚠️ 1 slot left**. With none it says **⛔ no slots left**: further taps wait until after
midnight IST, and may expire before then. The count under an older draft was right
when that draft arrived; the newest message is always current.

Each queued item uses one slot, even if you enable automatic replies later.

## How it posts without the paid API

It uses [twitter-cli](https://github.com/public-clis/twitter-cli) (open source, free).
twitter-cli sends the same requests X's own web page sends, signed in as you with the
login cookies from your browser. There's no developer account and no per-post fee.

**The risks:**

- **It's against [X's automation rules](https://help.x.com/en/rules-and-policies/x-automation).**
  X prohibits non-API automation and may permanently suspend the account regardless
  of the daily cap or spacing between posts.
- **It runs on GitHub's servers.** X watches data-centre addresses more closely than home
  connections. You chose this so your laptop doesn't need to stay on.
- **It breaks when X changes its site.** When that happens, nothing is posted: the poster
  pauses, tells you in Telegram, and keeps your queue. Update the
  `twitter-cli==` version in `requirements-xpost.txt` once a fixed release is out.
- **Pictures** in drafts are usually from the article or another outlet. Set
  `attach_picture: false` if you'd rather not post them.

## Setup (once, about 10 minutes)

1. **Copy your X login from Brave.** Open x.com in Brave, logged in to the account you
   post from. Press F12, then open **Application → Storage → Cookies →
   https://x.com**. Copy the values of `auth_token` and `ct0`. These two values are
   your login, so treat them like a password. Don't log out of X in that Brave
   profile: logging out ends this login too. If you need to log out, see "When X
   logs you out" below.
2. **Add them as repository secrets.** On GitHub, open the repository's **Settings →
   Secrets and variables → Actions → New repository secret**. Add `TWITTER_AUTH_TOKEN`
   with the `auth_token` value, and `TWITTER_CT0` with the `ct0` value.
3. **Update the relay.** In the Cloudflare dashboard, open the Worker, replace its code
   with the new `relay/worker.js` and deploy. The secrets and the token stay as they are.
4. **Let Telegram send button taps to the relay.** Open this address once in Brave, with
   your own values filled in (the same as in the
   [relay setup](ARTICLE_DETAILS.md#sending-links-from-telegram-one-time-setup), with
   `callback_query` added):

   ```
   https://api.telegram.org/bot<BOT_TOKEN>/setWebhook?url=<WORKER_ADDRESS>&secret_token=<WEBHOOK_SECRET>&allowed_updates=["message","callback_query"]
   ```

   The reply should be `"Webhook was set"`.
5. **Check the login from GitHub.** Open **Actions → X poster → Run workflow**, choose
   `check-login`, and run it. Telegram should say "logged in as @yourname from GitHub".
6. **Turn it on.** Set `enabled: true` under `x_posting:` in `config.yaml`. From the next
   news run, drafts arrive with Queue buttons.

## Settings (`config.yaml`, `x_posting`)

| Setting | Default | What it does |
|---|---|---|
| `enabled` | `false` | Queue buttons on news drafts, Takes, detail packs and What's hot, and the poster runs |
| `min_gap_minutes` | 15 | Shortest wait between two posts |
| `max_gap_minutes` | 40 | Longest wait. Each wait is a random value in between |
| `max_per_day` | 12 | The current configuration allows 30 threads per IST day. Extra threads wait or expire. |
| `max_age_hours` | 12 | A thread still queued after this is dropped as stale, and you're told |
| `reply` | `true` | Currently set to `false` to publish only the first post. Set to `true` to add the second part as a reply. |
| `attach_picture` | `true` | Attach the draft's picture to post 1 |
| `quiet_hours_ist` | `[]` | e.g. `["00:30", "07:00"]`: nothing is posted in that window (IST) |

## Never posted twice

A post can't be taken back, so the poster would rather miss one than post one twice:

- Before asking X, it saves a "posting" mark to the repository. If a run dies after
  that, the next run doesn't retry. It asks you to check your profile.
- If X's answer is unclear (a timeout or an empty reply), the thread is marked
  **⚠️ Check X** and isn't retried.
- When X clearly refused, nothing was posted. That covers a login error, a rate limit,
  or "this looks automated". The poster pauses (6 hours, or 3 for a rate limit), tells
  you once, and keeps the queue.

## When X logs you out

Telegram says **⏸ X poster paused** with X's reason. Log in to x.com in Brave again, copy
fresh `auth_token` and `ct0` values (setup steps 1–2), then run the workflow with
`check-login`. That clears the pause. Logging out of X anywhere you used that login, or
X ending the session from **Settings → Security → Sessions**, has the same effect.

## Trying it without posting

Run the workflow with `dry-run`. It shows what would be posted next and posts nothing.

## Files

- `x_poster.py` posts. `.github/workflows/x_post.yml` runs it, and records your taps.
- `state/x_approvals/`: one small file per Queue or Undo tap.
- `state/debate_drafts/`: one file per message of debate posts, deleted after two days.
- `state/x_posted.json`: what was posted, when the next post is due, and any pause.
- `state/state.json`, `x_drafts`: the text of each delivered thread, kept for two days.
