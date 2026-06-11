"""Build the frozen LAB split from the task profile, maximizing coverage.

Reads splits/task_profile.json (see build_profile.py) and builds a seeded,
reproducible split written to splits/lab_split.json.

The held-out `test` set is constructed to cover as many regimes as possible:
  - context size: data-driven quartile buckets (S/M/L/XL by parsed tokens),
    with FORCED inclusion of the >1M-token matter(s) and several large tasks;
  - work_type: incl. the rare `research` type;
  - practice area: >= 1 per area;
  - file handling: xlsx-source, pptx-source, xlsx-deliverable;
  - multi-deliverable (3+) tasks.
Remaining test slots are filled proportionally by area. `search` is a disjoint
proportional-by-area sample (with some large tasks + research forced in so the
meta-harness can discover context-handling wins); `dev` ⊂ `search` and
`bringup` ⊂ `dev` are nested subsets for cheap iteration.

    uv run python splits/build_profile.py        # once, writes task_profile.json
    uv run python splits/build_split.py --force   # rebuild lab_split.json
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

HERE = Path(__file__).resolve().parent
PROFILE_PATH = HERE / "task_profile.json"
OUT_PATH = HERE / "lab_split.json"

SEED = 20260611
TEST_SIZE = 100
SEARCH_SIZE = 96
DEV_SIZE = 30
BRINGUP_SIZE = 10

# Coverage targets for the held-out test set.
TEST_MIN_LARGE = 6      # tasks in the top context-size band (incl. the XL one)
TEST_MIN_RESEARCH = 3
TEST_MIN_XLSX_DELIV = 2
TEST_MIN_PPTX_SRC = 1
TEST_MIN_MULTI_DELIV = 2  # 3+ deliverables
# search is the OPTIMIZATION set: deliberately over-weight large/hard tasks so the
# meta-harness has signal to discover context-handling wins (unlike test, which
# stays proportional for an unbiased estimate).
SEARCH_MIN_LARGE = 16
SEARCH_MIN_RESEARCH = 2


def _source_commit() -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(_vendor.VENDOR_ROOT), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def ctx_bucket_edges(rows: list[dict]) -> tuple[int, int, int]:
    toks = sorted(r["est_tokens"] for r in rows)
    n = len(toks)
    return toks[n // 4], toks[n // 2], toks[3 * n // 4]


def ctx_bucket(tok: int, edges: tuple[int, int, int]) -> str:
    q25, q50, q75 = edges
    if tok <= q25:
        return "S"
    if tok <= q50:
        return "M"
    if tok <= q75:
        return "L"
    return "XL"


def take(pool: list[dict], pred, k: int, chosen: dict, rng: random.Random) -> None:
    """Add up to k tasks satisfying pred (not already chosen), preferring new areas."""
    have = sum(1 for t in chosen.values() if pred(t))
    need = k - have
    if need <= 0:
        return
    cands = [t for t in pool if t["id"] not in chosen and pred(t)]
    covered = {t["area"] for t in chosen.values()}
    # prefer tasks whose area isn't yet covered, then deterministic shuffle
    rng.shuffle(cands)
    cands.sort(key=lambda t: t["area"] in covered)  # False (new area) sorts first
    for t in cands[:need]:
        chosen[t["id"]] = t


def proportional_pick(pool: list[dict], k: int, rng: random.Random) -> list[dict]:
    """Pick k tasks proportional to practice-area size (largest remainder)."""
    by_area: dict[str, list[dict]] = defaultdict(list)
    for t in pool:
        by_area[t["area"]].append(t)
    for a in by_area:
        rng.shuffle(by_area[a])
    areas = sorted(by_area)
    total = sum(len(by_area[a]) for a in areas)
    if k >= total:
        return list(pool)
    raw = {a: len(by_area[a]) / total * k for a in areas}
    base = {a: min(int(raw[a]), len(by_area[a])) for a in areas}
    rem = k - sum(base.values())
    for a in sorted(areas, key=lambda a: raw[a] - int(raw[a]), reverse=True):
        if rem <= 0:
            break
        if base[a] < len(by_area[a]):
            base[a] += 1
            rem -= 1
    out: list[dict] = []
    for a in areas:
        out.extend(by_area[a][: base[a]])
    return out


def fill_to_area_proportions(universe: list[dict], chosen: dict[str, dict], size: int, rng: random.Random) -> None:
    """Fill `chosen` up to `size` so per-area counts track the global proportions.

    Score = (target_count - current_count) per area, where target = global area
    fraction x size. Each step adds a task from the area with the largest deficit,
    so forced/over-represented areas wait while under-represented areas catch up.
    """
    area_total = Counter(t["area"] for t in universe)
    total = sum(area_total.values())
    targets = {a: area_total[a] / total * size for a in area_total}
    have = Counter(t["area"] for t in chosen.values())
    by_area: dict[str, list[dict]] = defaultdict(list)
    for t in universe:
        if t["id"] not in chosen:
            by_area[t["area"]].append(t)
    for a in by_area:
        rng.shuffle(by_area[a])
    while len(chosen) < size:
        avail = [a for a in by_area if by_area[a]]
        if not avail:
            break
        a = max(avail, key=lambda a: (targets.get(a, 0) - have[a], rng.random()))
        t = by_area[a].pop()
        chosen[t["id"]] = t
        have[a] += 1


def hist(rows: list[dict], key) -> dict:
    return dict(sorted(Counter(key(t) for t in rows).items(), key=lambda kv: (str(kv[0]))))


def coverage(rows: list[dict], edges) -> dict:
    return {
        "n": len(rows),
        "areas": len({t["area"] for t in rows}),
        "work_type": hist(rows, lambda t: t["work_type"]),
        "ctx_bucket": hist(rows, lambda t: ctx_bucket(t["est_tokens"], edges)),
        "gt_1m_tokens": sum(1 for t in rows if t["est_tokens"] > 1_000_000),
        "research": sum(1 for t in rows if t["work_type"] == "research"),
        "xlsx_deliverable": sum(1 for t in rows if t["has_xlsx_deliverable"]),
        "pptx_source": sum(1 for t in rows if t["has_pptx_src"]),
        "xlsx_source": sum(1 for t in rows if t["has_xlsx_src"]),
        "multi_deliverable_3plus": sum(1 for t in rows if t["n_deliverables"] >= 3),
        "max_tokens": max((t["est_tokens"] for t in rows), default=0),
    }


def build_test(rows: list[dict], edges, rng: random.Random) -> dict[str, dict]:
    chosen: dict[str, dict] = {}
    is_large = lambda t: ctx_bucket(t["est_tokens"], edges) == "XL" or t["est_tokens"] >= edges[2]
    # 1) all >1M matters
    take(rows, lambda t: t["est_tokens"] > 1_000_000, 999, chosen, rng)
    # 2) large context band (top quartile / XL), spread across areas
    take(rows, is_large, TEST_MIN_LARGE, chosen, rng)
    # 3) rare feature coverage
    take(rows, lambda t: t["work_type"] == "research", TEST_MIN_RESEARCH, chosen, rng)
    take(rows, lambda t: t["has_xlsx_deliverable"], TEST_MIN_XLSX_DELIV, chosen, rng)
    take(rows, lambda t: t["has_pptx_src"], TEST_MIN_PPTX_SRC, chosen, rng)
    take(rows, lambda t: t["n_deliverables"] >= 3, TEST_MIN_MULTI_DELIV, chosen, rng)
    # 4) >=1 per practice area
    for area in sorted({t["area"] for t in rows}):
        if not any(t["area"] == area for t in chosen.values()):
            take(rows, lambda t, a=area: t["area"] == a, 1, chosen, rng)
    # 5) fill to TEST_SIZE, scoring toward global per-area proportions
    fill_to_area_proportions(rows, chosen, TEST_SIZE, rng)
    return chosen


def main() -> None:
    ap = argparse.ArgumentParser(description="Build the frozen, coverage-maximizing LAB split")
    ap.add_argument("--force", action="store_true", help="Overwrite the committed lab_split.json")
    args = ap.parse_args()
    if OUT_PATH.exists() and not args.force:
        raise SystemExit(f"{OUT_PATH} exists (committed contract). Pass --force to regenerate.")
    if not PROFILE_PATH.exists():
        raise SystemExit(f"{PROFILE_PATH} missing. Run: uv run python splits/build_profile.py")

    rows = json.loads(PROFILE_PATH.read_text())
    by_id = {t["id"]: t for t in rows}
    edges = ctx_bucket_edges(rows)
    rng = random.Random(SEED)

    # ---- TEST (coverage-forced) ----
    test_map = build_test(rows, edges, rng)
    test_ids = set(test_map)

    # ---- SEARCH (disjoint), with some large + research forced ----
    pool = [t for t in rows if t["id"] not in test_ids]
    search_map: dict[str, dict] = {}
    is_large = lambda t: ctx_bucket(t["est_tokens"], edges) == "XL" or t["est_tokens"] >= edges[2]
    take(pool, is_large, SEARCH_MIN_LARGE, search_map, rng)
    take(pool, lambda t: t["work_type"] == "research", SEARCH_MIN_RESEARCH, search_map, rng)
    fill_to_area_proportions(pool, search_map, SEARCH_SIZE, rng)
    search_rows = list(search_map.values())

    # ---- DEV ⊂ SEARCH (ensure a large task), BRINGUP ⊂ DEV ----
    dev_map: dict[str, dict] = {}
    take(search_rows, is_large, 1, dev_map, rng)
    if len(dev_map) < DEV_SIZE:
        for t in proportional_pick([t for t in search_rows if t["id"] not in dev_map], DEV_SIZE - len(dev_map), rng):
            dev_map[t["id"]] = t
    dev_rows = list(dev_map.values())
    bringup = proportional_pick(dev_rows, BRINGUP_SIZE, rng)

    test_l = sorted(test_ids)
    search_l = sorted(search_map)
    dev_l = sorted(dev_map)
    bringup_l = sorted(t["id"] for t in bringup)

    split = {
        "seed": SEED,
        "source_repo": "https://github.com/harveyai/harvey-labs",
        "source_commit": _source_commit(),
        "note": (
            "Frozen, coverage-maximizing approximation of Harvey's unpublished split. "
            "test stratified by area and forced to cover context-size buckets (incl. the "
            ">1M-token matter), work_type (incl. research), xlsx/pptx handling, and "
            "multi-deliverable tasks. test disjoint from search; dev ⊂ search; bringup ⊂ dev. "
            "Task-id lists below are the reproducibility contract."
        ),
        "total_tasks": len(rows),
        "context_token_quartiles": {"q25": edges[0], "q50": edges[1], "q75": edges[2]},
        "counts": {"test": len(test_l), "search": len(search_l), "dev": len(dev_l), "bringup": len(bringup_l)},
        "coverage": {
            "test": coverage([by_id[i] for i in test_l], edges),
            "search": coverage([by_id[i] for i in search_l], edges),
            "dev": coverage([by_id[i] for i in dev_l], edges),
            "bringup": coverage([by_id[i] for i in bringup_l], edges),
        },
        "test": test_l,
        "search": search_l,
        "dev": dev_l,
        "bringup": bringup_l,
    }
    OUT_PATH.write_text(json.dumps(split, indent=2))

    print(f"wrote {OUT_PATH}")
    print(f"ctx quartiles: {edges}")
    for s in ("test", "search", "dev", "bringup"):
        c = split["coverage"][s]
        print(f"\n[{s}] n={c['n']} areas={c['areas']}/24 max_tok={c['max_tokens']:,}")
        print(f"   work_type={c['work_type']}  ctx={c['ctx_bucket']}")
        print(f"   >1M={c['gt_1m_tokens']} research={c['research']} xlsx_deliv={c['xlsx_deliverable']} "
              f"pptx_src={c['pptx_source']} multi3+={c['multi_deliverable_3plus']}")
    print(f"\noverlap test∩search={len(test_ids & set(search_l))}  dev⊂search={set(dev_l)<=set(search_l)}  bringup⊂dev={set(bringup_l)<=set(dev_l)}")


if __name__ == "__main__":
    main()
