"""How often a bench keeps a gain that is not one: the best's own files, tried again as they
are, so that any trial kept is noise taken for an improvement. Run on a bench whose campaign is
open and whose files are the best's, from where its trials start; each trial counts in its budget:

    python -m mimir.evals.same_code <bench> --trials 10

Run it with ``[target] pair`` on, then off, to see what measuring both in one job is worth.
"""
from __future__ import annotations

import argparse
import statistics
import sys
import time

from mimir.shared.bench import campaign, snapshots
from mimir.shared.bench.errors import BenchError
from mimir.shared.bench.store import BenchStore


def _settled(store: BenchStore, name: str, answer: dict, every_s: float) -> dict:
    while answer.get("state") == "running":
        time.sleep(every_s)
        answer = campaign.settle(store, name, answer["trial"])
    return answer


def measure(store: BenchStore, name: str, trials: int, every_s: float) -> list[dict]:
    """*trials* trials of the best's files: each one's verdict, a kept one judged out so that
    the next is held against the same best."""
    b = campaign.Bench.open(store, name)
    if not b.active() or snapshots.differing(b.ws, b.files(b.best()["trial"])):
        raise BenchError(f"{name} needs an open campaign and the best's files on disk",
                         hint="bench_decide(action='revert') puts them back.")
    rows = []
    for k in range(trials):
        answer = _settled(store, name, campaign.try_trial(store, name, f"same code, {k + 1} of {trials}"), every_s)
        rows.append({"trial": answer.get("trial"), "verdict": answer.get("verdict"), "kind": answer.get("kind"),
                     "delta_pct": answer.get("delta_pct"), "host": (answer.get("machine") or {}).get("host"),
                     "beside": "beside" in answer})
        print("  ".join(f"{key} {value}" for key, value in rows[-1].items()), flush=True)
        if answer.get("verdict") == "accept":
            campaign.decide(store, name, "judge", answer["trial"], "the best's own files: a gain of noise")
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("bench")
    parser.add_argument("--trials", type=int, default=10)
    parser.add_argument("--every", type=float, default=15.0, help="seconds between two looks at a job")
    args = parser.parse_args(argv)
    try:
        rows = measure(BenchStore.at(), args.bench, args.trials, args.every)
    except BenchError as exc:
        print(f"{exc.cause} {exc.hint}", file=sys.stderr)
        return 1
    moved = [abs(r["delta_pct"]) for r in rows if r["delta_pct"] is not None]
    kept = sum(r["verdict"] == "accept" for r in rows)
    print(f"{kept} of {len(rows)} kept with no change made"
          + (f"; the median moved by {statistics.median(moved):.2f} % typically, {max(moved):.2f} % at most" if moved else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
