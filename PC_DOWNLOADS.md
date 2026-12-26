# PC downloads

YouTube refuses downloads from GitHub's servers, and cookies that get around it stopped working
within a day (December 2026). A home connection needs no cookies. So your PC downloads the videos
for [launch demos](LAUNCH_DEMOS.md) and [podcast clips](PODCAST_MOMENTS.md), and GitHub does the rest.

```
 GitHub                        your PC, every 10 minutes      GitHub
 Gemini picks the clip,   ──►  downloads the video,      ──►  cuts, adds subtitles,
 leaves a job                  uploads it, starts GitHub      sends it to Telegram
        └────── a private draft release of this repository ──────┘
```

## What to expect

- **Clips arrive 5–15 minutes later** than the choice was made, while the PC is on and you are
  logged in to Windows.
- **PC off or asleep:** jobs wait. The task never wakes the PC. After `wait_hours` (12), a launch
  demo arrives as its post with a link to the right moment, and a podcast gets a short note. The
  podcast moments themselves always arrive straight away.
- **YouTube limits your connection, or asks it to prove it isn't a bot:** the PC leaves YouTube alone for 3 hours, because it is the
  connection you watch on too. Jobs wait.
- **A download fails:** it is tried on three visits, then finished the same way, with the reason.

## What goes where

- **Videos and jobs** pass through a **draft** release named "PC downloads (private hand-off, never
  publish)". Only people with push access to this repository can see a draft, and each file is
  deleted when GitHub picks it up. **Never publish that release:** its files would be public. If it
  is ever published, both sides refuse to use it.
- **Keys** for Gemini and Telegram stay on GitHub. The PC uses the GitHub CLI login you already have
  and stores no key of its own.
- **On the PC,** everything is in `%LOCALAPPDATA%\agi-pulse-newsbot`, outside OneDrive:
  `pc_downloads.log`, `pc_downloads.json` (failed tries) and `pc-downloads-venv` (yt-dlp in a
  Python environment of its own). Downloaded videos are deleted after the upload.
- **yt-dlp updates itself** when a download fails, at most once a day and only in that
  environment. YouTube changes often, and an old yt-dlp is the usual cause of failures.

No clip is sent twice: finishing a job starts with deleting it, which only one run can do.

## Setup (once)

You need Python, `git`, Node.js, ffmpeg and the GitHub CLI logged in (`gh auth login`). Then, in
this folder:

```powershell
powershell -ExecutionPolicy Bypass -File pc_downloads_task.ps1
```

It creates the Python environment and registers the task "AGI Pulse PC downloads". Running it again
updates both. Then set `pc_downloads: enabled: true` in `config.yaml`.

The task runs the code in this folder as it is at that moment. If you switch to another branch or
leave an edit half done here, the next visit uses that.

## Checking and troubleshooting

| To | Run |
|---|---|
| see what is waiting | `python pc_downloads.py --list` |
| do the waiting jobs now | `python pc_downloads.py --work` |
| read the log | open `%LOCALAPPDATA%\agi-pulse-newsbot\pc_downloads.log` |

| Log line | What to do |
|---|---|
| `gh auth token` failed | Run `gh auth login`. |
| `the pc-downloads release has been published` | On GitHub, delete that release, or edit it back to a draft. |
| `yt-dlp failed` on every video | Wait a day for a yt-dlp update. If it goes on, YouTube may be limiting your connection: turn the task off for a day. |

## Settings (`config.yaml` → `pc_downloads`)

| Setting | Meaning |
|---|---|
| `enabled` | `false` = GitHub downloads by itself again, with the `YT_COOKIES` secret |
| `wait_hours` | how long a job waits for the PC |

## Removing the feature

1. On the PC: `powershell -ExecutionPolicy Bypass -File pc_downloads_task.ps1 -Remove`. Delete
   `pc_downloads.log` and `pc_downloads.json` in `%LOCALAPPDATA%\agi-pulse-newsbot`.
2. On GitHub, delete the draft release "PC downloads".
3. Delete `pc_downloads.py`, `pc_downloads_task.ps1`, `requirements-pc.txt`, `PC_DOWNLOADS.md` and
   `tests/test_pc_downloads.py`.
4. Remove the `pc_downloads:` block from `config.yaml`, the "PC downloads" step from `newsbot.yml`,
   and from `telegram.yml` the `pc:` lines and `GITHUB_TOKEN`; set its `contents` back to `read`.
5. Remove the `pc_downloads` lines from `launch_demos.py` and `podcast_moments.py`, `PROVIDED` from
   `podcast_clips.py`, and the entries in `README.md` and `CLAUDE.md`.
