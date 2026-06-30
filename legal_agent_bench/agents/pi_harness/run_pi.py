"""Run a LAB task with the Pi coding-agent CLI, then score with the LAB judge."""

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
import _vendor  # noqa: F401  -- puts vendored harvey-labs on sys.path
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


def _load_env() -> None:
    load_dotenv(ROOT.parent / ".env", override=False)
    load_dotenv(ROOT / ".env", override=False)


def _pi_bin() -> str:
    return os.getenv("PI_BIN") or "pi"


def _write_pi_models(
    run: ExternalHarnessRun,
    model: str,
    bill_to: str | None,
    proxy_base_url: str,
) -> Path:
    """Write an isolated Pi custom-provider config for the HF router."""
    agent_dir = run.run_dir / ".home" / ".pi" / "agent"
    agent_dir.mkdir(parents=True, exist_ok=True)
    provider: dict = {
        "baseUrl": proxy_base_url,
        "api": "openai-completions",
        "authHeader": True,
        "models": [{"id": model}],
    }
    headers = billing_headers(bill_to)
    if headers:
        provider["headers"] = headers
    path = agent_dir / "models.json"
    path.write_text(json.dumps({"providers": {"hf-router": provider}}, indent=2), encoding="utf-8")
    return path


def _pi_env(run: ExternalHarnessRun) -> dict[str, str]:
    env = os.environ.copy()
    existing_path = env["PATH"] if "PATH" in env else ""
    env["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{existing_path}"
    env["HOME"] = str(run.run_dir / ".home")
    env.update(external_workspace_env(run))
    return env


def run_pi_task(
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
    """Run one LAB task through Pi and optionally score it."""
    _load_env()
    task = load_task(task_name=task_id)
    if run_id is None:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        run_id = f"{task_id}/pi-{model.split('/')[-1].replace(':', '-')}/{ts}"

    run_dir = RESULTS_DIR / run_id
    prepared = prepare_external_run(task=task, run_dir=run_dir, harness_name="pi")

    t0 = time.time()
    agent_error: str | None = None
    log_path = run_dir / "pi_stdout.log"
    log_path.write_text("", encoding="utf-8")
    attempts = 0
    with start_usage_proxy(log_path=usage_log_path(prepared), bill_to=bill_to) as proxy_url:
        _write_pi_models(prepared, model, bill_to, proxy_url)
        (run_dir / "config.json").write_text(
            json.dumps(
                {
                    "model": model,
                    "task": task_id,
                    "run_id": run_id,
                    "harness": "pi",
                    "bill_to": bill_to,
                    "deliverables": prepared.deliverables,
                    "contract": str(prepared.contract_path.relative_to(run_dir)),
                    "usage_log": str(usage_log_path(prepared).relative_to(run_dir)),
                    "started_at": datetime.now(timezone.utc).isoformat(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        for attempt in range(1, max_attempts + 1):
            attempts = attempt
            if prepared.output_dir.exists():
                shutil.rmtree(prepared.output_dir)
            prepared.output_dir.mkdir(parents=True, exist_ok=True)
            try:
                proc = run_external_process(
                    [
                        _pi_bin(),
                        "--provider",
                        "hf-router",
                        "--model",
                        model,
                        "--api-key",
                        os.environ["HF_TOKEN"],
                        "-p",
                        "@LAB_CONTRACT.md",
                        "Complete this LAB task exactly as specified.",
                    ],
                    cwd=run_dir,
                    env=_pi_env(prepared),
                    timeout_s=timeout_s,
                )
            except FileNotFoundError as exc:
                agent_error = f"pi executable not found: {exc}"
                break
            if proc.timed_out:
                agent_error = f"pi timed out after {timeout_s}s"
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(f"\n===== attempt {attempt} (timeout) =====\n{proc.stdout}{proc.stderr}")
                break

            out = proc.stdout + proc.stderr
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(f"\n===== attempt {attempt} (rc={proc.returncode}) =====\n{out}")
            transient = is_transient_log(out)
            if transient and attempt < max_attempts:
                time.sleep(backoff_seconds(attempt - 1, base=4.0, cap=30.0))
                continue
            if transient:
                agent_error = f"pi transient router error after {max_attempts} attempts"
            elif proc.returncode != 0:
                agent_error = f"pi exit {proc.returncode}"
            break

    produced = sorted(p.name for p in prepared.output_dir.iterdir() if p.is_file())
    wall = round(time.time() - t0, 1)
    usage = external_usage_metrics(prepared)
    (run_dir / "metrics.json").write_text(
        json.dumps(
            {
                "model": model,
                "task": task_id,
                "run_id": run_id,
                "harness": "pi",
                "wall_clock_seconds": wall,
                "attempts": attempts,
                "agent_error": agent_error,
                "deliverables_produced": produced,
                **usage,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    if not score:
        return {"run_id": run_id, "task": task_id, "scored": False}
    return score_run(run_id=run_id, task_id=task_id, judge_model=judge_model, parallel=judge_parallel)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run one LAB task through Pi + score")
    parser.add_argument("--task", required=True)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--bill-to", default=DEFAULT_BILL_TO)
    parser.add_argument("--judge-model", default="claude-sonnet-4-6")
    parser.add_argument("--timeout", type=int, default=2400)
    parser.add_argument("--no-score", action="store_true")
    args = parser.parse_args()
    run_pi_task(
        task_id=args.task,
        model=args.model,
        bill_to=(args.bill_to or None),
        judge_model=args.judge_model,
        timeout_s=args.timeout,
        score=not args.no_score,
    )
