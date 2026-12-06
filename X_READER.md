# X reader

What's hot can also use **your own X timeline and the AI trends X shows you**. The X
reader runs on your PC twice a day. It opens X in a browser window of its own, logged in
to your account, reads Home and Explore like a person would, and keeps a short summary.
The 18:00 What's hot run on GitHub Actions reads that summary:

- **Links shared on your timeline** become candidates. A link shared by several accounts
  you follow ranks higher.
- **Hacker News and Hugging Face topics that are also on your timeline** are marked as
  such, so Gemini knows people you follow are discussing them.
- **What people are saying without a link**, and the **AI trends** X shows you, tell
  Gemini what's hot on X today. They are context for the pick, not facts to post.

The posts themselves are still written from the linked page, never from a post alone. A
link whose page can't be read is skipped, just like a Hacker News title.

The reader is read-only: it never posts, likes, follows or sends messages.

## Why it works this way

The reader is built to avoid getting your account flagged, and to keep working when X
changes things.

- **Your PC, not GitHub.** GitHub's servers share data-centre addresses that X watches
  closely. The reader uses your home connection, the same one your own browsing uses.
- **A real browser, not an API library.** Libraries such as twikit reproduce X's private
  API and sign each request themselves. X changes those details often. twikit's last
  release has failed on every request since March 2026, and its fixes sit unmerged. The
  reader instead drives your installed Brave (Edge if Brave isn't found), and X's own
  page makes every request. Nothing is signed or copied, so nothing breaks when X
  rotates its endpoints.
- **Reads what X's pages load.** The reader keeps the data X's own pages fetch while it
  scrolls. It looks for anything shaped like a post or a trend rather than following
  fixed paths through the data. If X moves things around so that nothing is found, the
  run says so (see Troubleshooting) instead of quietly sending nothing.
- **Little, like a person.**
  - It reads twice a day at random minutes, scrolling a few screens of each Home tab and
    two Explore pages, for about two minutes.
  - The window is a normal one, placed off screen. A headless browser is easier for a
    site to tell apart from a person.
  - It doesn't announce itself as automated.
- **Its own session.** It has its own browser profile, so it appears under
  Settings → Security → Sessions on X as a separate device. Ending that session there
  logs out only the reader. Logging out of X in your own Brave doesn't affect it.

No reader is risk-free. Reading your own timeline from your own connection twice a day is
about as quiet as automation gets, but it is still against X's rules. If you'd rather not
risk your main account, log the reader in to a spare account that follows the same
people. Its Following tab will match yours, and its "For you" trends take a few days to
learn the topic.

## What leaves your PC

A summary of at most 40 KB. It holds:

- up to 25 links, each with how many accounts shared it, their handles, like and repost
  counts, and a 200-character snippet;
- up to 10 snippets of AI posts without a link;
- up to 15 AI trends.

Posts from protected accounts and ads are left out. The summary is stored in two places:

- **On your PC:** `%LOCALAPPDATA%\agi-pulse-newsbot\x_signals.json`.
- **On GitHub:** the repository secret **X_SIGNALS**. Secrets are encrypted, and GitHub
  masks them in the public run logs. What's hot logs only counts from it and never
  writes it into `state/`. As with every topic, the link of a topic it sends is
  remembered in the public `state/trending.json`.

The browser profile holds the X login. It lives in `%LOCALAPPDATA%\agi-pulse-newsbot\x-profile`,
outside the OneDrive folder, so it never syncs to the cloud. It's never uploaded anywhere.

## Setup (once)

1. Install the reader's one extra package, Playwright. It drives your installed Brave, so
   `playwright install` is not needed:
   ```
   pip install -r requirements-x.txt
   ```
2. Log the reader in. Brave opens with an empty profile: log in to X there yourself.
   Your password goes only into X's own page.
   ```
   python x_signals.py --login
   ```
3. Check a read. A visible window reads X and the result is printed, with nothing
   uploaded:
   ```
   python x_signals.py --check
   ```
4. Schedule it: daily at 12:30 and 17:15 on this PC's clock, each up to 20 minutes late
   at random. A run missed while the PC was off runs when it's back:
   ```
   powershell -ExecutionPolicy Bypass -File x_reader_task.ps1
   ```
   The first scheduled run creates the `X_SIGNALS` secret. It uploads with the GitHub
   CLI (`gh`), which must be logged in to an account that can edit the repository.

To read and upload now: `python x_signals.py`. To stop:
`powershell -ExecutionPolicy Bypass -File x_reader_task.ps1 -Remove`, then delete the
`X_SIGNALS` secret on GitHub. You can also set `x_signals: false` in `config.yaml`.

## When the PC is off

X data older than `x_max_age_hours` (14) is ignored. What's hot is then made from Hacker
News and Hugging Face as before, and the message says when the reader last read X.
After a failed read, the last good read from the past day is kept and the problem is
noted.

## Troubleshooting

What's hot shows the reader's problems at the top of its message. When there's nothing
to send that day, they come as a short message of their own.

| Message | What to do |
|---|---|
| ⚠️ … logged out of X | Run `python x_signals.py --login` and log in again. |
| ⚠️ … prove it's a person | Run `python x_signals.py --login`. Follow X's steps in that window, or in the X app if it asks for a palm scan. Then leave it a day. |
| ⚠️ X reader: X's pages loaded but no posts were found | X changed its page data. Run `python x_signals.py --check --dump`: the raw responses are saved in `%LOCALAPPDATA%\agi-pulse-newsbot\dump` for updating `parse` in `x_signals.py`. |
| ⚠️ X reader: The X reader failed: … | Usually the browser. Close any window still using the reader's profile and try `python x_signals.py --check`. |
| ℹ️ No fresh X data | The PC was off or asleep at both times. Nothing to fix. |

The reader's own log is `%LOCALAPPDATA%\agi-pulse-newsbot\x_signals.log`. It holds
counts only, never post text. To use a different browser, set `X_READER_BROWSER` to its
executable.
