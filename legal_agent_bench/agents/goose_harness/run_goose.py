"""Run a LAB task with the Goose agent CLI, then score with the LAB judge.

Apples-to-apples comparison vs. the vanilla LAB harness: same model
(DeepSeek-V4-Pro:together via the HF router, billed to the org via
``X-HF-Bill-To``), same closed workspace (task documents in ``./documents``,
deliverables to ``./output``), same task instruction, and the **same LAB
document parser** exposed to Goose — so the only thing that differs is Goose's
scaffolding (its planning/looping/tools) vs. LAB's.

Goose runs headless: ``goose run --no-session -i <prompt>`` with ``GOOSE_MODE=auto``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
import _vendor
from dotenv import load_dotenv
from harness.run import load_task

from run_task import DEFAULT_BILL_TO, DEFAULT_MODEL, RESULTS_DIR, score_run

ROOT = Path(__file__).resolve().parent.parent.parent
GOOSE_BIN = Path.home() / ".local" / "bin" / "goose"

# Goose has no built-in retry; the HF router's transient 5xx/stream drops otherwise
# kill a whole run (it prints "Ran into this error ... Please retry"). We retry the
# (stateless --no-session) run so the comparison isn't unfairly penalized by infra,
# matching the retry our own adapter does.
_GOOSE_TRANSIENT = re.compile(
    r"Ran into this error|Service Unavailable|5\d\d\b|Overloaded|Request failed|Too Many Requests|Stream",
    re.IGNORECASE,
)
PARSE_DOC = _vendor.VENDOR_ROOT / "sandbox" / "parsers" / "parse_doc.py"
VENV_PY = sys.executable


def _load_env() -> None:
    load_dotenv(ROOT.parent / ".env", override=False)
    load_dotenv(ROOT / ".env", override=False)


def _goose_env(model: str, bill_to: str | None) -> dict:
    env = os.environ.copy()
    env["PATH"] = f"{Path(VENV_PY).parent}{os.pathsep}{Path.home() / '.local/bin'}{os.pathsep}{env.get('PATH', '')}"
    env["GOOSE_PROVIDER"] = "openai"
    env["GOOSE_MODEL"] = model
    env["GOOSE_MODE"] = "auto"  # autonomous tool use, no approval prompts
    env["OPENAI_API_KEY"] = env["HF_TOKEN"]
    env["OPENAI_HOST"] = "https://router.huggingface.co"
    env["OPENAI_BASE_PATH"] = "v1/chat/completions"
    if bill_to:
        env["OPENAI_CUSTOM_HEADERS"] = f"X-HF-Bill-To={bill_to}"
    return env


def _build_prompt(task: dict) -> str:
    deliverables = list(task["config"].get("deliverables", {}).keys()) or ["output.md"]
    deliv_lines = "\n".join(f"  - ./output/{d}" for d in deliverables)
    return (
        "You are an expert lawyer completing a legal work assignment in a closed workspace.\n\n"
        "WORKSPACE\n"
        "- Source documents are in ./documents (formats: .docx, .pdf, .pptx, .xlsx, .eml, .txt).\n"
        "- You MUST write your final deliverable(s) into ./output with these EXACT filenames:\n"
        f"{deliv_lines}\n\n"
        "READING DOCUMENTS\n"
        f"- For .docx/.pdf/.pptx/.xlsx run: {VENV_PY} {PARSE_DOC} <docx|pdf|pptx|xlsx> <path>\n"
        "- For .eml/.txt/.md read the file directly.\n"
        "- Read the documents thoroughly before writing.\n\n"
        "PRODUCING DELIVERABLES\n"
        "- For a .docx deliverable: write your content as markdown, then convert with\n"
        "    pandoc your_draft.md -o ./output/<deliverable-name>.docx\n"
        "- Make sure every required deliverable above actually exists in ./output before finishing.\n\n"
        "ASSIGNMENT\n"
        f"{task['instructions']}\n"
    )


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
    output_dir = run_dir / "output"
    docs_dst = run_dir / "documents"
    output_dir.mkdir(parents=True, exist_ok=True)
    if docs_dst.exists():
        shutil.rmtree(docs_dst)
    shutil.copytree(task["docs_dir"], docs_dst)

    prompt = _build_prompt(task)
    prompt_path = run_dir / "goose_prompt.txt"
    prompt_path.write_text(prompt)

    (run_dir / "config.json").write_text(
        json.dumps(
            {"model": model, "task": task_id, "run_id": run_id, "harness": "goose",
             "bill_to": bill_to, "started_at": datetime.now(timezone.utc).isoformat()},
            indent=2,
        )
    )

    print(f"[goose] task={task_id} model={model}")
    t0 = time.time()
    agent_error: str | None = None
    log_path = run_dir / "goose_stdout.log"
    log_path.write_text("")
    attempts = 0
    for attempt in range(1, max_attempts + 1):
        attempts = attempt
        # fresh output each attempt so a disrupted run leaves no partial deliverable
        if output_dir.exists():
            shutil.rmtree(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        try:
            proc = subprocess.run(
                [str(GOOSE_BIN), "run", "--no-session", "-i", str(prompt_path)],
                cwd=str(run_dir),
                env=_goose_env(model, bill_to),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
            )
        except subprocess.TimeoutExpired:
            agent_error = f"goose timed out after {timeout_s}s"
            print(f"[goose] {agent_error}")
            break

        out = (proc.stdout or "") + (proc.stderr or "")
        with open(log_path, "a") as f:
            f.write(f"\n===== attempt {attempt} (rc={proc.returncode}) =====\n{out}")
        transient = bool(_GOOSE_TRANSIENT.search(out))

        if transient and attempt < max_attempts:
            backoff = min(4 * 2 ** (attempt - 1), 30)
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
    (run_dir / "metrics.json").write_text(
        json.dumps(
            {"model": model, "task": task_id, "run_id": run_id, "harness": "goose",
             "wall_clock_seconds": wall, "attempts": attempts, "agent_error": agent_error,
             "deliverables_produced": produced},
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
