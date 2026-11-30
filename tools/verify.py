"""One command that says whether this repo is sound. Run it before anything else.

    python tools/verify.py            # the standing gate
    python tools/verify.py --deep     # more seeds, full-length episodes
    python tools/verify.py --offline  # skip the PyPI version check

It answers, in order, the four ways this project has actually been burned:

  1. upstream    is the installed environment the one the ladder is running?
                 (we spent a week tuning on 1.32.2 while Kaggle ran 1.32.6)
  2. tests       do our constants and the behavioural rule contract still hold?
  3. env_audit   does our picture of the world match the engine at runtime?
  4. model_audit does our reasoning about that world match it, state by state?

Exits non-zero if any stage fails, so it works as a pre-submit hook.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

_REGISTRY_ENTRY = re.compile(r"[a-z0-9][a-z0-9_-]*")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

# Keep in step with tools/env_audit.py's AUDITED_AGAINST.
from importlib import import_module  # noqa: E402

sys.path.insert(0, ROOT)


def _audited_version():
    src = open(os.path.join(ROOT, "tools", "env_audit.py"), encoding="utf-8").read()
    for line in src.splitlines():
        if line.startswith("AUDITED_AGAINST"):
            return line.split("=", 1)[1].strip().strip('"\'')
    return None


def installed_version():
    from importlib.metadata import version
    return version("kaggle-environments")


def check_upstream(offline):
    """The competition environment is patched mid-season and pip will not tell you."""
    print("\n=== 1. upstream ===")
    have = installed_version()
    audited = _audited_version()
    ok = True
    print(f"  installed {have}   audited-against {audited}")
    if have != audited:
        print("  FAIL  the code was audited against a different environment build")
        ok = False
    if offline:
        print("  (skipping the PyPI check)")
        return ok
    try:
        data = json.load(urllib.request.urlopen(
            "https://pypi.org/pypi/kaggle-environments/json", timeout=20))
        latest = data["info"]["version"]
    except Exception as e:
        print(f"  warn  could not reach PyPI ({type(e).__name__}); version unverified")
        return ok
    print(f"  latest on PyPI {latest}")
    if latest != have:
        print(f"  FAIL  a newer environment exists. Kaggle usually adopts it within a")
        print(f"        day, so local results are about to stop predicting the ladder:")
        print(f"          {PY} -m pip install -U kaggle-environments")
        print(f"        then re-read the env source, update AUDITED_AGAINST, re-run this.")
        ok = False
    return ok


def _denoise(out):
    """Drop the import-time spam so the verdict is readable.

    kaggle_environments prints its whole OpenSpiel game registry (one bare
    lowercase identifier per line, ~300 of them) on import, and main.py's
    catch-all prints a traceback for every deliberately-malformed observation
    the robustness tests feed it. Neither is a signal.
    """
    keep, in_traceback = [], False
    for ln in out.splitlines():
        s = ln.strip()
        if not s:
            continue
        if s.startswith("Traceback (most recent call last)"):
            in_traceback = True
            continue
        if in_traceback:
            # A traceback ends at the exception line: no leading whitespace.
            if ln[:1] not in (" ", "\t"):
                in_traceback = False
            continue
        if s.startswith(("OpenSpiel exception:", "[kaggle_environments")):
            continue
        if _REGISTRY_ENTRY.fullmatch(s):
            continue  # a bare registry entry such as "tic_tac_toe" or "2048"
        keep.append(ln)
    return keep


def run(label, cmd, timeout, show=25):
    print(f"\n=== {label} ===")
    t0 = time.time()
    try:
        proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"  FAIL  timed out after {timeout}s")
        return False
    lines = _denoise((proc.stdout or "") + (proc.stderr or ""))
    for ln in lines[-show:]:
        print(ln if ln.startswith("  ") else "  " + ln)
    print(f"  [{time.time() - t0:.0f}s, exit {proc.returncode}]")
    return proc.returncode == 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--deep", action="store_true",
                   help="more seeds and games; slower but stricter")
    p.add_argument("--offline", action="store_true",
                   help="skip the PyPI latest-version check")
    a = p.parse_args()

    games = "3" if a.deep else "1"
    results = {}
    results["upstream"] = check_upstream(a.offline)
    results["tests"] = run("2. tests", [PY, "-m", "pytest", "tests", "-q"], 1800)
    results["env_audit"] = run("3. env_audit",
                               [PY, "tools/env_audit.py", "--games", games], 3600)
    results["model_audit"] = run("4. model_audit", [PY, "tools/model_audit.py"], 1800)

    print("\n" + "=" * 64)
    width = max(len(k) for k in results)
    for name, ok in results.items():
        print(f"  {name.ljust(width)}  {'PASS' if ok else 'FAIL'}")
    failed = [k for k, v in results.items() if not v]
    if failed:
        print(f"\n{len(failed)} stage(s) FAILED: {', '.join(failed)}")
        return 1
    print("\nrepo is sound: environment current, constants pinned, rules verified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
