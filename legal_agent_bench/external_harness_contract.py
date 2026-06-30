"""Shared LAB task contract for external baseline harness comparisons.

This module gives Goose, Pi, mini-swe-agent, and similar harnesses the same
vanilla LAB workspace contract and skill manuals. It intentionally does not
include any meta-harness-discovered repair gates or optimized playbooks.
"""

from __future__ import annotations

import json
import os
import signal
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import _shared  # noqa: F401  -- puts repo-root shared helpers on sys.path
import _vendor  # noqa: F401  -- puts vendored harvey-labs on sys.path
from harness.run import DEFAULT_SKILLS, load_skills, setup_skill_scripts
from hf_router.proxy import start_usage_proxy, summarize_usage


@dataclass(frozen=True)
class ExternalHarnessRun:
    """Prepared workspace and prompt for an external harness run."""

    run_dir: Path
    documents_dir: Path
    output_dir: Path
    skills_dir: Path
    contract_path: Path
    prompt_path: Path
    deliverables: list[str]
    prompt: str


@dataclass(frozen=True)
class ExternalProcessResult:
    """Completed external CLI process output."""

    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool


def declared_deliverables(task: dict) -> list[str]:
    """Return exact deliverable filenames declared by the task and criteria."""
    config = task["config"]
    names: set[str] = set()
    deliverables = config["deliverables"]
    if isinstance(deliverables, dict):
        names.update(deliverables.keys())
        names.update(v for v in deliverables.values() if isinstance(v, str))
    elif isinstance(deliverables, list):
        names.update(d for d in deliverables if isinstance(d, str))
    else:
        raise TypeError(f"Unsupported deliverables shape: {type(deliverables).__name__}")
    for criterion in config["criteria"]:
        if "deliverables" not in criterion:
            continue
        for deliverable in criterion["deliverables"]:
            if isinstance(deliverable, str):
                names.add(deliverable)
    result = sorted(n for n in names if "." in n)
    if not result:
        raise ValueError(f"Task {task['name']} does not declare any file deliverables.")
    return result


def run_external_process(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout_s: int,
) -> ExternalProcessResult:
    """Run an external CLI in its own process group with a hard timeout."""
    proc = subprocess.Popen(
        command,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
        return ExternalProcessResult(
            returncode=proc.returncode,
            stdout=stdout or "",
            stderr=stderr or "",
            timed_out=False,
        )
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            stdout, stderr = proc.communicate(timeout=10)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            stdout, stderr = proc.communicate()
        return ExternalProcessResult(
            returncode=None,
            stdout=stdout or "",
            stderr=stderr or "",
            timed_out=True,
        )


def prepare_external_run(
    *,
    task: dict,
    run_dir: Path,
    harness_name: str,
    skill_names: list[str] | None = None,
) -> ExternalHarnessRun:
    """Create a fair external-harness workspace and prompt.

    Args:
        task: LAB task returned by ``harness.run.load_task``.
        run_dir: Run directory used as the external harness workspace root.
        harness_name: Name written into metadata for auditability.
        skill_names: LAB skills to expose. Defaults to all vanilla LAB skills.

    Returns:
        Paths and prompt content for the external harness invocation.
    """
    skills = DEFAULT_SKILLS if skill_names is None else skill_names
    documents_dir = run_dir / "documents"
    output_dir = run_dir / "output"
    skills_dir = run_dir / "skills"
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    if documents_dir.exists():
        shutil.rmtree(documents_dir)
    shutil.copytree(task["docs_dir"], documents_dir)
    setup_skill_scripts(skills, run_dir)

    deliverables = declared_deliverables(task)
    prompt = build_external_prompt(task=task, deliverables=deliverables, skill_names=skills)
    contract_path = run_dir / "LAB_CONTRACT.md"
    prompt_path = run_dir / f"{harness_name}_prompt.txt"
    contract_path.write_text(prompt, encoding="utf-8")
    prompt_path.write_text(prompt, encoding="utf-8")
    (run_dir / "external_contract.json").write_text(
        json.dumps(
            {
                "harness": harness_name,
                "task": task["name"],
                "deliverables": deliverables,
                "skills": skills,
                "documents_dir": "documents",
                "output_dir": "output",
                "skills_dir": "skills",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return ExternalHarnessRun(
        run_dir=run_dir,
        documents_dir=documents_dir,
        output_dir=output_dir,
        skills_dir=skills_dir,
        contract_path=contract_path,
        prompt_path=prompt_path,
        deliverables=deliverables,
        prompt=prompt,
    )


def external_workspace_env(run: ExternalHarnessRun) -> dict[str, str]:
    """Environment variables matching the vanilla LAB workspace contract."""
    return {
        "WORKSPACE_DIR": str(run.run_dir),
        "DOCUMENTS_DIR": str(run.documents_dir),
        "OUTPUT_DIR": str(run.output_dir),
    }


def usage_log_path(run: ExternalHarnessRun) -> Path:
    """Per-run HF router usage log path."""
    return run.run_dir / "hf_router_usage.jsonl"


def external_usage_metrics(run: ExternalHarnessRun) -> dict[str, int]:
    """Summed token usage recorded by the local HF router proxy."""
    return summarize_usage(usage_log_path(run))


def build_external_prompt(
    *,
    task: dict,
    deliverables: list[str],
    skill_names: list[str],
) -> str:
    """Build the vanilla LAB contract prompt for external harnesses."""
    deliverable_lines = "\n".join(f"- `output/{name}`" for name in deliverables)
    skills_text = load_skills(skill_names)
    return f"""You are executing a Harvey Legal Agent Benchmark task with your own harness tools.

## Workspace Contract

Work from the current directory as the workspace root. It contains:

- `documents/` — read-only source documents for the task.
- `output/` — final deliverables must be saved here.
- `skills/` — vanilla LAB file-format skill scripts copied into this workspace.

You MUST write every final deliverable into `output/` with these exact filenames:

{deliverable_lines}

The benchmark is closed-universe: use the files in `documents/` and do not rely
on external web research. Do not inspect task configuration or grading rubrics.

## Tool And File Guidance

Use your harness's normal file and shell tools to inspect `documents/`, create
scratch files, and write final outputs. If your harness has Read/Write/Edit/Bash
tools, use their closest equivalents. Plain markdown can be written directly.
For binary deliverables (`.docx`, `.xlsx`, `.pptx`), follow the vanilla LAB skill
manuals below and write outputs to `output/<exact filename>`.

Keep chat responses concise. Do not paste the full deliverable in the conversation;
save it to disk using your tools or shell commands. This matters for harnesses
that require every response to include a command/tool action.

Before finishing, verify that each required file exists under `output/`.

{skills_text}

## Assignment

{task["instructions"]}
"""
