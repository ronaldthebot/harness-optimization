"""Build an approximate train/test split over the public LAB tasks.

Harvey's actual train/test split for the Baseten post-training work is NOT
published, so this is a *documented approximation*: a seeded, proportionally
stratified (by practice area) partition of the 1,251 public tasks into disjoint
``test`` and ``search`` sets, with nested ``dev`` and ``bringup`` subsets for
fast iteration.

  test     -- held-out, distributionally similar to the rest; final reporting only
  search   -- optimization set for the meta-harness loop
  dev      -- small subset of search for cheap iteration
  bringup  -- tiny subset of dev for the very first end-to-end checks

Run:
    uv run python splits/build_split.py
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _vendor

SEED = 20260611
TEST_FRACTION = 0.05  # ~5% per area, held out
SEARCH_SIZE = 96
DEV_SIZE = 30
BRINGUP_SIZE = 10

TASKS_ROOT = _vendor.BENCH_ROOT / "tasks"
OUT_PATH = Path(__file__).resolve().parent / "lab_split.json"


def _source_commit() -> str:
    """The pinned harvey-labs commit the task universe derives from."""
    try:
        return subprocess.run(
            ["git", "-C", str(_vendor.VENDOR_ROOT), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def discover_tasks() -> list[dict]:
    """Return [{id, area, work_type}] for every task.json under tasks/."""
    tasks: list[dict] = []
    for cfg in sorted(TASKS_ROOT.rglob("task.json")):
        task_id = str(cfg.parent.relative_to(TASKS_ROOT)).replace("\\", "/")
        area = task_id.split("/")[0]
        try:
            work_type = json.loads(cfg.read_text()).get("work_type", "unknown")
        except (json.JSONDecodeError, OSError):
            work_type = "unknown"
        tasks.append({"id": task_id, "area": area, "work_type": work_type})
    return tasks


def proportional_pick(pool: dict[str, list[str]], k: int, rng: random.Random) -> list[str]:
    """Pick ``k`` ids from per-area pools, proportional to area size (largest remainder).

    Mutates ``pool`` (removes the chosen ids) so callers can pick disjoint sets.
    """
    areas = sorted(pool)
    total = sum(len(pool[a]) for a in areas)
    if total == 0:
        return []
    if k >= total:
        chosen = [i for a in areas for i in pool[a]]
        for a in areas:
            pool[a] = []
        return chosen

    raw = {a: len(pool[a]) / total * k for a in areas}
    base = {a: min(int(raw[a]), len(pool[a])) for a in areas}
    remaining = k - sum(base.values())
    # Hand out the remainder to the largest fractional parts that still have room.
    by_frac = sorted(areas, key=lambda a: raw[a] - int(raw[a]), reverse=True)
    idx = 0
    guard = 0
    while remaining > 0 and guard < 100 * (len(areas) + k):
        a = by_frac[idx % len(by_frac)]
        if base[a] < len(pool[a]):
            base[a] += 1
            remaining -= 1
        idx += 1
        guard += 1

    chosen: list[str] = []
    for a in areas:
        chosen.extend(pool[a][: base[a]])
        pool[a] = pool[a][base[a] :]
    rng.shuffle(chosen)
    return chosen


def _pools(ids: list[str], id_to_area: dict[str, str], rng: random.Random) -> dict[str, list[str]]:
    pools: dict[str, list[str]] = defaultdict(list)
    for i in ids:
        pools[id_to_area[i]].append(i)
    for a in pools:
        rng.shuffle(pools[a])
    return dict(pools)


def _area_hist(ids: list[str], id_to_area: dict[str, str]) -> dict[str, int]:
    return dict(sorted(Counter(id_to_area[i] for i in ids).items()))


def main() -> None:
    ap = argparse.ArgumentParser(description="Build the frozen LAB split (committed reproducibility contract)")
    ap.add_argument(
        "--force",
        action="store_true",
        help="Overwrite the existing committed lab_split.json (otherwise refuse).",
    )
    args = ap.parse_args()
    if OUT_PATH.exists() and not args.force:
        raise SystemExit(
            f"{OUT_PATH} already exists and is the committed reproducibility contract.\n"
            "Refusing to overwrite. Pass --force only if you intend to regenerate the split."
        )

    rng = random.Random(SEED)
    tasks = discover_tasks()
    id_to_area = {t["id"]: t["area"] for t in tasks}
    all_ids = [t["id"] for t in tasks]

    # test: ~TEST_FRACTION per area, held out and disjoint from everything else.
    test_k = round(TEST_FRACTION * len(all_ids))
    pool = _pools(all_ids, id_to_area, rng)
    test = proportional_pick(pool, test_k, rng)

    # search: proportional sample of the remaining pool.
    search = proportional_pick(pool, SEARCH_SIZE, rng)

    # dev / bringup: nested subsets of search (re-uses cached runs).
    search_pool = _pools(search, id_to_area, rng)
    dev = proportional_pick(search_pool, DEV_SIZE, rng)
    dev_pool = _pools(dev, id_to_area, rng)
    bringup = proportional_pick(dev_pool, BRINGUP_SIZE, rng)

    split = {
        "seed": SEED,
        "source_repo": "https://github.com/harveyai/harvey-labs",
        "source_commit": _source_commit(),
        "note": (
            "Approximation of Harvey's unpublished train/test split. Proportionally "
            "stratified by practice area over the public LAB tasks. test is disjoint "
            "from search; dev ⊂ search; bringup ⊂ dev."
        ),
        "total_tasks": len(all_ids),
        "counts": {
            "test": len(test),
            "search": len(search),
            "dev": len(dev),
            "bringup": len(bringup),
        },
        "area_histograms": {
            "all": _area_hist(all_ids, id_to_area),
            "test": _area_hist(test, id_to_area),
            "search": _area_hist(search, id_to_area),
            "dev": _area_hist(dev, id_to_area),
            "bringup": _area_hist(bringup, id_to_area),
        },
        "test": sorted(test),
        "search": sorted(search),
        "dev": sorted(dev),
        "bringup": sorted(bringup),
    }
    OUT_PATH.write_text(json.dumps(split, indent=2))

    print(f"Wrote {OUT_PATH}")
    print(f"  total={len(all_ids)}  test={len(test)}  search={len(search)}  dev={len(dev)}  bringup={len(bringup)}")
    overlap = set(test) & set(search)
    print(f"  test/search overlap: {len(overlap)} (should be 0)")
    print(f"  dev ⊂ search: {set(dev).issubset(search)}  bringup ⊂ dev: {set(bringup).issubset(dev)}")
    print("  bringup tasks:")
    for t in sorted(bringup):
        print(f"    {t}")


if __name__ == "__main__":
    main()
