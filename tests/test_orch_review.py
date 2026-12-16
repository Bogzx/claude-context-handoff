"""Offline tests for hooks/orch_review.py (orch review): agy and codex are stubs on PATH."""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ORCH = Path(__file__).resolve().parent.parent / "hooks" / "orch.py"
MUST = {"severity": "must", "file": "a.py", "line": 1, "problem": "p", "scenario": "s"}
APPROVE = {"verdict": "approve", "findings": []}

# Logs its arguments and what it can see, then answers as <name>.json says.
STUB = """#!{python}
import json, sys
from pathlib import Path
here, name = Path({here!r}), {name!r}
args = sys.argv[1:]
work = Path(args[args.index("--add-dir" if name == "agy" else "--cd") + 1])
seen = {{"name": name, "args": args, "diff": (work / "change.diff").read_text(),
        "intent": (work / "intent.md").read_text(), "work": str(work),
        "files": sorted(p.name for p in (work / "repo").iterdir())}}
with open(here / "calls.jsonl", "a") as f:
    f.write(json.dumps(seen) + "\\n")
cfg = json.loads((here / (name + ".json")).read_text())
if name == "codex":
    Path(args[args.index("--output-last-message") + 1]).write_text(cfg["out"])
else:
    print(cfg["out"])
print(cfg.get("err", ""), file=sys.stderr)
sys.exit(cfg.get("code", 0))
"""


def agy_says(review):
    return json.dumps({"status": "SUCCESS", "response": json.dumps(review)})


@pytest.fixture
def world(tmp_path, monkeypatch):
    repo, bin_dir = tmp_path / "repo", tmp_path / "bin"
    repo.mkdir()
    bin_dir.mkdir()

    def git(*args):
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@e.com",
                        *args], check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    (repo / "a.py").write_text("x = 1\n")
    git("add", "a.py")
    git("commit", "-q", "-m", "one")
    git("checkout", "-q", "-b", "feature")
    (repo / "a.py").write_text("x = 2\n")
    git("commit", "-q", "-am", "two")
    (repo / ".env").write_text("SECRET=1\n")  # not tracked
    (tmp_path / "spec.md").write_text("AC1: x is 2\n")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    spec = importlib.util.spec_from_file_location("orch", ORCH)
    orch = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "orch", orch)  # as when orch.py is the program
    monkeypatch.delitem(sys.modules, "orch_review", raising=False)
    spec.loader.exec_module(orch)

    class World:
        def stub(self, name, out, **cfg):
            (tmp_path / f"{name}.json").write_text(json.dumps({"out": out, **cfg}))
            path = bin_dir / name
            path.write_text(STUB.format(python=sys.executable, here=str(tmp_path), name=name))
            path.chmod(0o755)

        def run(self, *argv):
            return orch.main(["review", "--repo", str(repo), "--base", "main", "--intent",
                              str(tmp_path / "spec.md"), *argv])

        def calls(self):
            path = tmp_path / "calls.jsonl"
            return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    return World()


def test_agy_reviews_the_branch_on_neon_from_a_clone_without_the_env_file(world, capsys):
    world.stub("agy", agy_says(APPROVE))

    assert world.run() == 0

    [call] = world.calls()
    assert call["args"][call["args"].index("--model") + 1] == "gemini-4-neon-high"
    assert "--dangerously-skip-permissions" not in call["args"]
    assert "+x = 2" in call["diff"] and call["intent"] == "AC1: x is 2\n"
    assert call["files"] == [".git", "a.py"]
    assert not Path(call["work"]).exists()  # cleaned up
    report = json.loads(capsys.readouterr().out)
    assert report["by"] == "agy" and report["verdict"] == "approve" and len(report["head"]) == 40


@pytest.mark.parametrize("answer", [
    json.dumps({"status": "SUCCESS", "response": ""}),  # exit 0 after a denied tool, 2026-12-16
    "", "not json", "null", "[]", '"approve"', agy_says({"verdict": "approve"}),
    agy_says({"verdict": "approve", "findings": [{"severity": "should", "file": None,
                                                  "line": "unknown", "problem": {},
                                                  "scenario": []}]}),
    agy_says({"verdict": "approve", "findings": [dict(MUST, severity=["must"])]}),
    agy_says(dict(APPROVE, error="Review not completed")),
    agy_says({"verdict": "approve", "findings": [{"severity": "must"}]})])
def test_an_answer_that_is_no_review_goes_to_codex(world, capsys, answer):
    world.stub("agy", answer, err="no output produced")
    world.stub("codex", json.dumps({"verdict": "changes", "findings": [MUST]}))

    assert world.run() == 1

    assert [c["name"] for c in world.calls()] == ["agy", "codex"]
    out = capsys.readouterr()
    assert json.loads(out.out)["by"] == "codex" and "agy gave no review" in out.err


def test_no_review_from_anyone_is_not_an_approval(world, tmp_path):
    world.stub("agy", json.dumps({"response": ""}))
    world.stub("codex", json.dumps(APPROVE), code=1)  # it failed after it wrote something

    assert world.run("--out", str(tmp_path / "r.json")) == 3

    assert not (tmp_path / "r.json").exists()


def test_a_reviewer_that_cannot_run_goes_to_codex(world, tmp_path):
    (tmp_path / "bin" / "agy").write_text("#!/no/such/interpreter\n")
    (tmp_path / "bin" / "agy").chmod(0o755)
    world.stub("codex", json.dumps(APPROVE))

    assert world.run() == 0

    assert [c["name"] for c in world.calls()] == ["codex"]


def test_the_report_folder_is_made(world, tmp_path):
    world.stub("agy", agy_says(APPROVE))

    assert world.run("--out", str(tmp_path / "new" / "reports" / "r.json")) == 0

    assert json.loads((tmp_path / "new" / "reports" / "r.json").read_text())["by"] == "agy"


def test_a_must_finding_outweighs_an_approve_and_the_report_goes_to_out(world, tmp_path, capsys):
    world.stub("agy", agy_says({"verdict": "approve", "findings": [MUST]}))

    assert world.run("--out", str(tmp_path / "r.json")) == 1

    assert json.loads((tmp_path / "r.json").read_text())["findings"] == [MUST]
    assert "changes by agy: 1 must, 0 should, 0 nit" in capsys.readouterr().out


@pytest.mark.parametrize("model, note", [("gemini-4-carbon-high", False),
                                         ("claude-opus-5-5-high", True)])
def test_another_agy_model_is_used_as_asked_and_a_claude_one_is_pointed_out(world, capsys, model,
                                                                            note):
    world.stub("agy", agy_says(APPROVE))

    assert world.run("--by", "agy", "--model", model) == 0

    [call] = world.calls()
    assert call["args"][call["args"].index("--model") + 1] == model
    assert ("not another provider" in capsys.readouterr().err) is note


@pytest.mark.parametrize("argv, error", [
    (["--model", "gemini-4-neon-low"], "--model needs --by"),
    (["--head", "main"], "nothing to review"),
    (["--base", "no-such-ref"], "rev-parse"),
])
def test_refused_before_anything_is_sent(world, capsys, argv, error):
    world.stub("agy", agy_says(APPROVE))

    with pytest.raises(SystemExit) as e:
        world.run(*argv)

    assert e.value.code == 2 and error in capsys.readouterr().err and world.calls() == []


def test_the_program_prints_why_a_subcommand_refused(tmp_path):
    out = subprocess.run([sys.executable, str(ORCH), "review", "--repo", str(ORCH.parent), "--intent",
                          "/no/such/file"],
                         capture_output=True, text=True, check=False,
                         env=dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path)))
    assert out.returncode == 2 and "--intent" in out.stderr and "No such file" in out.stderr
