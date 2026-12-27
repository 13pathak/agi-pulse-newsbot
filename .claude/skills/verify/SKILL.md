---
name: verify
description: Prove a newsbot change works before it reaches the live bot. Runs the offline tests, previews real feeds without sending anything, and checks the next live run after a push. Use before every commit that touches code, config.yaml or a workflow.
---

# Verify the newsbot

`main` is live, so do the first two steps before pushing.

## 1. Tests

```bash
python -m pytest -q
node --test tests/*.mjs
```

Everything must pass. If you fixed a bug, add a test that fails without the fix.

## 2. Preview with real feeds

```bash
PYTHONUTF8=1 python newsbot.py --inspect-candidates
```

It calls no Gemini, sends nothing and saves nothing. Expect a shortlist and a prompt size below `max_prompt_chars`. One broken feed is a warning; most feeds failing means you broke fetching. `git status` must show no change in `state/`.

## 3. Check the behaviour you changed

| You changed | Check |
|---|---|
| Message layout, buttons, takes | One story still gives exactly one Telegram message, every post in it can be copied, and the buttons are there. Assert it with the fake Telegram in `tests/test_thread.py` and `tests/test_telegram_post.py`. |
| Sending or retries | A failed send leaves the story in the queue, and a retry can't send it twice (`tests/test_queue.py`). |
| Prompt or draft wording | `gh workflow run newsbot.yml -f mode=dry-run`, then read the drafts in the log against `docs/PRODUCT.md`. Once is enough; it uses Gemini quota. |
| Recap, What's hot, debates, podcasts | That feature's own test file, plus its `--print` or `--out` mode. |
| A workflow file | The state is still saved when an earlier step fails. |

## 4. After pushing

Watch the next live run:

```bash
gh run list --workflow newsbot.yml --limit 3
gh run view <id> --log | grep -E "WARNING|ERROR|Telegram|Traceback"
```

Check that the run used your commit, finished green, and logged no Telegram error. If your change broke it, revert first and investigate second.

## Report

Say what you ran and what you saw. If you skipped a step, say which one and why.
