"""The news workflow's Save state step, run for real against a local repository."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "newsbot.yml"


@pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="needs bash")
def test_state_is_saved_when_another_push_wins_the_race(tmp_path):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.test",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t.test"}

    def git(where, *args):
        return subprocess.run(["git", "-C", str(where), *args], check=True, env=env,
                              capture_output=True, text=True).stdout

    origin, bot, other = tmp_path / "origin.git", tmp_path / "bot", tmp_path / "other"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, env=env)
    git(tmp_path, "clone", "-q", str(origin), "bot")
    git(bot, "checkout", "-q", "-B", "main")
    (bot / "state").mkdir()
    (bot / "state" / "state.json").write_text("old")
    git(bot, "add", ".")
    git(bot, "commit", "-qm", "start")
    git(bot, "push", "-q", "-u", "origin", "main")
    git(tmp_path, "clone", "-q", str(origin), "other")

    # The other workflow pushes after this step's pull and before its push, once.
    hook = bot / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"""#!/bin/bash
[ -e "{tmp_path}/raced" ] && exit 0
touch "{tmp_path}/raced"
unset GIT_DIR
cd "{other}" && echo tap > tap && git add tap && git commit -qm tap && git push -q
""")
    hook.chmod(0o755)

    (bot / "state" / "state.json").write_text("new")
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["run"]["steps"]
    script = next(s["run"] for s in steps if s.get("name") == "Save state")
    done = subprocess.run(["bash", "-e", "-c", script], cwd=bot, env=env, capture_output=True, text=True)
    assert (tmp_path / "raced").exists()
    assert done.returncode == 0, done.stderr
    assert git(origin, "show", "main:state/state.json") == "new"
    assert git(origin, "show", "main:tap").strip() == "tap"


def test_a_run_that_waited_starts_from_the_newest_state():
    # Without a ref, checkout uses the commit from when the run was queued. A run that waited
    # 23 minutes then missed newer state, hit a conflict on save, and its story went out twice.
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["run"]["steps"]
    checkout = next(s for s in steps if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout.get("with", {}).get("ref") == "${{ github.ref_name }}"
