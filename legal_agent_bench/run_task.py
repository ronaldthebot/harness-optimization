"""Run one LAB task with an HF-hosted open model, then score it with the LAB judge.

This is the single-candidate runner. It reuses the vendored harvey-labs harness
(task loading, system prompt, skills, tools, agent loop) and scoring (LLM judge,
all-pass rubric), but swaps in:
  - the HF Chat-Completions adapter (DeepSeek-V4-Pro via the router), and
  - an optional ``--no-sandbox`` host execution mode (no podman).

Usage:
    uv run python run_task.py --task real-estate/extract-psa-key-terms/scenario-01 --no-sandbox
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import _vendor  # noqa: F401  -- puts vendored harvey-labs on sys.path
from dotenv import load_dotenv

from harness.run import load_task, setup_skill_scripts
from harness.tools import ToolExecutor
from evaluation.scoring import score_rubric

from adapters.hf_chat import HFChatAdapter
from caching_judge import CachingJudge
from harness_api import load_harness
from host_sandbox import HostSandbox

LAB_BENCH_ROOT = Path(__file__).resolve().parent
# All run artifacts live under a single ``output/`` root so it can be mounted to
# (and streamed live into) the HF bucket ``joelniklaus/LAB-results``.
OUTPUT_DIR = LAB_BENCH_ROOT / "output"
RESULTS_DIR = OUTPUT_DIR / "results"

# Pin the Together provider: in stream-stability tests it was the fastest and
# never dropped (5/5 at 60k+200k input), whereas the auto ":fastest" router
# bounced onto flaky providers (fireworks 504/500 mid-stream). Override --model
# to change provider, e.g. "...:deepinfra" or "...:novita" (more verbose output).
DEFAULT_MODEL = "deepseek-ai/DeepSeek-V4-Pro:together"
# None -> bill the token owner's own HF account. Set $HF_BILL_TO or pass --bill-to
# to charge an organization instead.
DEFAULT_BILL_TO = None
DEFAULT_JUDGE = "claude-sonnet-4-6"


def _load_env() -> None:
    """Load .env from the repo root and from legal_agent_bench/ if present."""
    load_dotenv(LAB_BENCH_ROOT.parent / ".env", override=False)
    load_dotenv(LAB_BENCH_ROOT / ".env", override=False)


def _make_sandbox(task: dict, output_dir: Path, workspace_dir: Path, *, no_sandbox: bool, shell_timeout: int):
    """Build a sandbox (host-mode or podman) for the run."""
    docs = Path(task["docs_dir"])
    if no_sandbox:
        return HostSandbox(
            documents_dir=docs,
            output_dir=output_dir,
            workspace_dir=workspace_dir,
            default_timeout=shell_timeout,
        )
    from podman_sandbox import PrestartedSandbox

    return PrestartedSandbox(
        documents_dir=docs,
        output_dir=output_dir,
        workspace_dir=workspace_dir,
        default_timeout=shell_timeout,
    )


def run_one(
    task_id: str,
    *,
    model: str = DEFAULT_MODEL,
    judge_model: str = DEFAULT_JUDGE,
    bill_to: str | None = DEFAULT_BILL_TO,
    no_sandbox: bool = False,
    max_turns: int = 200,
    temperature: float = 0.0,
    shell_timeout: int = 60,
    thinking: bool = False,
    reasoning_effort: str | None = None,
    skills: list[str] | None = None,
    harness: str | None = None,
    judge_parallel: int = 6,
    run_id: str | None = None,
    score: bool = True,
) -> dict:
    """Run a single task end-to-end and (optionally) score it. Returns scores dict."""
    _load_env()
    task = load_task(task_name=task_id)
    harness_obj = load_harness(harness)

    if run_id is None:
        model_short = model.split("/")[-1].replace(".", "-").replace(":", "-")
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        run_id = f"{model_short}/{task_id}/{ts}"

    run_dir = RESULTS_DIR / run_id
    output_dir = run_dir / "output"
    workspace_dir = run_dir / "workspace"
    output_dir.mkdir(parents=True, exist_ok=True)
    workspace_dir.mkdir(parents=True, exist_ok=True)

    skill_names = harness_obj.resolve_skill_names(skills)

    sandbox = _make_sandbox(
        task, output_dir, workspace_dir, no_sandbox=no_sandbox, shell_timeout=shell_timeout
    )
    sandbox.start()

    (run_dir / "config.json").write_text(
        json.dumps(
            {
                "model": model,
                "task": task_id,
                "run_id": run_id,
                "max_turns": max_turns,
                "temperature": temperature,
                "shell_timeout": shell_timeout,
                "thinking": thinking,
                "reasoning_effort": reasoning_effort,
                "skills": skill_names,
                "harness": harness_obj.name,
                "no_sandbox": no_sandbox,
                "bill_to": bill_to,
                "started_at": datetime.now(timezone.utc).isoformat(),
            },
            indent=2,
        )
    )

    adapter = HFChatAdapter(
        model=model,
        temperature=temperature,
        reasoning_effort=reasoning_effort,
        bill_to=bill_to,
        thinking=thinking,
    )

    system_prompt = harness_obj.system_prompt(task, skill_names)
    if skill_names:
        setup_skill_scripts(skill_names, workspace_dir)
    user_prompt = task["instructions"]

    tool_executor = ToolExecutor(sandbox=sandbox)
    tools = harness_obj.tools()

    print(
        f"[run] task={task_id} model={model} harness={harness_obj.name} "
        f"no_sandbox={no_sandbox} max_turns={max_turns}"
    )
    agent_error: str | None = None
    try:
        result = harness_obj.run(
            adapter=adapter,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            tool_executor=tool_executor,
            tools=tools,
            max_turns=max_turns,
            transcript_path=str(run_dir / "transcript.jsonl"),
        )
    except Exception as e:  # noqa: BLE001 — a failed run is a scoreable (0) outcome, not a crash
        agent_error = f"{type(e).__name__}: {e}"
        print(f"[run] agent FAILED: {agent_error}")
        result = {
            "turn_count": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "wall_clock_seconds": 0.0,
            "finished_cleanly": False,
            "context_overflow": False,
            "tool_metrics": tool_executor.get_metrics(),
        }
    finally:
        sandbox.stop()

    metrics = {
        "model": model,
        "task": task_id,
        "run_id": run_id,
        **result["tool_metrics"],  # documents_read, bash_commands, etc.
        "turn_count": result["turn_count"],
        "input_tokens": result["input_tokens"],
        "output_tokens": result["output_tokens"],
        "total_tokens": result["input_tokens"] + result["output_tokens"],
        "wall_clock_seconds": result["wall_clock_seconds"],
        "finished_cleanly": result["finished_cleanly"],
        "context_overflow": result.get("context_overflow", False),
        "agent_error": agent_error,
        "completed_at": datetime.now(timezone.utc).isoformat(),
    }
    (run_dir / "metrics.json").write_text(json.dumps(metrics, indent=2))

    print(
        f"[run] done turns={metrics['turn_count']} "
        f"in_tok={metrics['input_tokens']:,} out_tok={metrics['output_tokens']:,} "
        f"docs_read={metrics['documents_read']}/{metrics['total_documents']} "
        f"wall={metrics['wall_clock_seconds']}s finished={metrics['finished_cleanly']}"
    )

    if not score:
        return {"run_id": run_id, "task": task_id, "scored": False, "metrics": metrics}

    return score_run(run_id=run_id, task_id=task_id, judge_model=judge_model, parallel=judge_parallel)


def score_run(*, run_id: str, task_id: str, judge_model: str = DEFAULT_JUDGE, parallel: int = 6) -> dict:
    """Score a completed run against its task rubric and write scores.json."""
    _load_env()
    run_dir = RESULTS_DIR / run_id
    task_dir = _vendor.BENCH_ROOT / "tasks" / Path(*task_id.split("/"))
    config = json.loads((task_dir / "task.json").read_text())
    criteria = config["criteria"]

    judge = CachingJudge(model=judge_model)
    rubric = score_rubric(
        criteria=criteria,
        run_dir=run_dir,
        judge=judge,
        task_desc=config["title"],
        parallel=parallel,
    )

    n_criteria = len(rubric.criteria_results)
    n_passed = sum(1 for c in rubric.criteria_results if c["verdict"] == "pass")
    all_pass = n_criteria > 0 and n_passed == n_criteria

    scores = {
        "run_id": run_id,
        "task": task_id,
        "score": rubric.score,
        "max_score": rubric.max_score,
        "all_pass": all_pass,
        "n_criteria": n_criteria,
        "n_passed": n_passed,
        "criterion_pass_rate": (n_passed / n_criteria) if n_criteria else 0.0,
        "summary": (
            f"{n_passed}/{n_criteria} criteria passed."
            + ("  ALL-PASS." if all_pass else f"  Missed {n_criteria - n_passed} — task FAIL.")
        ),
        "criteria_results": rubric.criteria_results,
        "judge_model": judge_model,
        "scored_at": datetime.now(timezone.utc).isoformat(),
    }
    metrics_path = run_dir / "metrics.json"
    if metrics_path.exists():
        metrics = json.loads(metrics_path.read_text())
        scores["cost"] = {
            "input_tokens": metrics.get("input_tokens", 0),
            "output_tokens": metrics.get("output_tokens", 0),
            "wall_clock_seconds": metrics.get("wall_clock_seconds", 0),
        }
        scores["doc_coverage"] = {
            "documents_read": metrics.get("documents_read", 0),
            "total_documents": metrics.get("total_documents", 0),
            "documents_skipped": metrics.get("documents_skipped", 0),
        }
    (run_dir / "scores.json").write_text(json.dumps(scores, indent=2))

    print(
        f"[score] {scores['summary']}  "
        f"criterion_pass_rate={scores['criterion_pass_rate']:.1%}  all_pass={all_pass}"
    )
    print(f"[score] written to {run_dir / 'scores.json'}")
    return scores


def main() -> None:
    p = argparse.ArgumentParser(description="Run + score one LAB task with an HF open model")
    p.add_argument("--task", required=True, help="Task id, e.g. real-estate/extract-psa-key-terms/scenario-01")
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--judge-model", default=DEFAULT_JUDGE)
    p.add_argument("--bill-to", default=DEFAULT_BILL_TO, help="HF org for X-HF-Bill-To (empty to disable)")
    p.add_argument("--no-sandbox", action="store_true", help="Run on host instead of podman")
    p.add_argument("--max-turns", type=int, default=200)
    p.add_argument("--temperature", type=float, default=0.0)
    p.add_argument("--shell-timeout", type=int, default=60)
    p.add_argument("--thinking", action="store_true", help="Enable DeepSeek thinking mode")
    p.add_argument("--reasoning-effort", default=None)
    p.add_argument("--harness", default=None, help="Candidate harness name (agents/<name>.py). Default: baseline_vanilla")
    p.add_argument("--judge-parallel", type=int, default=6)
    p.add_argument("--no-score", action="store_true", help="Run the agent only, skip scoring")
    args = p.parse_args()

    run_one(
        task_id=args.task,
        model=args.model,
        judge_model=args.judge_model,
        bill_to=(args.bill_to or None),
        no_sandbox=args.no_sandbox,
        max_turns=args.max_turns,
        temperature=args.temperature,
        shell_timeout=args.shell_timeout,
        thinking=args.thinking,
        reasoning_effort=args.reasoning_effort,
        harness=args.harness,
        judge_parallel=args.judge_parallel,
        score=not args.no_score,
    )


if __name__ == "__main__":
    main()
