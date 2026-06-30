"""Run a LAB task with the Goose agent CLI, then score with the LAB judge.

Goose receives the shared external-harness LAB contract: same model, same
HF-router transport policy, same ``documents/`` and ``output/`` workspace shape,
same exact deliverable filenames, same vanilla LAB skill manuals/scripts, and
the same task instructions. It does not receive optimized LAB repair gates.

Goose runs headless: ``goose run --no-session -i <prompt>`` with ``GOOSE_MODE=auto``.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
import _shared  # noqa: F401  -- puts repo-root shared helpers on sys.path
import _vendor
from dotenv import load_dotenv
from external_harness_contract import (
    ExternalHarnessRun,
    external_usage_metrics,
    external_workspace_env,
    prepare_external_run,
    run_external_process,
    start_usage_proxy,
    usage_log_path,
)
from harness.run import load_task
from hf_router.config import billing_headers
from hf_router.retry import backoff_seconds, is_transient_log

from run_task import DEFAULT_BILL_TO, DEFAULT_MODEL, RESULTS_DIR, score_run

ROOT = Path(__file__).resolve().parent.parent.parent
GOOSE_BIN = Path.home() / ".local" / "bin" / "goose"

VENV_PY = sys.executable


def _load_env() -> None:
    load_dotenv(ROOT.parent / ".env", override=False)
    load_dotenv(ROOT / ".env", override=False)


def _goose_env(
    model: str,
    bill_to: str | None,
    run: ExternalHarnessRun,
    proxy_base_url: str,
) -> dict:
    env = os.environ.copy()
    existing_path = env["PATH"] if "PATH" in env else ""
    env["PATH"] = f"{Path(VENV_PY).parent}{os.pathsep}{Path.home() / '.local/bin'}{os.pathsep}{existing_path}"
    env["GOOSE_PROVIDER"] = "openai"
    env["GOOSE_MODEL"] = model
    env["GOOSE_MODE"] = "auto"  # autonomous tool use, no approval prompts
    env["GOOSE_PREDEFINED_MODELS"] = json.dumps(
        [
            {
                "name": model,
                "provider": "openai",
                "context_limit": int(os.getenv("HF_ROUTER_CONTEXT_LIMIT") or "1000000"),
            }
        ]
    )
    env["OPENAI_API_KEY"] = env["HF_TOKEN"]
    env["OPENAI_HOST"] = proxy_base_url.removesuffix("/v1")
    env["OPENAI_BASE_PATH"] = "v1/chat/completions"
    headers = billing_headers(bill_to)
    if headers:
        env["OPENAI_CUSTOM_HEADERS"] = ",".join(f"{k}={v}" for k, v in headers.items())
    env.update(external_workspace_env(run))
    return env


def run_goose_task(
    task_id: str,
    *,
    model: str = DEFAULT_MODEL,
    bill_to: str | None = DEFAULT_BILL_TO,
    run_id: str | None = None,
    judge_model: str = "claude-sonnet-4-6",
    judge_parallel: int = 6,
    timeout_s: int = 2400,
    max_attempts: int = 4,
    score: bool = True,
) -> dict:
    """Run one task through Goose and (optionally) score it."""
    _load_env()
    task = load_task(task_name=task_id)
    if run_id is None:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        run_id = f"{task_id}/goose-{model.split('/')[-1].replace(':', '-')}/{ts}"

    run_dir = RESULTS_DIR / run_id
    prepared = prepare_external_run(task=task, run_dir=run_dir, harness_name="goose")
    output_dir = prepared.output_dir

    (run_dir / "config.json").write_text(
        json.dumps(
            {"model": model, "task": task_id, "run_id": run_id, "harness": "goose",
             "bill_to": bill_to, "deliverables": prepared.deliverables,
             "contract": str(prepared.contract_path.relative_to(run_dir)),
             "started_at": datetime.now(timezone.utc).isoformat()},
            indent=2,
        )
    )

    print(f"[goose] task={task_id} model={model}")
    t0 = time.time()
    agent_error: str | None = None
    log_path = run_dir / "goose_stdout.log"
    log_path.write_text("")
    attempts = 0
    with start_usage_proxy(log_path=usage_log_path(prepared), bill_to=bill_to) as proxy_url:
        for attempt in range(1, max_attempts + 1):
            attempts = attempt
            # fresh output each attempt so a disrupted run leaves no partial deliverable
            if output_dir.exists():
                shutil.rmtree(output_dir)
            output_dir.mkdir(parents=True, exist_ok=True)
            try:
                proc = run_external_process(
                    [str(GOOSE_BIN), "run", "--no-session", "-i", str(prepared.prompt_path)],
                    cwd=run_dir,
                    env=_goose_env(model, bill_to, prepared, proxy_url),
                    timeout_s=timeout_s,
                )
            except FileNotFoundError as exc:
                agent_error = f"goose executable not found: {exc}"
                break
            if proc.timed_out:
                agent_error = f"goose timed out after {timeout_s}s"
                print(f"[goose] {agent_error}")
                with open(log_path, "a") as f:
                    f.write(f"\n===== attempt {attempt} (timeout) =====\n{proc.stdout}{proc.stderr}")
                break

            out = proc.stdout + proc.stderr
            with open(log_path, "a") as f:
                f.write(f"\n===== attempt {attempt} (rc={proc.returncode}) =====\n{out}")
            transient = is_transient_log(out)

            if transient and attempt < max_attempts:
                backoff = backoff_seconds(attempt - 1, base=4.0, cap=30.0)
                print(f"[goose] transient router error (attempt {attempt}/{max_attempts}); retrying in {backoff}s")
                time.sleep(backoff)
                continue
            if transient:
                agent_error = f"goose transient router error after {max_attempts} attempts"
            elif proc.returncode != 0:
                agent_error = f"goose exit {proc.returncode}"
            break

    wall = round(time.time() - t0, 1)
    produced = sorted(p.name for p in output_dir.iterdir() if p.is_file()) if output_dir.exists() else []
    usage = external_usage_metrics(prepared)
    (run_dir / "metrics.json").write_text(
        json.dumps(
            {"model": model, "task": task_id, "run_id": run_id, "harness": "goose",
             "wall_clock_seconds": wall, "attempts": attempts, "agent_error": agent_error,
             "deliverables_produced": produced, **usage},
            indent=2,
        )
    )
    print(f"[goose] done wall={wall}s produced={produced} err={agent_error}")

    if not score:
        return {"run_id": run_id, "task": task_id, "scored": False}
    return score_run(run_id=run_id, task_id=task_id, judge_model=judge_model, parallel=judge_parallel)


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description="Run one LAB task through Goose + score")
    p.add_argument("--task", required=True)
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--bill-to", default=DEFAULT_BILL_TO)
    p.add_argument("--judge-model", default="claude-sonnet-4-6")
    p.add_argument("--timeout", type=int, default=2400)
    p.add_argument("--no-score", action="store_true")
    args = p.parse_args()
    run_goose_task(
        task_id=args.task,
        model=args.model,
        bill_to=(args.bill_to or None),
        judge_model=args.judge_model,
        timeout_s=args.timeout,
        score=not args.no_score,
    )
