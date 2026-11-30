"""Build submission.tar.gz with main.py at the archive root.

    python tools/bundle.py

Kaggle unpacks the archive into /kaggle_simulations/agent/, so main.py and the
agent/ package must sit at the top level of the tarball (no parent directory).
"""

from __future__ import annotations

import os
import sys
import tarfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "submission.tar.gz")

# Everything the agent needs at runtime - and nothing else. variant.py is
# optional: when present it carries Tunables OVERRIDES for an alternate config.
INCLUDE = ["main.py", "agent"]
OPTIONAL = ["variant.py"]
EXCLUDE_SUFFIXES = (".pyc",)
EXCLUDE_DIRS = {"__pycache__"}

SIZE_LIMIT = 100 * 1024 * 1024  # Kaggle's 100 MiB submission cap


def _filter(info: tarfile.TarInfo):
    name = os.path.basename(info.name)
    if name in EXCLUDE_DIRS or info.name.endswith(EXCLUDE_SUFFIXES):
        return None
    return info


def main():
    missing = [p for p in INCLUDE if not os.path.exists(os.path.join(ROOT, p))]
    if missing:
        sys.exit(f"missing required paths: {missing}")

    if os.path.exists(OUT):
        os.remove(OUT)

    with tarfile.open(OUT, "w:gz") as tar:
        for path in INCLUDE:
            tar.add(os.path.join(ROOT, path), arcname=path, filter=_filter)
        for path in OPTIONAL:
            full = os.path.join(ROOT, path)
            if os.path.exists(full):
                tar.add(full, arcname=path, filter=_filter)

    size = os.path.getsize(OUT)
    with tarfile.open(OUT) as tar:
        names = tar.getnames()

    if "main.py" not in names:
        sys.exit("main.py is not at the archive root")
    if size > SIZE_LIMIT:
        sys.exit(f"bundle is {size / 1e6:.1f} MB, over the 100 MiB limit")

    print(f"{OUT}  ({size / 1024:.1f} KiB, {len(names)} entries)")
    for n in sorted(names):
        print(f"  {n}")
    print("\nSubmit with:")
    print('  kaggle competitions submit kaggriculture -f submission.tar.gz -m "your message"')


if __name__ == "__main__":
    main()
