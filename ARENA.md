# Arena leaderboards

> **Off since 2 January 2027.** It is made from the news the bot delivered, and the bot no longer
> sends any. Its steps are out of `newsbot.yml`.

[Arena](https://arena.ai/leaderboard) ranks AI models by people's votes. When a model takes
first place on one of its boards for the first time, the bot writes a news story about it.
The story arrives in Telegram like any other: the news draft, three takes and the usual
buttons.

## Where the data comes from

Arena publishes every ranking as a free dataset on Hugging Face,
[lmarena-ai/leaderboard-dataset](https://huggingface.co/datasets/lmarena-ai/leaderboard-dataset)
(licence CC BY 4.0). No key is needed and Arena's website is never read: it turns bots away.

## What counts as news

A model that has **never led that board before**. In the 12 months to December 2026 that made
48 stories, about one a week. These are left out, and they were most of the changes:

- **The same model at another setting**, such as (High) and then (Max), or with "thinking" on.
- **The same model under a new name.** Arena renamed its models in October 2026.
- **An old leader coming back.** Two close models can swap places many times.

A model that takes several boards at once is one story.

## What happens in a run

1. Just before the news bot, `arena_watch.py` asks Hugging Face whether the dataset changed.
   Usually it did not, and that single request is all.
2. If it did, the top three of every board in `config.yaml` are read. A new name at the top is
   compared with every earlier leader of that board.
3. The news draft is filled in from the numbers, without Gemini, so it can't invent any. If the
   score ranges of the first two overlap, it says the order could still change.
4. The story joins the news queue. From there the news bot treats it like any other story: it
   writes the takes (from the ranking's facts), looks for a picture, sends it once and remembers it.

A story already sent from another outlet in the last 48 hours is left out (`repeat_check`).

**When something fails:** a board that can't be read is tried again in the next run. If another
board has a new leader meanwhile, that story waits for up to two hours, because the same model
often takes several boards. A failure here never stops the news run.

`state/arena.json` holds the last leader seen on each board. If it is lost, the next run only
notes the current leaders and sends nothing.

## Settings (`config.yaml`)

```yaml
arena:
  enabled: true            # false turns it off
  boards:                  # board: importance (1-10) of a new leader
    text_style_control: 8  # Arena's main text board
    webdev: 8              # code
```

Remove a line to stop watching that board. The dataset's page lists every board. A board under
`min_importance` (7) is never sent.

## Checking it

```
python arena_watch.py --print      # every board's leader now, and any story; saves nothing
python -m pytest tests/test_arena_watch.py -q
```

## Removing the feature

1. Delete `arena_watch.py`, `ARENA.md`, `tests/test_arena_watch.py` and `state/arena.json`.
2. In `.github/workflows/newsbot.yml`, remove the "Arena leaderboards" step and the
   `state/arena.json` line in "Save state".
3. Remove the `arena:` block from `config.yaml`, and the entries in `README.md` and `CLAUDE.md`.
4. Optionally, remove `facts_only` from `newsbot.py` (`followup_entry`) and `article_details.py`
   (`build_pack`, `build_for_entry`). It does nothing without this feature.
