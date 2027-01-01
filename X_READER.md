# X reader

Half of [What's hot](HOT_POSTS.md) comes from **your own X timeline and the AI trends X shows
you**. The X reader runs on your PC twice a day. It opens X in a browser window of its own,
logged in to your account, reads Home and Explore like a person would, and keeps a short summary.
What's hot, on GitHub Actions, reads that summary through the day:

- **Posts about AI** that people reacted to, with or without a link, become candidates. One shared
  by several accounts you follow says so.
- **The AI trends X shows you** are joined to the posts about them. A trend alone is only a
  headline, so it is never a topic by itself.

On Home it reads Following and For you, and up to two lists or communities you pinned there. To
steer what you get, pin a good AI list to your Home on X.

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
  - It reads twice a day at random minutes, scrolling a few screens of Home's tabs and
    two Explore pages, for one to two minutes.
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
  counts, and up to 700 characters of the post;
- up to 30 AI posts without a link, cut the same way;
- up to 15 AI trends.

Posts from protected accounts and ads are left out. The summary is stored in two places:

- **On your PC:** `%LOCALAPPDATA%\agi-pulse-newsbot\x_signals.json`.
- **On GitHub:** the repository secret **X_SIGNALS**. Secrets are encrypted, and GitHub
  masks them in the public run logs. What's hot logs only counts from it and never
  writes it into `state/`. The link of a post behind a topic it sends is saved there without the
  author's handle.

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

X data older than `x_max_age_hours` (20) is ignored. What's hot then comes from Reddit alone,
and once a day a message says when the reader last read X.
After a failed read, the last good read from the past day is kept and the problem is
noted.

## When X changes its pages

It has happened once. Between 9 and 12 December 2026 X moved its data from `x.com/i/api/…` to
`api.x.com/graphql/…` and changed a post's shape (text in `details`, counts in `counts`). The
reader found nothing until 2 January 2027. `page_data` and `read_post` in `x_signals.py` are the
two places to look: both the old and the new form are read.

## Troubleshooting

What's hot mentions the reader's problems once a day, under a topic or as a short message of
their own.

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
