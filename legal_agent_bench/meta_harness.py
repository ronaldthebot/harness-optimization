"""Meta-harness optimization loop for Harvey LAB.

Outer loop: evaluate the current frontier harness, ask a Claude proposer (run on
the CLI *subscription*, not an API key) to read the run history + failed/passed
trajectories and write ONE new candidate harness (``agents/<name>.py``, copied and
adapted from the current frontier so wins compound), then benchmark it on the dev
subset and update the frontier by **cost-adjusted pooled criterion pass rate**
(with an all-pass guardrail). ``test`` is held out for final reporting only.

    uv run python meta_harness.py --iterations 5 --eval-subset dev

The proposer uses the subscription: we strip ANTHROPIC_API_KEY before calling it
and restore it afterwards so the LAB judge (eval phase) keeps using the key.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime
from pathlib import Path

import _vendor  # noqa: F401
from dotenv import load_dotenv

import claude_wrapper
from benchmark import run_benchmark
from run_task import DEFAULT_BILL_TO, DEFAULT_JUDGE, DEFAULT_MODEL, RESULTS_DIR

ROOT = Path(__file__).resolve().parent
AGENTS_DIR = ROOT / "agents"
LOGS_DIR = ROOT / "logs" / "meta"
SKILL_DIR = ROOT / ".claude" / "skills" / "meta-harness-legal-agent-bench"
FRONTIER = LOGS_DIR / "frontier.json"
SUMMARY = LOGS_DIR / "evolution_summary.jsonl"
PENDING = LOGS_DIR / "pending_eval.json"
SPLIT_PATH = ROOT / "splits" / "lab_split.json"

BASELINE = "baseline_vanilla"
PROPOSER_TOOLS = ["Read", "Glob", "Grep", "Edit", "Write", "Bash", "Agent", "WebSearch", "WebFetch"]

#: Token budget at which the cost penalty equals one full `cost_lambda`. A harness
#: averaging this many tokens/run is docked `cost_lambda` from its pooled score.
COST_REF_TOKENS = 1_000_000


def adjusted_score(agg: dict, cfg: dict) -> float:
    """Pooled criterion pass rate minus a token-cost penalty.

    The penalty discourages spending (e.g. best-of-N / heavy self-review) tokens for
    marginal accuracy: a harness using ``COST_REF_TOKENS`` tokens/run loses
    ``cfg['cost_lambda']`` from its score.
    """
    penalty = cfg["cost_lambda"] * (agg["mean_total_tokens"] / COST_REF_TOKENS)
    return agg["pooled_criterion_pass_rate"] - penalty


def _load_env() -> None:
    load_dotenv(ROOT.parent / ".env", override=False)
    load_dotenv(ROOT / ".env", override=False)


def evaluate_harness(harness: str, *, iteration: int, cfg: dict) -> dict:
    """Benchmark a harness on the eval subset; return its aggregate metrics."""
    group = f"iter{iteration}-{harness}" if iteration >= 0 else "baseline"
    summary = run_benchmark(
        subset=cfg["eval_subset"],
        tasks_arg=None,
        group=group,
        model=cfg["model"],
        judge_model=cfg["judge_model"],
        bill_to=cfg["bill_to"],
        no_sandbox=cfg["no_sandbox"],
        max_turns=cfg["max_turns"],
        trials=cfg["trials"],
        parallel=cfg["parallel"],
        judge_parallel=cfg["judge_parallel"],
        harness=(None if harness == BASELINE else harness),
        force=False,
    )
    return summary["aggregate"]


def update_frontier(harness: str, agg: dict, cfg: dict, group: str | None = None) -> dict:
    """Promote ``harness`` to the frontier iff it clears the promotion gate.

    Promotion requires the **cost-adjusted** pooled criterion pass rate to beat the
    incumbent by at least ``cfg['min_delta']`` (a margin against single-run noise).
    The first/seed harness (empty frontier) always installs. ``group`` is the
    results subdir (``results/dev/<group>/``) holding the harness's cached per-task
    dev scores, recorded so the next proposer compares against them instead of
    re-running the frontier.
    """
    frontier = json.loads(FRONTIER.read_text()) if FRONTIER.exists() else {}
    cand = adjusted_score(agg, cfg)
    incumbent = frontier.get("best_adjusted_score", -1.0)
    seeding = not frontier
    # Guardrail: pooled criterion is the dense objective, but never promote a candidate
    # whose (sparse) all-pass rate craters vs the incumbent, even if pooled improves.
    allpass_ok = agg["all_pass_rate"] >= frontier.get("best_all_pass_rate", -1.0) - cfg["allpass_tolerance"]
    if not seeding and cand > incumbent + cfg["min_delta"] and not allpass_ok:
        print(f"  [meta] '{harness}' blocked by all-pass guardrail: all-pass "
              f"{agg['all_pass_rate']:.1%} < frontier {frontier['best_all_pass_rate']:.1%} "
              f"- {cfg['allpass_tolerance']:.0%} tolerance.")
    if seeding or (cand > incumbent + cfg["min_delta"] and allpass_ok):
        frontier = {
            "best_harness": harness,
            "best_group": group,
            "best_score": agg["pooled_criterion_pass_rate"],
            "best_adjusted_score": cand,
            "best_all_pass_rate": agg["all_pass_rate"],
            "best_mean_tokens": round(agg["mean_total_tokens"]),
            "updated_at": datetime.now().isoformat(),
        }
        FRONTIER.write_text(json.dumps(frontier, indent=2))
    return json.loads(FRONTIER.read_text())


def log_iteration(iteration: int, candidate: dict, agg: dict, frontier: dict) -> None:
    with open(SUMMARY, "a") as f:
        f.write(
            json.dumps(
                {
                    "iteration": iteration,
                    "harness": candidate.get("name"),
                    "hypothesis": candidate.get("hypothesis", ""),
                    "changes": candidate.get("changes", ""),
                    "fix_tasks": candidate.get("fix_tasks", []),
                    "regression_tasks": candidate.get("regression_tasks", []),
                    "observed": candidate.get("observed", ""),
                    "dev_pooled_criterion_pass_rate": round(agg["pooled_criterion_pass_rate"], 4),
                    "all_pass_rate": round(agg["all_pass_rate"], 4),
                    "n_runs": agg["n_runs"],
                    "n_errors": agg["n_errors"],
                    "frontier_best": frontier.get("best_harness"),
                    "frontier_score": round(frontier.get("best_score", 0.0), 4),
                    "ts": datetime.now().isoformat(),
                }
            )
            + "\n"
        )


def _history_digest() -> str:
    """Summarize the frontier lineage + evaluated-but-not-promoted candidates.

    Surfaced to the proposer so it (a) knows exactly which mechanisms are already
    stacked in the current frontier, and (b) can COMPOUND a validated mechanism that
    never got promoted instead of re-deriving it or orphaning it — the dominant waste
    observed historically (e.g. a validated fix branched off the wrong parent and was
    never stacked onto the true frontier).
    """
    if not SUMMARY.exists():
        return "(no iteration history yet)"
    rows = [json.loads(line) for line in SUMMARY.read_text().splitlines() if line.strip()]
    promoted: list[str] = []
    for r in rows:
        fb = r.get("frontier_best")
        if fb and fb not in promoted:
            promoted.append(fb)
    best_by_name: dict[str, dict] = {}
    for r in rows:
        h = r.get("harness")
        if h and h != BASELINE and h not in promoted:
            prev = best_by_name.get(h)
            if prev is None or r.get("dev_pooled_criterion_pass_rate", 0) > prev.get("dev_pooled_criterion_pass_rate", 0):
                best_by_name[h] = r
    lines = [f"Frontier lineage (mechanisms already stacked, oldest->newest): {' -> '.join(promoted) or '(none)'}"]
    if best_by_name:
        lines.append(
            "Evaluated but NOT promoted — a candidate here may be a real mechanism lost to "
            "eval noise (esp. deterministic/strictly-additive ones). If one is NOT already in "
            "the lineage above, COMPOUNDING it onto the current frontier is often higher-value "
            "than a brand-new idea:"
        )
        for h, r in sorted(best_by_name.items(), key=lambda kv: -kv[1].get("dev_pooled_criterion_pass_rate", 0)):
            lines.append(
                f"  - {h}: dev pooled {r.get('dev_pooled_criterion_pass_rate', 0):.1%}, "
                f"all-pass {r.get('all_pass_rate', 0):.1%}"
            )
    return "\n".join(lines)


def propose(iteration: int, frontier: dict, cfg: dict) -> list[dict]:
    """Call the Claude subscription proposer to write a new candidate harness."""
    best = frontier.get("best_harness") or BASELINE
    best_group = frontier.get("best_group")
    cached_frontier = f"results/dev/{best_group}/" if best_group else "results/dev/ (the frontier's last gate run)"
    prompt = (
        f"Run iteration {iteration} of the LAB meta-harness loop.\n"
        f"Model under eval: {cfg['model']} (fixed).\n"
        f"Current frontier: {best} @ "
        f"{frontier.get('best_score', 0):.1%} pooled criterion pass rate (on dev).\n"
        f"**Copy the frontier harness ({best})** to your new agents/<name>.py and adapt the copy "
        f"directly, so your ONE new mechanism compounds on top of every prior win "
        f"(cp agents/{best}.py agents/<name>.py, then edit). A/B your candidate against {best}, "
        f"not the vanilla baseline.\n\n"
        f"{_history_digest()}\n\n"
        f"Run history and trajectories:\n"
        f"- frontier: {FRONTIER}\n"
        f"- evolution summary: {SUMMARY}\n"
        f"- past runs (transcripts/scores): results/dev, results/custom "
        f"(NEVER results/test — held-out, leakage)\n"
        f"- per-task stats for selecting eval tasks: {ROOT / 'splits' / 'task_profile.json'}\n"
        f"- existing candidate harnesses: {AGENTS_DIR}\n\n"
        f"Evaluation is EXPENSIVE. **Do NOT re-run the frontier** — its per-task dev scores are "
        f"already cached at {cached_frontier} (read those scores.json). Per SKILL.md: implement ONE "
        f"candidate, use task_profile.json to pick a fix slice (>=5 dev tasks where it should help) "
        f"+ a >=5-task regression slice, run ONLY your candidate on them, and compare to the "
        f"frontier's cached scores for those same tasks:\n"
        f"  uv run python benchmark.py --tasks <ids> --harness <name> --no-sandbox --parallel 4\n"
        f"Iterate until the fix slice improves vs the frontier's cached scores with no regression. "
        f"Only then write pending_eval.json to {PENDING} (include fix_tasks/regression_tasks/observed). "
        f"The outer loop will then evaluate your candidate on the full dev set (the gate)."
    )

    os.environ.pop("CLAUDECODE", None)
    saved_key = os.environ.pop("ANTHROPIC_API_KEY", None)  # force subscription auth
    try:
        result = claude_wrapper.run(
            prompt=prompt,
            model="claude-opus-4-8",  # pinned for reproducibility (not the moving "opus" alias)
            allowed_tools=PROPOSER_TOOLS,
            skills=[str(SKILL_DIR)],
            cwd=str(ROOT),
            log_dir=str(LOGS_DIR / "proposer_sessions"),
            name=f"iter{iteration}",
            timeout_seconds=cfg["propose_timeout"],
            effort="max",
        )
    finally:
        if saved_key:
            os.environ["ANTHROPIC_API_KEY"] = saved_key

    if result.exit_code != 0:
        # Don't bail yet: a long session that hit the Claude limit / timeout often wrote a
        # complete pending_eval.json (and its candidate file) before dying — honor it.
        print(f"  proposer exited {result.exit_code}: {(result.stderr or '')[:200]}")
    result.show()
    # Leakage audit: reject the iteration if the proposer touched the held-out test set.
    if _touched_test(result):
        print("  [meta] LEAKAGE: proposer accessed the held-out test set — discarding this iteration.")
        return []
    if not PENDING.exists():
        print("  proposer wrote no pending_eval.json")
        return []
    try:
        return json.loads(PENDING.read_text()).get("candidates", [])
    except (json.JSONDecodeError, ValueError):
        print("  pending_eval.json is unparseable (likely truncated when the session died)")
        return []


def _touched_test(result) -> bool:
    """True if any proposer tool call read/ran against the held-out test split.

    Robust (no filesystem mutation): scans logged tool-call inputs and file reads for
    (a) the results/test dir or a `test` subset selection, and (b) any held-out
    test-split *task id* — which catches reading a test task's files directly under
    vendor/ or selecting it with --tasks, not just the results dir. The substantive
    protection is that the loop never uses test for any decision (frontier is
    dev-based) and the harness must stay general; this flags an accidental peek so we
    can drop the iteration.
    """
    needles = ["results/test/", "results\\test\\", "--subset test", "subset=test"]
    if SPLIT_PATH.exists():
        needles += json.loads(SPLIT_PATH.read_text())["test"]
    blobs = [json.dumps(getattr(tc, "input", {}), default=str) for tc in result.tool_calls]
    blobs += list(getattr(result, "files_read", {}) or {})
    hay = "\n".join(blobs)
    return any(n in hay for n in needles)


def audit_slices(candidate: dict, min_slice: int) -> list[str]:
    """Blocking reasons if a candidate's declared validation slices break the rules.

    Checks what the SKILL instructs: each of fix_tasks / regression_tasks should have
    >= ``min_slice`` tasks drawn from the ``dev`` split (the proposer's cheap pre-check
    pool, which is also the gate); the held-out ``test`` split must never appear. This is
    advisory — the loop warns but still evaluates (the full dev eval is the real gate).
    """
    split = json.loads(SPLIT_PATH.read_text())
    dev = set(split["dev"])
    reasons: list[str] = []
    for key in ("fix_tasks", "regression_tasks"):
        tasks = candidate.get(key) or []
        if len(tasks) < min_slice:
            reasons.append(f"{key} has {len(tasks)} tasks (< {min_slice} recommended)")
        off_dev = [t for t in tasks if t not in dev]
        if off_dev:
            reasons.append(f"{key} has non-dev tasks (validate on dev; test is held out): {off_dev}")
    return reasons


def validate_candidate(name: str) -> bool:
    """Import-check a candidate harness module."""
    import subprocess

    r = subprocess.run(
        ["uv", "run", "python", "-c", f"from agents.{name} import Harness; Harness()"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )
    if r.returncode != 0:
        print(f"  import FAIL {name}: {(r.stderr or '')[-300:]}")
    return r.returncode == 0


def main() -> None:
    p = argparse.ArgumentParser(description="Meta-harness loop for Harvey LAB")
    p.add_argument("--iterations", type=int, default=5)
    p.add_argument("--eval-subset", default="dev", help="Split subset to optimize on (dev; test is held out)")
    p.add_argument("--trials", type=int, default=3,
                   help="Rollouts per task on the eval subset; >1 averages out model noise so a "
                        "lucky single run can't win the frontier")
    p.add_argument("--min-delta", type=float, default=0.01,
                   help="Min cost-adjusted pooled-criterion improvement (fraction) over the incumbent "
                        "to promote. 1% lets directionally-real, all-pass-corroborated gains compound "
                        "(3% was empirically too strict — it blocked stacked +1.5-1.8pp wins on dev "
                        "at trials=3)")
    p.add_argument("--cost-lambda", type=float, default=0.01,
                   help=f"Token-cost penalty weight: a harness averaging {COST_REF_TOKENS:,} "
                        "tokens/run is docked this much (pooled fraction) when promoting. 0.01 = "
                        "~1pp per 1M tokens, so a real accuracy gain isn't killed by moderate added "
                        "cost (0.02 was too steep); raise it if deployment token cost matters more")
    p.add_argument("--allpass-tolerance", type=float, default=0.05,
                   help="Max allowed drop (fraction) in all-pass rate vs the incumbent before a "
                        "candidate is blocked from promotion, even if pooled criterion improves")
    p.add_argument("--min-slice", type=int, default=5,
                   help="Recommended min tasks in EACH of the proposer's fix_tasks / regression_tasks "
                        "(from dev); under-validated candidates are flagged but still evaluated")
    p.add_argument("--parallel", type=int, default=8)
    p.add_argument("--judge-parallel", type=int, default=16)
    p.add_argument("--max-turns", type=int, default=200)
    p.add_argument("--no-sandbox", action="store_true")
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--judge-model", default=DEFAULT_JUDGE)
    p.add_argument("--bill-to", default=DEFAULT_BILL_TO)
    p.add_argument("--propose-timeout", type=int, default=10800,
                   help="Proposer session timeout (s); larger now that it runs its own targeted evals")
    p.add_argument("--skip-baseline", action="store_true")
    args = p.parse_args()

    _load_env()
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    cfg = {
        "eval_subset": args.eval_subset,
        "trials": args.trials,
        "parallel": args.parallel,
        "judge_parallel": args.judge_parallel,
        "max_turns": args.max_turns,
        "no_sandbox": args.no_sandbox,
        "model": args.model,
        "judge_model": args.judge_model,
        "bill_to": (args.bill_to or None),
        "propose_timeout": args.propose_timeout,
        "min_delta": args.min_delta,
        "cost_lambda": args.cost_lambda,
        "allpass_tolerance": args.allpass_tolerance,
        "min_slice": args.min_slice,
    }

    # Seed the frontier with the baseline on the eval subset. Only run it if it hasn't
    # been computed yet; reuse the cached summary otherwise.
    baseline_summary = RESULTS_DIR / args.eval_subset / "baseline.summary.json"
    cached = json.loads(baseline_summary.read_text()) if baseline_summary.exists() else None
    if args.skip_baseline:
        pass
    elif FRONTIER.exists():
        print("[meta] frontier already exists — skipping baseline eval.")
    elif cached and cached["trials"] == args.trials:
        agg = cached["aggregate"]
        fr = update_frontier(BASELINE, agg, cfg, group="baseline")
        log_iteration(0, {"name": BASELINE, "hypothesis": "vanilla baseline"}, agg, fr)
        print(f"[meta] cached baseline at {baseline_summary} ({args.trials} trials) — skipping "
              f"baseline eval (pooled {agg['pooled_criterion_pass_rate']:.1%}).")
    else:
        print(f"[meta] evaluating baseline '{BASELINE}' on {args.eval_subset} ({args.trials} trials)")
        agg = evaluate_harness(BASELINE, iteration=-1, cfg=cfg)
        fr = update_frontier(BASELINE, agg, cfg, group="baseline")
        log_iteration(0, {"name": BASELINE, "hypothesis": "vanilla baseline"}, agg, fr)
        print(f"[meta] baseline pooled criterion pass rate: {agg['pooled_criterion_pass_rate']:.1%}")

    for it in range(1, args.iterations + 1):
        frontier = json.loads(FRONTIER.read_text()) if FRONTIER.exists() else {}
        print(f"\n[meta] === iteration {it} ===  frontier={frontier.get('best_harness')} @ {frontier.get('best_score', 0):.1%}")
        if PENDING.exists():
            PENDING.unlink()

        t0 = time.time()
        candidates = propose(it, frontier, cfg)
        print(f"[meta] proposed {len(candidates)} candidate(s) in {time.time() - t0:.0f}s")
        for c in candidates:
            name = c.get("name")
            if not name or not validate_candidate(name):
                continue
            slice_issues = audit_slices(c, cfg["min_slice"])
            if slice_issues:
                # Don't discard the candidate (the proposer session is already spent and the
                # dev eval is the real gate) — just flag the weak self-validation.
                print(f"[meta] NOTE '{name}' under-validated by the proposer "
                      f"(evaluating on dev anyway): {slice_issues}")
            print(f"[meta] evaluating candidate '{name}': {c.get('hypothesis', '')[:80]}")
            agg = evaluate_harness(name, iteration=it, cfg=cfg)
            fr = update_frontier(name, agg, cfg, group=f"iter{it}-{name}")
            log_iteration(it, c, agg, fr)
            delta = agg["pooled_criterion_pass_rate"] - frontier.get("best_score", 0.0)
            print(
                f"[meta] '{name}': {agg['pooled_criterion_pass_rate']:.1%} criterion "
                f"({delta:+.1%} vs frontier), all-pass {agg['all_pass_rate']:.1%}"
            )

    frontier = json.loads(FRONTIER.read_text()) if FRONTIER.exists() else {}
    print(f"\n[meta] done. frontier: {frontier.get('best_harness')} @ {frontier.get('best_score', 0):.1%}")


if __name__ == "__main__":
    main()
