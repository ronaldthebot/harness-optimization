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
meta-harness can discover context-handling wins); `dev` is one task per practice
area (context-bucket-spread) for cheap iteration, held out of `search` so the
three splits are mutually disjoint and dev is an independent gate.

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
SEARCH_SIZE = 200
DEV_SIZE = 24  # one per practice area

# Coverage targets for the held-out test set.
TEST_MIN_LARGE = 6      # tasks in the top context-size band (incl. the XL one)
TEST_MIN_RESEARCH = 3
TEST_MIN_XLSX_DELIV = 2
TEST_MIN_PPTX_SRC = 3
TEST_FORCE_DELIV_GE = 5   # force-include ALL very-many-deliverable tasks (11/8/7/6/5)
TEST_MIN_DELIV_3_4 = 3    # plus at least this many 3-4 deliverable tasks
TEST_FORCE_CRITERIA_GE = 150  # force-include the hardest tasks by rubric size (global max ~194)
TEST_FORCE_NDOCS_GE = 25      # force-include the most-document matters (global max 55 docs)
# search is the OPTIMIZATION set: deliberately over-weight large/hard tasks so the
# meta-harness has signal to discover context-handling wins (unlike test, which
# stays proportional for an unbiased estimate). Same procedure as test (floors +
# proportional-area fill), just with a much larger "large" floor.
SEARCH_MIN_LARGE = 40
SEARCH_MIN_RESEARCH = 4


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


def criteria_bucket(n: int) -> str:
    if n <= 40:
        return "c<=40"
    if n <= 60:
        return "c41-60"
    if n <= 100:
        return "c61-100"
    return "c>100"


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


def fill_to_proportions(universe: list[dict], chosen: dict[str, dict], size: int,
                        rng: random.Random, dims: list) -> None:
    """Fill `chosen` up to `size` so multiple dimensions track global proportions.

    `dims` is a list of (name, key_fn). For each dimension we target
    global_fraction(value) x size. Each step greedily adds the remaining task that
    most reduces the summed per-dimension deficit (target - current), jointly
    balancing e.g. practice area, work_type, and criteria bucket. Forced/over-
    represented values wait while under-represented ones catch up.
    """
    targets: dict = {}
    for name, key in dims:
        cnt = Counter(key(t) for t in universe)
        tot = sum(cnt.values())
        targets[name] = {v: cnt[v] / tot * size for v in cnt}
    have = {name: Counter(key(t) for t in chosen.values()) for name, key in dims}
    pool = [t for t in universe if t["id"] not in chosen]
    rng.shuffle(pool)

    def score(t: dict) -> float:
        return sum(targets[name].get(key(t), 0) - have[name][key(t)] for name, key in dims)

    while len(chosen) < size and pool:
        i = max(range(len(pool)), key=lambda i: (score(pool[i]), rng.random()))
        t = pool.pop(i)
        chosen[t["id"]] = t
        for name, key in dims:
            have[name][key(t)] += 1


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


def standard_dims() -> list:
    """Dimensions tracked toward global proportions by every subset's fill."""
    return [
        ("area", lambda t: t["area"]),
        ("work_type", lambda t: t["work_type"]),
        ("criteria", lambda t: criteria_bucket(t["n_criteria"])),
        ("xlsx_src", lambda t: t["has_xlsx_src"]),
        ("pptx_src", lambda t: t["has_pptx_src"]),
        ("xlsx_deliv", lambda t: t["has_xlsx_deliverable"]),
        ("eml", lambda t: t["has_eml"]),
    ]


def build_subset(pool: list[dict], size: int, rng: random.Random, *,
                 forces: list, dims: list, area_cover: bool = True) -> dict[str, dict]:
    """Shared procedure for all splits: forced inclusions + >=1/area + proportional fill.

    `forces` is a list of (predicate, count) applied first (hard extremes + coverage
    floors); `dims` is passed to `fill_to_proportions` to track global proportions on
    the remaining slots. test uses strict forces; search/dev use looser ones.
    """
    chosen: dict[str, dict] = {}
    for pred, k in forces:
        take(pool, pred, k, chosen, rng)
    if area_cover:
        for area in sorted({t["area"] for t in pool}):
            if not any(t["area"] == area for t in chosen.values()):
                take(pool, lambda t, a=area: t["area"] == a, 1, chosen, rng)
    fill_to_proportions(pool, chosen, size, rng, dims)
    return chosen


def build_dev(search_rows: list[dict], edges, rng: random.Random) -> dict[str, dict]:
    """One task per practice area (from search), balancing work_type, context, criteria.

    Same multi-dimensional balancing procedure as the other splits, applied within the
    one-task-per-area constraint (the leeway): for each area, pick the task that adds the
    currently least-represented work_type/context/criteria buckets.
    """
    by_area: dict[str, list[dict]] = defaultdict(list)
    for t in search_rows:
        by_area[t["area"]].append(t)
    for a in by_area:
        rng.shuffle(by_area[a])
    dev: dict[str, dict] = {}
    have: dict[str, Counter] = {"ctx": Counter(), "wt": Counter(), "cr": Counter()}
    keyfns = {
        "ctx": lambda t: ctx_bucket(t["est_tokens"], edges),
        "wt": lambda t: t["work_type"],
        "cr": lambda t: criteria_bucket(t["n_criteria"]),
    }
    for area in sorted(by_area, key=lambda a: rng.random()):
        t = min(
            by_area[area],
            key=lambda t: (sum(have[d][keyfns[d](t)] for d in have), rng.random()),
        )
        dev[t["id"]] = t
        for d in have:
            have[d][keyfns[d](t)] += 1
    return dev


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

    is_large = lambda t: t["est_tokens"] >= edges[2]

    # ---- TEST: strict forces (hard extremes + coverage floors) + proportional fill ----
    test_forces = [
        (lambda t: t["est_tokens"] > 1_000_000, 999),                  # the >1M matter
        (is_large, TEST_MIN_LARGE),                                    # large-context band
        (lambda t: t["work_type"] == "research", TEST_MIN_RESEARCH),
        (lambda t: t["has_xlsx_deliverable"], TEST_MIN_XLSX_DELIV),
        (lambda t: t["has_pptx_src"], TEST_MIN_PPTX_SRC),
        (lambda t: t["n_deliverables"] >= TEST_FORCE_DELIV_GE, 999),   # 11/8/7/6/5
        (lambda t: t["n_deliverables"] in (3, 4), TEST_MIN_DELIV_3_4),
        (lambda t: t["n_criteria"] >= TEST_FORCE_CRITERIA_GE, 999),    # hardest rubrics (max ~194)
        (lambda t: t["n_docs"] >= TEST_FORCE_NDOCS_GE, 999),           # most-document matters (max 55)
    ]
    test_map = build_subset(rows, TEST_SIZE, rng, forces=test_forces, dims=standard_dims())
    test_ids = set(test_map)

    # ---- SEARCH (disjoint): same procedure, more leeway (over-weight large, fewer floors) ----
    pool = [t for t in rows if t["id"] not in test_ids]
    search_forces = [
        (is_large, SEARCH_MIN_LARGE),                                  # over-weight large (optimization signal)
        (lambda t: t["work_type"] == "research", SEARCH_MIN_RESEARCH),
    ]
    search_map = build_subset(pool, SEARCH_SIZE, rng, forces=search_forces, dims=standard_dims())
    search_rows = list(search_map.values())

    # ---- DEV: one task per practice area, spread across context buckets ----
    # Drawn from the initial search sample (to match its area/context structure), then
    # REMOVED from search below so dev is an INDEPENDENT gate, not a subset of search.
    #
    # NOTE (kept deliberately, do not "clean up" in place): this draw-dev-from-search-
    # then-carve-it-out shape only exists to keep the *already-frozen* dev task list
    # byte-identical now that search must exclude it — all dev results are keyed to it.
    # If you ADAPT this to another dataset or REGENERATE from scratch, simplify to the
    # obvious form: build `test`, then `dev` (one-per-area from rows - test), then
    # `search` (from rows - test - dev) — three mutually disjoint sets, no carve-out/
    # top-up, and drop build_dev's dependency on `search_rows`.
    dev_map = build_dev(search_rows, edges, rng)

    # ---- Make SEARCH disjoint from DEV (and test), keeping |search| == SEARCH_SIZE ----
    # Drop the dev tasks and top back up from the remaining pool with the same
    # proportional fill. Done AFTER the dev draw so the RNG sequence for test/dev is
    # unchanged (those frozen lists reproduce identically; only search's 24 dev slots
    # are swapped for fresh non-dev/non-test tasks).
    for d in dev_map:
        search_map.pop(d, None)
    universe = [t for t in rows if t["id"] not in test_ids and t["id"] not in dev_map]
    fill_to_proportions(universe, search_map, SEARCH_SIZE, rng, standard_dims())

    test_l = sorted(test_ids)
    search_l = sorted(search_map)
    dev_l = sorted(dev_map)

    split = {
        "seed": SEED,
        "source_repo": "https://github.com/harveyai/harvey-labs",
        "source_commit": _source_commit(),
        "note": (
            "Frozen, coverage-maximizing approximation of Harvey's unpublished split. "
            "test stratified by area and forced to cover context-size buckets (incl. the "
            ">1M-token matter), work_type (incl. research), xlsx/pptx handling, and "
            "multi-deliverable tasks. All splits use the same procedure (forced extremes + "
            ">=1/area + multi-dimensional proportional fill over area/work_type/criteria/xlsx); "
            "search (optimization set) uses looser forces and over-weights large tasks. "
            "test, search, and dev are MUTUALLY DISJOINT; dev is one task per practice area "
            "(drawn with search's structure, then held out of search so it is an independent "
            "gate). Task-id lists below are the reproducibility contract."
        ),
        "total_tasks": len(rows),
        "context_token_quartiles": {"q25": edges[0], "q50": edges[1], "q75": edges[2]},
        "counts": {"test": len(test_l), "search": len(search_l), "dev": len(dev_l)},
        "coverage": {
            "test": coverage([by_id[i] for i in test_l], edges),
            "search": coverage([by_id[i] for i in search_l], edges),
            "dev": coverage([by_id[i] for i in dev_l], edges),
        },
        "test": test_l,
        "search": search_l,
        "dev": dev_l,
    }
    OUT_PATH.write_text(json.dumps(split, indent=2))

    print(f"wrote {OUT_PATH}")
    print(f"ctx quartiles: {edges}")
    for s in ("test", "search", "dev"):
        c = split["coverage"][s]
        print(f"\n[{s}] n={c['n']} areas={c['areas']}/24 max_tok={c['max_tokens']:,}")
        print(f"   work_type={c['work_type']}  ctx={c['ctx_bucket']}")
        print(f"   >1M={c['gt_1m_tokens']} research={c['research']} xlsx_deliv={c['xlsx_deliverable']} "
              f"pptx_src={c['pptx_source']} multi3+={c['multi_deliverable_3plus']}")
    print(f"\noverlap test∩search={len(test_ids & set(search_l))}  "
          f"dev∩search={len(set(dev_l) & set(search_l))}  dev∩test={len(set(dev_l) & test_ids)}  "
          f"|search|={len(search_l)}")


if __name__ == "__main__":
    main()
