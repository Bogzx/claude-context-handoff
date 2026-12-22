"""install.sh and uninstall.sh in an empty home: systemctl and claude are stubs, so the machine's own
services and accounts are not touched."""
import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(os.name == "nt", reason="install.ps1 does it there")
OWN = {"env": {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "180000", "MINE": "1"},
       "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "my-own-hook"}]}]}}


@pytest.fixture
def home(tmp_path):
    bin_dir = tmp_path / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("systemctl", "claude"):
        stub = bin_dir / name
        stub.write_text(f"#!/bin/sh\necho \"{name} $*\" >> {tmp_path}/calls\n"
                        '[ "$2" = get ] && exit 1\nexit 0\n')
        stub.chmod(0o755)
    return tmp_path


def run(home, script):
    out = subprocess.run(["bash", str(REPO / script)], capture_output=True, text=True, timeout=120,
                         env={"HOME": str(home), "PATH": os.environ["PATH"]}, check=False)
    assert out.returncode == 0, out.stdout + out.stderr


def settings(home):
    return json.loads((home / ".claude" / "settings.json").read_text())


def test_a_fresh_install_has_everything_it_runs(home):
    run(home, "install.sh")
    run(home, "install.sh")  # again: nothing is doubled

    for source in (REPO / "hooks").glob("*.py"):
        assert (home / ".claude" / "hooks" / source.name).read_text() == source.read_text()
    for source in (REPO / "systemd").iterdir():
        assert (home / ".config" / "systemd" / "user" / source.name).exists()
    assert {e: len(groups) for e, groups in settings(home)["hooks"].items()} == {
        "SessionStart": 1, "PostToolUse": 1, "Stop": 1}
    assert "systemctl --user enable --now orch-watchdog.timer" in (home / "calls").read_text()
    out = subprocess.run([str(home / ".local" / "bin" / "orch"), "--help"], capture_output=True,
                         env={"HOME": str(home), "PATH": os.environ["PATH"]}, check=False)
    assert out.returncode == 0


def test_the_installer_sets_the_wider_matcher(home):
    """Also over an older install: a resumed session reports its resume command to herdr."""
    wide = "^(startup|resume|clear|compact|fork)$"
    run(home, "install.sh")
    [group] = settings(home)["hooks"]["SessionStart"]
    assert group["matcher"] == wide

    old = settings(home)
    old["hooks"]["SessionStart"][0]["matcher"] = "^(startup|clear|compact)$"
    old["hooks"]["SessionStart"].append({"matcher": "startup", "hooks": [
        {"type": "command", "command": "my-own-hook"}]})
    (home / ".claude" / "settings.json").write_text(json.dumps(old))
    run(home, "install.sh")

    ours, mine = settings(home)["hooks"]["SessionStart"]
    assert ours["matcher"] == wide and mine["matcher"] == "startup"


def test_your_own_settings_stay(home):
    (home / ".claude").mkdir()
    (home / ".claude" / "settings.json").write_text(json.dumps(OWN))

    run(home, "install.sh")
    now = settings(home)
    assert now["env"]["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == "180000" and now["env"]["MINE"] == "1"
    assert now["hooks"]["Stop"][0] == OWN["hooks"]["Stop"][0] and len(now["hooks"]["Stop"]) == 2

    run(home, "uninstall.sh")
    assert settings(home) == OWN


def test_uninstalling_leaves_only_your_handoffs(home):
    run(home, "install.sh")
    log = home / ".claude" / "handoffs" / "p" / "decisions.md"
    log.parent.mkdir(parents=True)
    log.write_text("D1")

    run(home, "uninstall.sh")
    run(home, "uninstall.sh")  # nothing left to remove is fine

    left = {str(p.relative_to(home)) for p in home.rglob("*") if p.is_file() or p.is_symlink()}
    left = {p for p in left if ".bak-" not in p}
    assert left == {"calls", ".local/bin/systemctl", ".local/bin/claude", ".claude/settings.json",
                    ".claude/handoffs/p/decisions.md"}
    assert settings(home) == {"env": {}, "hooks": {}}
    calls = (home / "calls").read_text()
    assert "disable --now orch-watchdog.timer" in calls and "mcp remove --scope user orch" in calls


def test_a_matcher_of_your_own_stays(home):
    run(home, "install.sh")
    changed = settings(home)
    changed["hooks"]["SessionStart"][0]["matcher"] = "startup"
    (home / ".claude" / "settings.json").write_text(json.dumps(changed))
    run(home, "install.sh")

    [group] = settings(home)["hooks"]["SessionStart"]
    assert group["matcher"] == "startup"
