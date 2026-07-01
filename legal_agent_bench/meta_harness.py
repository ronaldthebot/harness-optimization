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
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

import _vendor  # noqa: F401
from dotenv import load_dotenv

import claude_wrapper
from benchmark import run_benchmark
from run_task import DEFAULT_BILL_TO, DEFAULT_JUDGE, DEFAULT_MODEL, RESULTS_DIR

ROOT = Path(__file__).resolve().parent
AGENTS_DIR = ROOT / "agents"
# Meta-loop state and proposer session logs live under the shared ``output/`` root
# (synced to the HF bucket joelniklaus/LAB-results).
LOGS_DIR = ROOT / "output" / "logs" / "meta"
SKILL_DIR = ROOT / ".claude" / "skills" / "meta-harness-legal-agent-bench"
FRONTIER = LOGS_DIR / "frontier.json"
SUMMARY = LOGS_DIR / "evolution_summary.jsonl"
PENDING = LOGS_DIR / "pending_eval.json"
LOOP_STATE = LOGS_DIR / "loop_state.json"
SPLIT_PATH = ROOT / "splits" / "lab_split.json"

BASELINE = "baseline_vanilla"
PROPOSER_TOOLS = ["Read", "Glob", "Grep", "Edit", "Write", "Bash", "Agent", "WebSearch", "WebFetch"]

#: Token budget at which the cost penalty equals one full `cost_lambda`. A harness
#: averaging this many tokens/run is docked `cost_lambda` from its blended score.
COST_REF_TOKENS = 1_000_000


def adjusted_score(agg: dict, cfg: dict) -> float:
    """Blended promotion score: dense pooled rate + an all-pass bonus - a light cost penalty.

    Single objective the frontier gate optimizes:

        score = pooled_criterion_rate + allpass_weight * all_pass_rate - cost_penalty

    - **pooled criterion rate** is the dense, low-variance primary signal.
    - **all-pass rate** is LAB's headline (whole-task success). It's sparse/noisy on the
      small dev set, so it enters as a *weighted bonus* (``allpass_weight``, default 0.5)
      rather than a hard gate — a candidate that reliably finishes more whole tasks is
      rewarded, not merely guarded against. At ``0.5`` a single all-pass run (~1.4pp at
      trials=3) moves the score < ``min_delta``, so one lucky run can't promote alone, but
      a real pooled nudge + an all-pass gain compounds over the bar.
    - **cost** is a deliberately *small* penalty (``cost_lambda`` per ``COST_REF_TOKENS``)
      so a much pricier harness isn't promoted for a marginal gain, without letting normal
      token variation dominate the gate.
    """
    bonus = cfg["allpass_weight"] * agg["all_pass_rate"]
    penalty = cfg["cost_lambda"] * (agg["mean_total_tokens"] / COST_REF_TOKENS)
    return agg["pooled_criterion_pass_rate"] + bonus - penalty


def _load_env() -> None:
    load_dotenv(ROOT.parent / ".env", override=False)
    load_dotenv(ROOT / ".env", override=False)


def _load_loop_state() -> dict | None:
    """Persisted cross-run loop state: {completed_iterations, model, subset}, or None."""
    return json.loads(LOOP_STATE.read_text()) if LOOP_STATE.exists() else None


def _save_loop_state(completed: int, model: str, subset: str) -> None:
    """Record the global iteration count so the next launch continues the numbering."""
    LOOP_STATE.write_text(json.dumps(
        {"completed_iterations": completed, "model": model, "subset": subset,
         "updated_at": datetime.now().isoformat()}, indent=2))


def _archive_meta_state(subset: str) -> None:
    """Move frontier/history/state and prior candidate dev runs aside for a clean restart.

    Keeps the cached ``baseline`` dev eval (re-used to re-seed cheaply); archives only the
    frontier file, evolution log, loop state, any pending candidate, and the ``iterNN-*``
    candidate result dirs into timestamped ``*-archive-<ts>`` locations.
    """
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    meta_archive = LOGS_DIR / f"archive-{ts}"
    meta_archive.mkdir(parents=True, exist_ok=True)
    for f in (FRONTIER, SUMMARY, PENDING, LOOP_STATE):
        if f.exists():
            f.rename(meta_archive / f.name)
    dev_dir = RESULTS_DIR / subset
    iter_groups = sorted(d for d in dev_dir.glob("iter*-*") if d.is_dir()) if dev_dir.exists() else []
    if iter_groups:
        dev_archive = RESULTS_DIR / f"{subset}-archive-{ts}"
        dev_archive.mkdir(parents=True, exist_ok=True)
        for d in iter_groups:
            d.rename(dev_archive / d.name)
    print(f"[meta] --restart: archived prior frontier/history to {meta_archive}"
          + (f" and {len(iter_groups)} candidate dirs to {dev_archive}" if iter_groups else ""))


def evaluate_harness(harness: str, *, iteration: int, cfg: dict) -> dict:
    """Benchmark a harness on the eval subset; return its aggregate metrics."""
    group = f"iter{iteration:02d}-{harness}" if iteration >= 0 else "baseline"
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

    Promotion requires the **blended score** (``adjusted_score``: pooled + all-pass bonus
    - cost) to beat the incumbent by at least ``cfg['min_delta']`` (a margin against
    single-run noise). The first/seed harness (empty frontier) always installs. ``group``
    is the results subdir (``output/results/dev/<group>/``) holding the harness's cached per-task
    dev scores, recorded so the next proposer compares against them instead of re-running
    the frontier.
    """
    frontier = json.loads(FRONTIER.read_text()) if FRONTIER.exists() else {}
    seeding = not frontier
    cand = adjusted_score(agg, cfg)
    # Recompute the incumbent's blended score under the CURRENT cfg rather than trusting the
    # stored value: the weights (cost_lambda / allpass_weight) can differ between runs, and
    # comparing a challenger's fresh score to one computed under old weights is
    # apples-to-oranges (it let a worse harness promote at a weight boundary). Recomputing
    # from the incumbent's stored raw components keeps both sides weight-consistent.
    incumbent = -1.0 if seeding else adjusted_score(
        {"pooled_criterion_pass_rate": frontier["best_score"],
         "all_pass_rate": frontier["best_all_pass_rate"],
         "mean_total_tokens": frontier["best_mean_tokens"]},
        cfg,
    )
    if seeding or cand > incumbent + cfg["min_delta"]:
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


def _seconds_until(hour12: int, minute: int, ampm: str) -> int:
    """Seconds from now until the next occurrence of a 12h clock time (local)."""
    now = datetime.now()
    hour = hour12 % 12 + (12 if ampm.lower() == "pm" else 0)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return int((target - now).total_seconds())


class ProposerAuthError(RuntimeError):
    """The proposer failed because the Claude subscription credentials are invalid.

    Distinct from a session limit (which auto-resume waits out): an expired OAuth
    token can only be fixed by re-running ``claude`` interactively to re-login, so the
    loop stops instead of burning the remaining iteration budget on instant 401s.
    """


def _auth_failed(result) -> bool:
    """True if the proposer died on an authentication failure (expired OAuth token)."""
    text = f"{getattr(result, 'text', '') or ''} {getattr(result, 'stderr', '') or ''}".lower()
    return "authenticat" in text or "invalid authentication" in text


def _resume_wait(result) -> int | None:
    """Seconds to wait before resuming an interrupted proposer, or None if not resumable.

    Recoverable interruptions are the Claude **session limit** (wait until its reset),
    a **timeout** (resume promptly), and a transient **Anthropic server error** (5xx /
    overloaded) that kills the turn mid-work — the session is still resumable, so we
    continue it after a short backoff rather than losing the whole iteration. Anything
    else (e.g. the proposer cleanly finished without submitting) is not auto-resumed.
    """
    text = f"{getattr(result, 'text', '') or ''} {getattr(result, 'stderr', '') or ''}".lower()
    limited = "session limit" in text
    timed_out = result.exit_code == 124
    server_error = any(s in text for s in ("internal server error", "overloaded", "server_error",
                                           "500 internal", "529"))
    if limited:
        m = re.search(r"resets\s+(\d{1,2}):(\d{2})\s*([ap]m)", text)
        return _seconds_until(int(m[1]), int(m[2]), m[3]) + 120 if m else 1800
    if timed_out:
        return 5  # timeout: resume promptly
    if server_error:
        return 30  # transient Anthropic 5xx mid-turn: brief backoff, then continue the session
    return None


def _run_proposer(prompt: str, iteration: int, cfg: dict, resume: str | None = None):
    """One proposer (sub)session via the subscription. resume=<session_id> continues it."""
    return claude_wrapper.run(
        prompt=prompt,
        model="claude-opus-4-8",  # pinned for reproducibility (not the moving "opus" alias)
        allowed_tools=PROPOSER_TOOLS,
        skills=(None if resume else [str(SKILL_DIR)]),  # resumed session already has the skill
        cwd=str(ROOT),
        log_dir=str(LOGS_DIR / "proposer_sessions"),
        name=f"iter{iteration:02d}",  # finalized to iterNN-<harness> (or deleted) after the session
        timeout_seconds=cfg["propose_timeout"],
        effort="max",
        resume=resume,
    )


def _finalize_session_dirs(session_dirs: list[str], candidates: list[dict], iteration: int) -> None:
    """Label proposer traces consistently (without deleting any).

    The productive iteration's last session folder is renamed to ``<timestamp>_iterNN-<harness>``
    (NN == the global iteration, which equals ``iteration`` here since the loop advances the
    counter to it on success). Every other folder (earlier failed/resume attempts, or a
    no-result iteration from leakage/auth/empty) is labeled ``<timestamp>_noresult`` and KEPT
    for forensics.
    """
    dirs = [Path(d) for d in session_dirs if d]
    name = candidates[0]["name"] if (candidates and candidates[0].get("name")) else None
    if name:
        keep = dirs[-1]
        ts = keep.name.split("_iter")[0]
        keep.rename(keep.parent / f"{ts}_iter{iteration:02d}-{name}")
        dirs = dirs[:-1]
    for d in dirs:
        target = d.parent / f"{d.name.split('_iter')[0]}_noresult"
        if d != target:
            d.rename(target)


def propose(iteration: int, frontier: dict, cfg: dict) -> list[dict]:
    """Call the Claude subscription proposer to write a new candidate harness.

    Auto-resumes the session if it is interrupted by the Claude session limit or a
    timeout before submitting (waiting for the limit reset), so a long iteration is
    not lost to the Team-plan quota — up to ``cfg['max_resume']`` resumes.
    """
    best = frontier.get("best_harness") or BASELINE
    best_group = frontier.get("best_group")
    cached_frontier = (
        f"output/results/dev/{best_group}/" if best_group else "output/results/dev/ (the frontier's last gate run)"
    )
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
        f"- past runs (transcripts/scores): output/results/dev, output/results/custom "
        f"(NEVER output/results/test — held-out, leakage)\n"
        f"- per-task stats for selecting eval tasks: {ROOT / 'splits' / 'task_profile.json'}\n"
        f"- existing candidate harnesses: {AGENTS_DIR}\n"
        f"- put any throwaway analysis/validation scripts in proposer-scripts/ (gitignored), "
        f"not scripts/ or agents/\n\n"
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

    resume_followup = (
        f"Continue iteration {iteration} where you left off: finish validating your candidate "
        f"against the frontier's cached dev scores (do NOT re-run the frontier), and write "
        f"pending_eval.json to {PENDING} with name/hypothesis/changes/fix_tasks/regression_tasks/"
        f"observed. If it isn't a real, regression-free improvement, refine it or try the next "
        f"mechanism, then submit."
    )
    os.environ.pop("CLAUDECODE", None)
    saved_key = os.environ.pop("ANTHROPIC_API_KEY", None)  # force subscription auth
    session_dirs: list[str] = []
    try:
        result = _run_proposer(prompt, iteration, cfg)
        session_dirs.append(result.log_dir)
        # Auto-resume: if the session was interrupted (Claude session limit / timeout) before
        # submitting, resume it (waiting for the limit reset) rather than losing the iteration.
        attempts = 0
        while not PENDING.exists():
            wait = _resume_wait(result)
            if wait is None or attempts >= cfg["max_resume"]:
                break
            attempts += 1
            print(f"  [meta] proposer interrupted (exit {result.exit_code}); resuming session "
                  f"{result.session_id} in {wait}s (resume {attempts}/{cfg['max_resume']})")
            time.sleep(wait)
            result = _run_proposer(resume_followup, iteration, cfg, resume=result.session_id)
            session_dirs.append(result.log_dir)
    finally:
        if saved_key:
            os.environ["ANTHROPIC_API_KEY"] = saved_key

    if result.exit_code != 0:
        print(f"  proposer exited {result.exit_code}: {(result.stderr or '')[:200]}")
    result.show()
    # Leakage audit: reject the iteration if the proposer touched the held-out test set.
    if _touched_test(result):
        print("  [meta] LEAKAGE: proposer accessed the held-out test set — discarding this iteration.")
        _finalize_session_dirs(session_dirs, [], iteration)
        return []
    if not PENDING.exists():
        if _auth_failed(result):
            _finalize_session_dirs(session_dirs, [], iteration)
            raise ProposerAuthError(
                "Claude subscription auth failed (expired OAuth token). "
                "Re-login by running `claude` once interactively, then relaunch the loop."
            )
        print("  proposer wrote no pending_eval.json")
        _finalize_session_dirs(session_dirs, [], iteration)
        return []
    try:
        candidates = json.loads(PENDING.read_text()).get("candidates", [])
    except (json.JSONDecodeError, ValueError):
        print("  pending_eval.json is unparseable (likely truncated when the session died)")
        candidates = []
    _finalize_session_dirs(session_dirs, candidates, iteration)
    return candidates


def _touched_test(result) -> bool:
    """True if any proposer tool call read/ran against the held-out test split.

    Robust (no filesystem mutation): scans logged tool-call inputs and file reads for
    (a) the output/results/test dir or a `test` subset selection, and (b) any held-out
    test-split *task id* — which catches reading a test task's files directly under
    vendor/ or selecting it with --tasks, not just the results dir. The substantive
    protection is that the loop never uses test for any decision (frontier is
    dev-based) and the harness must stay general; this flags an accidental peek so we
    can drop the iteration.
    """
    needles = ["results/test/", "results\\test\\", "--subset test", "subset=test"]  # matches output/results/test/ too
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
                   help="Min blended-score improvement (fraction) over the incumbent to promote. "
                        "0.01 lets directionally-real gains compound while rejecting single-run noise "
                        "(0.03 was empirically too strict — it blocked stacked +1.5-1.8pp dev wins)")
    p.add_argument("--allpass-weight", type=float, default=0.5,
                   help="Weight on the all-pass (whole-task success) rate in the blended promotion "
                        "score. 0.5 rewards reliably finishing more whole tasks without letting a "
                        "single noisy all-pass run (~1.4pp at trials=3) promote on its own")
    p.add_argument("--cost-lambda", type=float, default=0.005,
                   help=f"Light token-cost penalty: a harness averaging {COST_REF_TOKENS:,} tokens/run "
                        "loses this from its blended score. 0.005 = ~0.5pp per 1M tokens — small enough "
                        "that normal token variation doesn't dominate, but a much pricier harness won't "
                        "promote on a marginal gain")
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
    p.add_argument("--max-resume", type=int, default=4,
                   help="Max times to auto-resume a proposer session interrupted by the Claude "
                        "session limit / timeout before giving up the iteration")
    p.add_argument("--skip-baseline", action="store_true")
    p.add_argument("--restart", action="store_true",
                   help="Start a fresh optimization: archive the existing frontier/history/results "
                        "and re-number iterations from 1. Default (no flag) CONTINUES the prior run "
                        "on the same model+subset, carrying the frontier and continuing the iteration "
                        "count.")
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
        "allpass_weight": args.allpass_weight,
        "min_slice": args.min_slice,
        "max_resume": args.max_resume,
    }

    # Continuation vs restart: by default continue the prior run on the same model+subset
    # (carry the frontier, continue the global iteration count). --restart archives the old
    # state and re-numbers from 1. A mismatched model/subset requires an explicit --restart.
    state = _load_loop_state()
    if args.restart:
        _archive_meta_state(args.eval_subset)
        state = None
    elif state and (state["model"] != args.model or state["subset"] != args.eval_subset):
        raise SystemExit(
            f"[meta] existing loop_state is for model={state['model']} subset={state['subset']}, "
            f"but you launched model={args.model} subset={args.eval_subset}. Pass --restart to "
            f"start a new optimization (archives the old frontier/results), or match the prior run."
        )
    offset = state["completed_iterations"] if state else 0
    if offset:
        print(f"[meta] continuing from iteration {offset} (use --restart to start over)")

    # Seed the frontier with the baseline on the eval subset. Only run it if it hasn't
    # been computed yet; reuse the cached summary otherwise.
    model_short = args.model.split("/")[-1].replace(".", "-").replace(":", "-")
    baseline_summary = RESULTS_DIR / args.eval_subset / "baseline" / f"{model_short}.summary.json"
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

    # A pending_eval.json already on disk (e.g. a candidate salvaged via a manual session
    # resume) is consumed as the first iteration's candidate instead of being discarded.
    preseeded = PENDING.exists()

    # global_iter is the cross-run iteration number (continues from `offset`); it advances
    # only when a candidate is actually evaluated, so dev dirs stay contiguous iterNN-*.
    global_iter = offset
    for _session in range(args.iterations):
        frontier = json.loads(FRONTIER.read_text()) if FRONTIER.exists() else {}
        next_it = global_iter + 1
        print(f"\n[meta] === iteration {next_it} ===  frontier={frontier.get('best_harness')} @ {frontier.get('best_score', 0):.1%}")

        t0 = time.time()
        if preseeded:
            preseeded = False
            try:
                candidates = json.loads(PENDING.read_text()).get("candidates", [])
            except (json.JSONDecodeError, ValueError):
                candidates = []
            print(f"[meta] consuming pre-existing pending_eval.json: {len(candidates)} candidate(s)")
        else:
            if PENDING.exists():
                PENDING.unlink()
            try:
                candidates = propose(next_it, frontier, cfg)
            except ProposerAuthError as e:
                print(f"[meta] STOPPING at iteration {next_it}: {e}")
                break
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
            global_iter += 1
            print(f"[meta] evaluating candidate '{name}' (iter {global_iter}): {c.get('hypothesis', '')[:80]}")
            agg = evaluate_harness(name, iteration=global_iter, cfg=cfg)
            fr = update_frontier(name, agg, cfg, group=f"iter{global_iter:02d}-{name}")
            log_iteration(global_iter, c, agg, fr)
            _save_loop_state(global_iter, args.model, args.eval_subset)
            delta = agg["pooled_criterion_pass_rate"] - frontier.get("best_score", 0.0)
            print(
                f"[meta] '{name}': {agg['pooled_criterion_pass_rate']:.1%} criterion "
                f"({delta:+.1%} vs frontier), all-pass {agg['all_pass_rate']:.1%}"
            )

    frontier = json.loads(FRONTIER.read_text()) if FRONTIER.exists() else {}
    print(f"\n[meta] done. frontier: {frontier.get('best_harness')} @ {frontier.get('best_score', 0):.1%}")


if __name__ == "__main__":
    main()
