---
name: verify
description: Prove a newsbot change works before it reaches the live bot. Runs the offline tests, previews a real batch without sending anything, and checks the next live run after a push. Use before every commit that touches code, config.yaml or a workflow.
---

# Verify the newsbot

`main` is live, so do the first two steps before pushing.

## 1. Tests

```bash
python -m pytest -q
node --test tests/*.mjs
```

Everything must pass. If you fixed a bug, add a test that fails without the fix.

## 2. Preview with real data

Push a branch and run it from there. Nothing is sent or saved. (`python hot_posts.py --print` finds nothing on the owner's PC: the Monid key is only in GitHub Actions.)

```bash
gh workflow run newsbot.yml --ref <branch> -f mode=dry-run
```

Expect most subreddits to answer, "found: N Reddit threads, 0 from X" with Reddit not at 0, and posts that fit `docs/PRODUCT.md`. Once is enough; it uses Gemini quota. "small backup model" means the better models are used up until 13:30 IST, so don't judge the prompt by those posts.

A dry run never reads X, because those reads cost money. To test X, run mode `monid-check` on `main` (six paid calls, about $0.003, once per IST day; it logs counts only), or read the "Monid X:" line of the next scheduled batch.

## 3. Check the behaviour you changed

| You changed | Check |
|---|---|
| Message layout, buttons, posts | One topic still gives exactly one Telegram message, every post in it can be copied, and the buttons are there (`tests/test_hot_posts.py`). |
| Sending or retries | A message that surely failed is offered again, and one that may have arrived is never sent twice (`tests/test_hot_posts.py`, `tests/test_telegram_post.py`). |
| Prompt or draft wording | The dry run above, read against `docs/PRODUCT.md`. |
| Reading X (`monid_x.py`) | `tests/test_monid_x.py`, then `monid-check` as above: neither count may be 0. |
| Debates, podcasts, launch demos | That feature's own test file, plus its `--print` mode. |
| A workflow file | The state is still saved when an earlier step fails. |

## 4. After pushing

Watch the next live run:

```bash
gh run list --workflow newsbot.yml --limit 3
gh run view <id> --log | grep -E "WARNING|ERROR|sent|Traceback"
```

Check that the run used your commit, finished green, and logged no Telegram error. If your change broke it, revert first and investigate second.

## Report

Say what you ran and what you saw. If you skipped a step, say which one and why.
