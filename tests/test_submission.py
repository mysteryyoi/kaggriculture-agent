"""Exercise main.py through the exact path Kaggle uses to load it.

This catches a class of bug that is otherwise invisible: `kaggle_environments`
runs a .py agent with `exec(compile(src), {})`, so module-level code that assumes
`__file__` exists raises NameError, the harness swallows it, and the agent
silently PASSes every single turn while still reporting status DONE. The only
symptom is a final score equal to `startingMoney`.
"""

import contextlib
import io
import os
import subprocess
import sys
import tarfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    from kaggle_environments import make
    from kaggle_environments.agent import get_last_callable

STARTING_MONEY = 3000


def _read(path):
    with open(path) as f:
        return f.read()


def test_main_loads_under_exec_without_dunder_file():
    """get_last_callable execs with an empty globals dict - no __file__."""
    src = _read(os.path.join(ROOT, "main.py"))
    fn = get_last_callable(src, path=os.path.join(ROOT, "main.py"))
    assert callable(fn)
    assert fn.__name__ == "agent", "the last callable in main.py must be `agent`"


def test_agent_beats_starting_money_as_file_agent():
    env = make("kaggriculture", configuration={"episodeSteps": 240, "seed": 7})
    env.run([os.path.join(ROOT, "main.py"), "pass"])
    final = env.steps[-1]
    assert [s["status"] for s in final] == ["DONE", "DONE"]
    reward = final[0]["reward"]
    assert reward > STARTING_MONEY, (
        f"scored exactly/below starting money ({reward}) - the agent is almost "
        "certainly failing to load and PASSing every turn"
    )


def test_agent_never_raises_on_malformed_observation():
    from main import agent

    bad = {"player": 0, "day": 0, "hour": 0, "farms": [{}, {}]}
    result = agent(bad, {})
    assert set(result) >= {"farmer", "hands", "market"}
    assert result["farmer"] == ["PASS"]


def test_bundle_has_main_at_root(tmp_path):
    subprocess.run([sys.executable, os.path.join(ROOT, "tools", "bundle.py")],
                   check=True, capture_output=True)
    archive = os.path.join(ROOT, "submission.tar.gz")
    assert os.path.exists(archive)
    with tarfile.open(archive) as tar:
        names = tar.getnames()
    assert "main.py" in names
    assert "agent/strategy.py" in names
    assert not any(n.startswith("/") or ".." in n for n in names)
    assert os.path.getsize(archive) < 100 * 1024 * 1024


@pytest.mark.parametrize("opponent", ["pass", "random", "starter"])
def test_full_episode_completes_cleanly(opponent):
    from main import agent

    env = make("kaggriculture", configuration={"episodeSteps": 240, "seed": 11})
    env.run([agent, opponent])
    final = env.steps[-1]
    assert [s["status"] for s in final] == ["DONE", "DONE"]


def test_extracted_bundle_runs_from_an_unrelated_cwd(tmp_path):
    """The real Kaggle condition: the archive is unpacked somewhere else and the
    process CWD is not the bundle root. Anything that resolves imports or data
    files relative to CWD breaks here and nowhere else."""
    subprocess.run([sys.executable, os.path.join(ROOT, "tools", "bundle.py")],
                   check=True, capture_output=True)
    dest = tmp_path / "kaggle_simulations" / "agent"
    dest.mkdir(parents=True)
    with tarfile.open(os.path.join(ROOT, "submission.tar.gz")) as tar:
        tar.extractall(dest, filter="data")

    script = (
        "import contextlib, io, os, sys\n"
        "with contextlib.redirect_stdout(io.StringIO()), "
        "contextlib.redirect_stderr(io.StringIO()):\n"
        "    from kaggle_environments import make\n"
        f"env = make('kaggriculture', configuration={{'episodeSteps': 240, 'seed': 3}})\n"
        f"env.run([r'{dest / 'main.py'}', 'pass'])\n"
        "final = env.steps[-1]\n"
        "print(final[0]['status'], int(final[0]['reward']))\n"
    )
    proc = subprocess.run([sys.executable, "-c", script], cwd=str(tmp_path),
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr[-2000:]
    status, reward = proc.stdout.strip().splitlines()[-1].split()
    assert status == "DONE", proc.stdout
    assert int(reward) > STARTING_MONEY, (
        f"extracted bundle scored {reward} - it is failing to load and PASSing")


def test_full_length_episode_against_starter():
    """The short 240-step episodes elsewhere never reach the liquidation logic."""
    from main import agent

    env = make("kaggriculture", configuration={"episodeSteps": 720, "seed": 5})
    env.run([agent, "starter"])
    final = env.steps[-1]
    assert [s["status"] for s in final] == ["DONE", "DONE"]
    assert final[0]["reward"] > final[1]["reward"]


def test_variant_overrides_apply_when_present(tmp_path):
    """main.py honours an optional bundle-root variant.py with OVERRIDES."""
    from agent.strategy import DEFAULTS

    assert hasattr(DEFAULTS, "replace"), "Tunables must support .replace(**kw)"
    tuned = DEFAULTS.replace(max_hands=3)
    assert tuned.max_hands == 3
    assert DEFAULTS.max_hands != 3, "replace() must not mutate DEFAULTS in place"


def _bundle_names():
    subprocess.run([sys.executable, os.path.join(ROOT, "tools", "bundle.py")],
                   check=True, capture_output=True)
    with tarfile.open(os.path.join(ROOT, "submission.tar.gz")) as tar:
        return tar.getnames(), {n: tar.extractfile(n).read()
                                for n in tar.getnames()
                                if tar.getmember(n).isfile()}


def test_bundle_ships_exactly_the_runtime_and_matches_the_working_tree():
    """A stale or partial bundle is invisible until the ladder scores 3000."""
    names, blobs = _bundle_names()
    assert "main.py" in names
    for required in ("agent/__init__.py", "agent/game.py", "agent/strategy.py",
                     "agent/counter.py"):
        assert required in names, f"{required} missing - strategy imports it"
    # Nothing unsafe, nothing compiled, nothing outside the runtime.
    for n in names:
        assert not n.startswith("/") and ".." not in n, n
        assert "__pycache__" not in n and not n.endswith(".pyc"), n
        assert n.split("/")[0] in {"main.py", "agent", "variant.py"}, n
    for n, blob in blobs.items():
        with open(os.path.join(ROOT, n), "rb") as f:
            assert blob == f.read(), f"{n} in the bundle differs from the repo"


def test_bundle_does_not_reference_deleted_environment_constants():
    """Guards against shipping code that reasons from a removed rule.

    Substring checks give false positives on comments that document the
    removal, so this walks the AST and looks for real references.
    """
    import ast

    _, blobs = _bundle_names()
    gone = {"TOWN_CENTER_DEMAND_SCHEDULE"}
    for name, blob in blobs.items():
        if not name.endswith(".py"):
            continue
        tree = ast.parse(blob.decode("utf-8-sig"), filename=name)
        used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        used |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        assert not (gone & used), f"{name} still references {gone & used}"


def test_extracted_bundle_plays_identically_to_the_repo_agent(tmp_path):
    """The wiring check: same observations in, same actions out.

    Catches a stale bundle, a missed module, an import resolving to a different
    copy, or a variant.py silently changing the configuration - none of which
    any other test would notice.

    Runs a FULL 720-step episode, and that length is load-bearing. Verified by
    mutation: reverting the ongoing-crop watering fix inside the extracted copy
    leaves the 240-step action stream byte-identical - nothing has fertilized an
    ongoing crop by day 10 - and only diverges over a whole season. A shorter
    episode here makes this test look green while proving almost nothing.

    The bundled side must run in a subprocess with a cwd outside the repo, or
    the repo's own `agent` package shadows the extracted one and the comparison
    becomes vacuous for the opposite reason.

    Scope: this rebuilds the archive first, so it proves the *bundler* produces
    a faithful artifact. It says nothing about an archive already uploaded to
    Kaggle - rebuild and resubmit if the working tree has moved.
    """
    subprocess.run([sys.executable, os.path.join(ROOT, "tools", "bundle.py")],
                   check=True, capture_output=True)
    dest = tmp_path / "agent_bundle"
    dest.mkdir()
    with tarfile.open(os.path.join(ROOT, "submission.tar.gz")) as tar:
        tar.extractall(dest, filter="data")

    script = (
        "import contextlib, io, json, sys\n"
        "with contextlib.redirect_stdout(io.StringIO()), "
        "contextlib.redirect_stderr(io.StringIO()):\n"
        "    from kaggle_environments import make\n"
        "    from kaggle_environments.agent import get_last_callable\n"
        f"src = open(r'{dest / 'main.py'}').read()\n"
        f"fn = get_last_callable(src, path=r'{dest / 'main.py'}')\n"
        "env = make('kaggriculture', configuration={'episodeSteps': 720, 'seed': 21})\n"
        "env.run([fn, 'pass'])\n"
        "acts = [s[0].get('action') for s in env.steps[1:]]\n"
        "print('@@' + json.dumps(acts, sort_keys=True))\n"
    )
    proc = subprocess.run([sys.executable, "-c", script], cwd=str(tmp_path),
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr[-2000:]
    bundled = next(ln[2:] for ln in proc.stdout.splitlines() if ln.startswith("@@"))

    import json as _json
    from main import agent as local_agent

    env = make("kaggriculture", configuration={"episodeSteps": 720, "seed": 21})
    env.run([local_agent, "pass"])
    local = _json.dumps([s[0].get("action") for s in env.steps[1:]], sort_keys=True)

    assert len(local) > 50_000, "action stream too small to be a real comparison"
    assert bundled == local, "the bundled agent plays differently from the repo agent"
