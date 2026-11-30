"""Rebuild tournament standings from a tournament log's pair lines.

    python tools/rescore_log.py tournament_r5.txt

Useful when the games completed but the ranking step failed, or when you want
to re-rank an old run with updated Bradley-Terry settings without paying for
hundreds of episodes again.
"""

from __future__ import annotations

import os
import re
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.tournament import bradley_terry  # noqa: E402

LINE = re.compile(r"\[\s*\d+/\s*\d+\]\s+(\S+) vs (\S+):\s+(\d+)-(\d+)")


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "tournament_r5.txt"
    wins = defaultdict(lambda: defaultdict(int))
    names = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            m = LINE.search(line)
            if not m:
                continue
            a, b, wa, wb = m.group(1), m.group(2), int(m.group(3)), int(m.group(4))
            for n in (a, b):
                if n not in names:
                    names.append(n)
            wins[a][b] += wa
            wins[b][a] += wb

    if not names:
        sys.exit(f"no pair results found in {path}")

    for a in names:
        for b in names:
            wins[a][b] += 0  # materialize

    strength = bradley_terry(names, wins, 0)
    ranked = sorted(names, key=lambda n: -strength[n])

    print(f"standings recovered from {os.path.basename(path)} "
          f"({len(names)} candidates)\n")
    print(f"{'rank':>4} {'candidate':>18} {'BT':>7} {'W':>4} {'L':>4} {'win%':>6}")
    print("-" * 50)
    for i, n in enumerate(ranked, 1):
        w = sum(wins[n].values())
        losses = sum(wins[b][n] for b in names)
        tot = w + losses
        print(f"{i:>4} {n:>18} {strength[n]:>7.2f} {w:>4} {losses:>4} "
              f"{(w / tot if tot else 0):>5.0%}")

    print("\npair grid (row wins vs column):")
    short = {n: n[:8] for n in names}
    print("         " + " ".join(f"{short[n]:>8}" for n in ranked))
    for a in ranked:
        cells = " ".join(f"{wins[a][b]:>8}" if a != b else f"{'-':>8}" for b in ranked)
        print(f"{short[a]:>8} {cells}")


if __name__ == "__main__":
    main()
