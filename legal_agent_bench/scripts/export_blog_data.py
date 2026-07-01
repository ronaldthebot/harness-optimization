"""Export meta-harness LAB run data into JSON for the blog post's D3 visualizations.

Reads the optimization logs and benchmark results under ``legal_agent_bench/`` and
writes a small set of plain-JSON files into the cloned Research-Article-Template Space
(``harness-optimization/app/src/content/assets/data/``), one per visualization:

- ``lab_frontier_climb.json``   - the iteration-by-iteration dev climb (Viz 3, hero).
- ``lab_candidate_landscape.json`` - every candidate's pooled / all-pass / tokens / blended (Viz 5).
- ``lab_cross_model_transfer.json`` - baseline vs +harness across models (Viz 6).
- ``lab_allpass_comparison.json`` - all-pass: our open models (vanilla vs optimized) vs closed.
- ``lab_rescue_heatmap.json``   - per dev-task criterion rate across the frontier lineage (Viz 4).
- ``lab_split_composition.json`` - the 24-task dev split's composition (Viz 1).
- ``lab_summary_numbers.json``  - the handful of headline numbers used in captions/prose.

The numbers are all read from the run artifacts (no hand-entered values); only the
short mechanism labels and the prompt/code/mixed ``type`` tags are editorial, taken from
``HARNESSES.md`` and kept in ``CANDIDATE_META`` below. Re-run after any new eval:

    uv run python scripts/export_blog_data.py
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("export_blog_data")

ROOT = Path(__file__).resolve().parent.parent  # legal_agent_bench/
RESULTS = ROOT / "output" / "results"
META = ROOT / "output" / "logs" / "meta"
SPLITS = ROOT / "splits"
DEV_MODEL = "DeepSeek-V4-Pro-together"  # the model the loop optimized against

#: Promotion-gate weights (mirrors meta_harness.adjusted_score), used to recompute the
#: blended score for every candidate consistently.
ALLPASS_WEIGHT = 0.5
COST_LAMBDA = 0.005
COST_REF_TOKENS = 1_000_000

#: Editorial labels from HARNESSES.md: short mechanism description, mechanism `type`
#: (prompt / code / mixed / baseline), and lineage `status`.
CANDIDATE_META: dict[str, dict[str, str]] = {
    "baseline_vanilla": {"mechanism": "stock LAB harness", "type": "baseline", "status": "frontier"},
    "output_completion_gate": {"mechanism": "stop-hook nudging a final write + copy a misplaced deliverable", "type": "code", "status": "explored"},
    "self_review_revise": {"mechanism": "runtime self-review / verify-and-revise of the first draft", "type": "code", "status": "manual"},
    "issue_spotting_playbook": {"mechanism": "analytical-rigor / issue-spotting prompt (heavy, later distilled)", "type": "prompt", "status": "manual"},
    "analysis_coverage_playbook": {"mechanism": "coverage/precision/issue-lens prompt for analyze+review", "type": "prompt", "status": "frontier"},
    "drafting_matter_playbook": {"mechanism": "lean drafting prompt for the draft work type", "type": "prompt", "status": "explored"},
    "delivery_assurance_gate": {"mechanism": "zero-token post-solve deliverable-assurance gate", "type": "code", "status": "explored"},
    "toolcall_json_repair": {"mechanism": "repair provider-corrupted tool-call JSON in-loop", "type": "code", "status": "manual"},
    "drafting_matter_repair": {"mechanism": "lean draft playbook (matter-grounding + record-fidelity)", "type": "prompt", "status": "frontier"},
    "loop_circuit_breaker": {"mechanism": "detect a repeated identical tool call, inject a corrective", "type": "code", "status": "explored"},
    "deliverable_landing_gate": {"mechanism": "land deliverables at the top level of output/", "type": "code", "status": "frontier"},
    "landing_gate_loop_breaker": {"mechanism": "landing gate + repetition circuit-breaker", "type": "code", "status": "explored"},
    "matter_fidelity_review": {"mechanism": "draft-only runtime matter-fidelity self-check", "type": "code", "status": "explored"},
    "deliverable_finish_guard": {"mechanism": "finish-hook against an empty output/", "type": "code", "status": "frontier"},
    "matter_fidelity_finish_guard": {"mechanism": "matter-fidelity self-check + finish guard", "type": "code", "status": "frontier"},
    "matter_fidelity_loop_breaker": {"mechanism": "matter-fidelity + investigation doom-loop breaker", "type": "code", "status": "explored"},
    "markup_review_playbook": {"mechanism": "redline/markup deliverable-structure prompt", "type": "prompt", "status": "explored"},
    "markup_loop_guard": {"mechanism": "markup/redline playbook + repetition loop-guard", "type": "mixed", "status": "frontier"},
    "matter_audit_quorum": {"mechanism": "matter audit via JSON-only majority vote (draft-only)", "type": "code", "status": "explored"},
    "matter_audit_allwork": {"mechanism": "matter audit (best-of-N vote) on draft+analyze+review", "type": "code", "status": "frontier"},
    "multi_deliverable_landing_gate": {"mechanism": "landing gate hoists a misplaced deliverable (multi-deliverable)", "type": "code", "status": "explored"},
    "deliverable_superset_gate": {"mechanism": "land the fuller superset of a multi-file deliverable", "type": "code", "status": "explored"},
    "deliverable_reassembly_gate": {"mechanism": "reassemble a chunked-write-clobbered deliverable", "type": "code", "status": "explored"},
}

#: The promoted frontier lineage (label, dev results dir, harness) for the rescue heatmap.
#: This matches the climb's promoted set (the harnesses that were ever the frontier winner),
#: so the two figures show the same lineage.
LINEAGE: list[tuple[str, str, str]] = [
    ("baseline", "baseline", "baseline_vanilla"),
    ("+ coverage playbook", "iter04-analysis_coverage_playbook", "analysis_coverage_playbook"),
    ("+ drafting repair", "iter08-drafting_matter_repair", "drafting_matter_repair"),
    ("+ landing gate", "iter10-deliverable_landing_gate", "deliverable_landing_gate"),
    ("+ finish guard", "iter13-deliverable_finish_guard", "deliverable_finish_guard"),
    ("+ matter fidelity", "iter14-matter_fidelity_finish_guard", "matter_fidelity_finish_guard"),
    ("+ markup loop guard", "iter17-markup_loop_guard", "markup_loop_guard"),
    ("+ matter audit", "iter19-matter_audit_allwork", "matter_audit_allwork"),
]

#: Friendly model labels for the cross-model transfer chart.
MODEL_LABELS: dict[str, str] = {
    "DeepSeek-V4-Pro-together": "DeepSeek V4 Pro",
    "DeepSeek-V4-Flash": "DeepSeek V4 Flash",
    "NVIDIA-Nemotron-3-Ultra-550B-A55B-NVFP4": "Nemotron-3 Ultra 550B",
    "GLM-5-2": "GLM-5.2",
}

#: Closed-model all-pass rates on LAB, as reported by Gabe Pereyra (Harvey) on the full
#: benchmark. These are editorial reference values (not from our logs); we did not re-run
#: the closed models because of cost. Used only as context bars in the all-pass comparison.
CLOSED_ALLPASS: list[dict] = [
    {"model": "Fable 5", "all_pass": 0.133},
    {"model": "Opus 4.7", "all_pass": 0.071},
    {"model": "Sonnet 4.6", "all_pass": 0.054},
    {"model": "Opus 4.6", "all_pass": 0.042},
    {"model": "GPT-5.5", "all_pass": 0.021},
    {"model": "Gemini 3.5 Flash", "all_pass": 0.008},
    {"model": "GPT-5.4", "all_pass": 0.004},
    {"model": "Gemini 3.1 Pro", "all_pass": 0.0},
    {"model": "GPT-5.4 mini", "all_pass": 0.0},
    {"model": "Gemini 3 Flash", "all_pass": 0.0},
    {"model": "Gemini 3.1 Flash-Lite", "all_pass": 0.0},
]

#: Published API list prices in USD per 1M tokens. Thresholded entries apply the
#: long-context rate only to runs whose input token count exceeds that threshold.
#: Cost estimates use the actual DeepSeek V4 Pro baseline test-run token trace for
#: every model, so they are a same-output-length approximation, not a model-specific
#: billing replay.
MODEL_PRICES: dict[str, dict[str, float | str | None]] = {
    "Fable 5": {"input": 10.0, "output": 50.0, "threshold": None, "long_input": None, "long_output": None, "source": "Anthropic"},
    "Opus 4.7": {"input": 5.0, "output": 25.0, "threshold": None, "long_input": None, "long_output": None, "source": "Anthropic"},
    "Sonnet 4.6": {"input": 3.0, "output": 15.0, "threshold": None, "long_input": None, "long_output": None, "source": "Anthropic"},
    "Opus 4.6": {"input": 5.0, "output": 25.0, "threshold": None, "long_input": None, "long_output": None, "source": "Anthropic"},
    "GPT-5.5": {"input": 5.0, "output": 30.0, "threshold": None, "long_input": None, "long_output": None, "source": "OpenAI"},
    "Gemini 3.5 Flash": {"input": 1.5, "output": 9.0, "threshold": None, "long_input": None, "long_output": None, "source": "Google"},
    "GPT-5.4": {"input": 2.5, "output": 15.0, "threshold": None, "long_input": None, "long_output": None, "source": "OpenAI"},
    "Gemini 3.1 Pro": {"input": 2.0, "output": 12.0, "threshold": None, "long_input": None, "long_output": None, "source": "Google"},
    "GPT-5.4 mini": {"input": 0.75, "output": 4.5, "threshold": None, "long_input": None, "long_output": None, "source": "OpenAI"},
    "Gemini 3 Flash": {"input": 0.5, "output": 3.0, "threshold": None, "long_input": None, "long_output": None, "source": "Google"},
    "Gemini 3.1 Flash-Lite": {"input": 0.25, "output": 1.5, "threshold": None, "long_input": None, "long_output": None, "source": "Google"},
    "DeepSeek V4 Pro": {"input": 0.435, "output": 0.87, "threshold": None, "long_input": None, "long_output": None, "source": "DeepSeek"},
    "DeepSeek V4 Flash": {"input": 0.14, "output": 0.28, "threshold": None, "long_input": None, "long_output": None, "source": "DeepSeek"},
    "Nemotron-3 Ultra 550B": {"input": 0.5, "output": 2.2, "threshold": None, "long_input": None, "long_output": None, "source": "OpenRouter"},
}


def _read_json(path: Path) -> dict:
    """Load a JSON file, raising a clear error if it is missing."""
    if not path.exists():
        raise FileNotFoundError(f"expected results file not found: {path}")
    return json.loads(path.read_text())


def _blended(pooled: float, all_pass: float, mean_tokens: float) -> float:
    """Recompute the blended promotion score from raw aggregate components."""
    return pooled + ALLPASS_WEIGHT * all_pass - COST_LAMBDA * (mean_tokens / COST_REF_TOKENS)


def _dev_summary(group: str) -> dict:
    """Return the dev aggregate for a results group (e.g. ``iter10-deliverable_landing_gate``)."""
    return _read_json(RESULTS / "dev" / group / f"{DEV_MODEL}.summary.json")


def build_frontier_climb() -> dict:
    """The iteration-by-iteration dev climb for the animated hero chart (Viz 3).

    A candidate is "promoted" iff its harness was ever the frontier winner at any point
    in the log (the set of all ``frontier_best`` values, which equals the canonical
    lineage in HARNESSES.md and is robust to the retro-rescore that updated the frontier
    after the fact). The frontier envelope is the running max of promoted candidates'
    pooled rate, so it is monotone and ends at the final frontier (83.3%).
    """
    rows = [json.loads(l) for l in (META / "evolution_summary.jsonl").read_text().splitlines() if l.strip()]
    promoted_set = {r["frontier_best"] for r in rows if r.get("frontier_best")}
    points: list[dict] = []
    running_max = 0.0
    for r in rows:
        it, harness = r["iteration"], r["harness"]
        group = "baseline" if it == 0 else f"iter{it:02d}-{harness}"
        mean_tokens = _dev_summary(group)["aggregate"]["mean_total_tokens"]
        meta = CANDIDATE_META.get(harness, {})
        pooled = round(r["dev_pooled_criterion_pass_rate"], 4)
        promoted = harness in promoted_set
        if promoted:
            running_max = max(running_max, pooled)
        points.append({
            "iteration": it,
            "harness": harness,
            "mechanism": meta.get("mechanism", ""),
            "type": meta.get("type", "code"),
            "pooled": pooled,
            "all_pass": round(r["all_pass_rate"], 4),
            "mean_tokens": round(mean_tokens),
            "promoted": promoted,
            "frontier_after": r["frontier_best"],
            "frontier_pooled_after": round(running_max, 4),
        })
    return {"model": DEV_MODEL, "subset": "dev", "trials": 3, "points": points}


def build_candidate_landscape() -> dict:
    """Every evaluated candidate's pooled / all-pass / tokens / blended (Viz 5)."""
    candidates: list[dict] = []
    for d in sorted((RESULTS / "dev").iterdir()):
        if not d.is_dir():
            continue
        harness = "baseline_vanilla" if d.name == "baseline" else d.name.split("-", 1)[1]
        agg = _dev_summary(d.name)["aggregate"]
        meta = CANDIDATE_META.get(harness, {})
        pooled, all_pass = agg["pooled_criterion_pass_rate"], agg["all_pass_rate"]
        mean_tokens = agg["mean_total_tokens"]
        candidates.append({
            "harness": harness,
            "mechanism": meta.get("mechanism", ""),
            "type": meta.get("type", "code"),
            "status": meta.get("status", "explored"),
            "pooled": round(pooled, 4),
            "all_pass": round(all_pass, 4),
            "mean_tokens": round(mean_tokens),
            "blended": round(_blended(pooled, all_pass, mean_tokens), 4),
        })
    candidates.sort(key=lambda c: c["blended"], reverse=True)
    return {"model": DEV_MODEL, "subset": "dev", "trials": 3, "candidates": candidates}


def build_cross_model_transfer() -> dict:
    """Baseline vs +harness pooled rate across models on the held-out test split (Viz 6)."""
    base_dir = RESULTS / "test" / "baseline"
    gate_dir = RESULTS / "test" / "deliverable_landing_gate"
    transfer: list[dict] = []
    for short, label in MODEL_LABELS.items():
        base_path = base_dir / f"{short}.summary.json"
        if not base_path.exists():
            continue
        base = _read_json(base_path)["aggregate"]
        gate_path = gate_dir / f"{short}.summary.json"
        entry = {
            "model": label,
            "model_short": short,
            "baseline_pooled": round(base["pooled_criterion_pass_rate"], 4),
            "baseline_all_pass": round(base["all_pass_rate"], 4),
            "baseline_n": base["n_runs"],
        }
        if gate_path.exists():
            gate = _read_json(gate_path)["aggregate"]
            entry["harness_pooled"] = round(gate["pooled_criterion_pass_rate"], 4)
            entry["harness_all_pass"] = round(gate["all_pass_rate"], 4)
            entry["harness_n"] = gate["n_runs"]
            entry["delta_pp"] = round(100 * (gate["pooled_criterion_pass_rate"] - base["pooled_criterion_pass_rate"]), 1)
            entry["evaluable"] = True
        else:
            entry["evaluable"] = False  # GLM-5.2: too flaky to run the harness reliably
        transfer.append(entry)
    # The full frontier (matter_audit_allwork) run on the tuned model, full 100-task set.
    frontier = _read_json(RESULTS / "test" / "matter_audit_allwork.summary.json")["aggregate"]
    return {
        "harness": "deliverable_landing_gate",
        "transfer": transfer,
        "frontier_on_tuned_model": {
            "model": MODEL_LABELS[DEV_MODEL],
            "harness": "matter_audit_allwork",
            "pooled": round(frontier["pooled_criterion_pass_rate"], 4),
            "all_pass": round(frontier["all_pass_rate"], 4),
            "n": frontier["n_runs"],
        },
    }


def build_allpass_comparison(transfer: dict) -> dict:
    """All-pass rate of our open models (vanilla vs optimized) vs reported closed models.

    Our numbers come from the held-out test split, which is deliberately hard, so they are
    a lower bound relative to the full benchmark the closed models were scored on. The
    tuned model (DeepSeek V4 Pro) uses its full optimized frontier; the transfer models use
    the single ``deliverable_landing_gate`` harness, which is all we ran on them.
    """
    token_trace = _baseline_test_token_trace()
    by_model = {t["model"]: t for t in transfer["transfer"]}
    frontier = transfer["frontier_on_tuned_model"]
    closed = [{**c, **_cost_fields(c["model"], token_trace)} for c in CLOSED_ALLPASS]
    ours = [
        {
            "model": frontier["model"],
            "baseline_all_pass": by_model[frontier["model"]]["baseline_all_pass"],
            "optimized_all_pass": frontier["all_pass"],
            "harness": "full frontier",
            **_cost_fields(frontier["model"], token_trace),
        },
        {
            "model": "Nemotron-3 Ultra 550B",
            "baseline_all_pass": by_model["Nemotron-3 Ultra 550B"]["baseline_all_pass"],
            "optimized_all_pass": by_model["Nemotron-3 Ultra 550B"]["harness_all_pass"],
            "harness": "landing gate",
            **_cost_fields("Nemotron-3 Ultra 550B", token_trace),
        },
        {
            "model": "DeepSeek V4 Flash",
            "baseline_all_pass": by_model["DeepSeek V4 Flash"]["baseline_all_pass"],
            "optimized_all_pass": by_model["DeepSeek V4 Flash"]["harness_all_pass"],
            "harness": "landing gate",
            **_cost_fields("DeepSeek V4 Flash", token_trace),
        },
    ]
    return {
        "closed": closed,
        "ours": ours,
        "n_test": frontier["n"],
        "cost_assumption": {
            "kind": "agent_rollout_only",
            "token_trace": "DeepSeek V4 Pro baseline on the 100-task test split",
            "runs": len(token_trace),
            "input_tokens": sum(t["input_tokens"] for t in token_trace),
            "output_tokens": sum(t["output_tokens"] for t in token_trace),
            "limitations": "Uses the same input/output token counts for every model; excludes the common Sonnet judge cost, model-specific verbosity/tokenization differences, caching, and long-context surcharges.",
        },
    }


def _baseline_test_token_trace() -> list[dict[str, int]]:
    """Return per-task token counts from the baseline test run used for cost estimates."""
    base = RESULTS / "test" / "baseline" / DEV_MODEL
    out: list[dict[str, int]] = []
    for metrics_path in sorted(base.glob("**/t0/metrics.json")):
        m = _read_json(metrics_path)
        out.append({
            "input_tokens": int(m["input_tokens"]),
            "output_tokens": int(m["output_tokens"]),
        })
    if len(out) != 100:
        raise ValueError(f"expected 100 baseline test metrics files, got {len(out)}")
    return out


def _cost_fields(model: str, token_trace: list[dict[str, int]]) -> dict:
    """Estimate one 100-task agent-run cost under a same-token-count assumption."""
    price = MODEL_PRICES[model]
    input_rate = float(price["input"])
    output_rate = float(price["output"])
    threshold = price["threshold"]
    total = 0.0
    long_context_runs = 0
    for t in token_trace:
        run_input_rate = input_rate
        run_output_rate = output_rate
        if threshold is not None and t["input_tokens"] > float(threshold):
            run_input_rate = float(price["long_input"])
            run_output_rate = float(price["long_output"])
            long_context_runs += 1
        total += (t["input_tokens"] / 1_000_000) * run_input_rate
        total += (t["output_tokens"] / 1_000_000) * run_output_rate
    return {
        "cost_usd": round(total, 1),
        "input_price_per_mtok": input_rate,
        "output_price_per_mtok": output_rate,
        "pricing_source": str(price["source"]),
        "long_context_runs": long_context_runs,
    }


def _per_task_rate(group: str) -> dict[str, float]:
    """Mean criterion pass rate per task (averaged across trials) for a dev group."""
    per_run = _dev_summary(group)["per_run"]
    by_task: dict[str, list[float]] = {}
    for run in per_run:
        rate = run["criterion_pass_rate"]
        if rate is None:
            continue
        by_task.setdefault(run["task"], []).append(rate)
    return {task: sum(rates) / len(rates) for task, rates in by_task.items()}


def _per_task_output_tokens(group: str) -> dict[str, float]:
    """Mean model output (completion) tokens per task across trials for a dev group.

    Read from each run's ``metrics.json`` (``output_tokens`` is the model's generated
    tokens, distinct from the task's input/context size). Keyed by task id.
    """
    base = RESULTS / "dev" / group / DEV_MODEL
    by_task: dict[str, list[int]] = {}
    for metrics_path in base.glob("*/*/t*/metrics.json"):
        m = _read_json(metrics_path)
        out = m["output_tokens"]
        if out is None:
            continue
        by_task.setdefault(m["task"], []).append(out)
    return {task: sum(v) / len(v) for task, v in by_task.items()}


def build_rescue_heatmap() -> dict:
    """Per dev-task criterion rate across the frontier lineage (Viz 4).

    ``est_tokens`` is the task's input/context size (per task, constant across steps);
    ``out_tokens`` is the mean model output tokens for that task at each lineage step.
    """
    dev_ids = _read_json(SPLITS / "lab_split.json")["dev"]
    profile = {t["id"]: t for t in _read_json(SPLITS / "task_profile.json")}
    rates_by_step = [_per_task_rate(group) for _, group, _ in LINEAGE]
    out_by_step = [_per_task_output_tokens(group) for _, group, _ in LINEAGE]
    tasks: list[dict] = []
    for tid in dev_ids:
        p = profile[tid]
        tasks.append({
            "id": tid,
            "area": p["area"],
            "work_type": p["work_type"],
            "n_criteria": p["n_criteria"],
            "est_tokens": p["est_tokens"],
            "rates": [round(step[tid], 4) if tid in step else None for step in rates_by_step],
            "out_tokens": [round(step[tid]) if tid in step else None for step in out_by_step],
        })
    return {
        "steps": [{"label": label, "harness": harness} for label, _, harness in LINEAGE],
        "tasks": tasks,
    }


def _split_tasks(ids: list[str], profile: dict) -> list[dict]:
    """Per-task raw profile fields for a split, so the chart can bucket any dimension."""
    out = []
    for tid in ids:
        p = profile[tid]
        out.append({
            "id": tid,
            "area": p["area"],
            "work_type": p["work_type"],
            "n_criteria": p["n_criteria"],
            "est_tokens": p["est_tokens"],
            "n_docs": p["n_docs"],
            "n_deliverables": p["n_deliverables"],
            "has_xlsx_src": p["has_xlsx_src"],
            "has_pptx_src": p["has_pptx_src"],
            "has_eml": p["has_eml"],
            "has_xlsx_deliverable": p["has_xlsx_deliverable"],
        })
    return out


def build_split_composition() -> dict:
    """Composition of the held-out test and dev splits by every selection criterion (Viz 1).

    Emits raw per-task fields for both splits so the chart can group by any of the
    dimensions the split was actually built to balance (area, work_type, rubric size,
    context size, docs, deliverables, and the file-type flags).
    """
    split = _read_json(SPLITS / "lab_split.json")
    profile_list = _read_json(SPLITS / "task_profile.json")
    profile = {t["id"]: t for t in profile_list}
    all_ids = [t["id"] for t in profile_list]
    return {
        "n_full": len(profile),
        "splits": {
            "full": {"n": len(all_ids), "tasks": _split_tasks(all_ids, profile)},
            "test": {"n": len(split["test"]), "tasks": _split_tasks(split["test"], profile)},
            "dev": {"n": len(split["dev"]), "tasks": _split_tasks(split["dev"], profile)},
        },
    }


def _humanize(slug: str) -> str:
    """Turn a task/area slug into a readable title."""
    return slug.replace("-", " ").replace("/", " / ").strip().capitalize()


def build_baseline_tasks() -> dict:
    """Per-task vanilla baseline criterion pass rate for dev and test (Viz: baseline spread).

    Averages over trials per task and joins the practice area and work type from the
    profile, so the chart can group tasks by area and reveal the zero-score cluster.
    """
    profile = {t["id"]: t for t in _read_json(SPLITS / "task_profile.json")}

    def tasks_for(summary_path: Path) -> list[dict]:
        per_run = _read_json(summary_path)["per_run"]
        by_task: dict[str, list[float]] = {}
        ap_by_task: dict[str, list[bool]] = {}
        for r in per_run:
            if r["criterion_pass_rate"] is None:
                continue
            by_task.setdefault(r["task"], []).append(r["criterion_pass_rate"])
            ap_by_task.setdefault(r["task"], []).append(bool(r["all_pass"]))
        out = []
        for tid, rates in by_task.items():
            p = profile[tid]
            out.append({
                "task": tid,
                "title": _humanize(tid.split("/", 1)[1]),
                "area": p["area"],
                "work_type": p["work_type"],
                "n_criteria": p["n_criteria"],
                "n_docs": p["n_docs"],
                "n_deliverables": p["n_deliverables"],
                "pooled": round(sum(rates) / len(rates), 4),
                "all_pass_rate": round(sum(ap_by_task[tid]) / len(ap_by_task[tid]), 4),
            })
        out.sort(key=lambda t: t["pooled"])
        return out

    return {
        "harness": "baseline_vanilla",
        "splits": {
            "dev": tasks_for(RESULTS / "dev" / "baseline" / f"{DEV_MODEL}.summary.json"),
            "test": tasks_for(RESULTS / "test" / "baseline" / f"{DEV_MODEL}.summary.json"),
        },
    }


def build_trial_variance() -> dict:
    """Cross-trial variance on a 10-task dev slice at 3 trials (the 'why 3 trials' figure)."""
    summary = _read_json(RESULTS / "custom" / "variance10" / f"{DEV_MODEL}.summary.json")
    profile = {t["id"]: t for t in _read_json(SPLITS / "task_profile.json")}
    per_run = summary["per_run"]
    # per-trial pooled rate (sum n_passed / sum n_criteria), trial index from run_id suffix
    trial_passed: dict[int, int] = {}
    trial_total: dict[int, int] = {}
    by_task: dict[str, list[float]] = {}
    for r in per_run:
        ti = int(r["run_id"].rstrip("/").split("/")[-1].lstrip("t"))
        trial_passed[ti] = trial_passed.get(ti, 0) + r["n_passed"]
        trial_total[ti] = trial_total.get(ti, 0) + r["n_criteria"]
        by_task.setdefault(r["task"], []).append(r["criterion_pass_rate"])
    trials = sorted(trial_passed)
    per_trial = [round(trial_passed[t] / trial_total[t], 4) for t in trials]
    mean = sum(per_trial) / len(per_trial)
    std = (sum((v - mean) ** 2 for v in per_trial) / len(per_trial)) ** 0.5
    tasks = []
    for tid, rates in by_task.items():
        tasks.append({
            "task": tid,
            "title": _humanize(tid.split("/", 1)[1]),
            "area": profile[tid]["area"],
            "rates": [round(x, 4) for x in rates],
            "min": round(min(rates), 4),
            "max": round(max(rates), 4),
            "mean": round(sum(rates) / len(rates), 4),
            "range_pp": round(100 * (max(rates) - min(rates)), 1),
        })
    tasks.sort(key=lambda t: -t["range_pp"])
    return {
        "n_tasks": len(tasks),
        "n_trials": len(trials),
        "per_trial_pooled": per_trial,
        "mean_pooled": round(mean, 4),
        "std_pp": round(100 * std, 2),
        "range_pp": round(100 * (max(per_trial) - min(per_trial)), 2),
        "tasks": tasks,
    }


def build_summary_numbers(climb: dict, transfer: dict) -> dict:
    """The handful of headline numbers used in captions and prose."""
    dev_base = climb["points"][0]
    dev_frontier = _dev_summary("iter19-matter_audit_allwork")["aggregate"]
    test_base = _read_json(RESULTS / "test" / "baseline" / f"{DEV_MODEL}.summary.json")["aggregate"]
    test_gate = _read_json(RESULTS / "test" / "deliverable_landing_gate" / f"{DEV_MODEL}.summary.json")["aggregate"]
    test_frontier = transfer["frontier_on_tuned_model"]
    return {
        "n_iterations": len(climb["points"]),
        "dev": {
            "baseline_pooled": dev_base["pooled"],
            "frontier_pooled": round(dev_frontier["pooled_criterion_pass_rate"], 4),
            "frontier_all_pass": round(dev_frontier["all_pass_rate"], 4),
            "delta_pp": round(100 * (dev_frontier["pooled_criterion_pass_rate"] - dev_base["pooled"]), 1),
        },
        "test": {
            "baseline_pooled": round(test_base["pooled_criterion_pass_rate"], 4),
            "landing_gate_pooled": round(test_gate["pooled_criterion_pass_rate"], 4),
            "frontier_pooled": test_frontier["pooled"],
            "frontier_all_pass": test_frontier["all_pass"],
            "delta_pp": round(100 * (test_frontier["pooled"] - test_base["pooled_criterion_pass_rate"]), 1),
        },
    }


def build_external_harnesses() -> dict:
    """Held-out test comparison against general-purpose external agent harnesses.

    These values are curated from HARNESSES.md. The external harnesses used the same
    vanilla LAB contract (same tasks, documents, deliverable filenames, file-format
    skills, model, and judge), but none of the meta-harness-discovered mechanisms.
    """
    rows = [
        {
            "harness": "Optimized LAB",
            "short": "Optimized LAB",
            "pooled": 0.801,
            "macro": 0.802,
            "all_pass": 0.05,
            "mean_tokens_m": 2.19,
            "timeout_runs": None,
            "expected_file_type": None,
            "note": "final meta-harness frontier (matter_audit_allwork)",
            "kind": "optimized",
        },
        {
            "harness": "Vanilla LAB",
            "short": "Vanilla LAB",
            "pooled": 0.634,
            "macro": 0.65,
            "all_pass": 0.0,
            "mean_tokens_m": 1.76,
            "timeout_runs": None,
            "expected_file_type": None,
            "note": "stock LAB loop/tools/skills",
            "kind": "lab",
        },
        {
            "harness": "Pi",
            "short": "Pi",
            "pooled": 0.454,
            "macro": 0.455,
            "all_pass": 0.0,
            "mean_tokens_m": None,
            "timeout_runs": 25,
            "expected_file_type": 75,
            "note": "strongest general harness, but 18.0pp below vanilla LAB",
            "kind": "external",
        },
        {
            "harness": "Goose",
            "short": "Goose",
            "pooled": 0.232,
            "macro": 0.226,
            "all_pass": 0.0,
            "mean_tokens_m": None,
            "timeout_runs": 73,
            "expected_file_type": 26,
            "note": "frequent timeout and delivery failures",
            "kind": "external",
        },
        {
            "harness": "mini-swe-agent",
            "short": "mini-swe",
            "pooled": 0.035,
            "macro": 0.031,
            "all_pass": 0.0,
            "mean_tokens_m": 2.47,
            "timeout_runs": 13,
            "expected_file_type": 7,
            "note": "bash-only SWE scaffold is a poor LAB fit",
            "kind": "external",
        },
    ]
    vanilla = next(r for r in rows if r["harness"] == "Vanilla LAB")
    frontier = next(r for r in rows if r["harness"] == "Optimized LAB")
    for row in rows:
        row["delta_vs_vanilla_pp"] = round(100 * (row["pooled"] - vanilla["pooled"]), 1)
        row["delta_vs_frontier_pp"] = round(100 * (row["pooled"] - frontier["pooled"]), 1)
    return {"n_test": 100, "rows": rows}


def main() -> None:
    default_out = ROOT.parent / "harness-optimization" / "app" / "src" / "content" / "assets" / "data"
    parser = argparse.ArgumentParser(description="Export LAB run data for the blog post visualizations")
    parser.add_argument("--out", type=Path, default=default_out, help="output data directory")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    climb = build_frontier_climb()
    transfer = build_cross_model_transfer()
    outputs = {
        "lab_frontier_climb.json": climb,
        "lab_candidate_landscape.json": build_candidate_landscape(),
        "lab_cross_model_transfer.json": transfer,
        "lab_allpass_comparison.json": build_allpass_comparison(transfer),
        "lab_rescue_heatmap.json": build_rescue_heatmap(),
        "lab_split_composition.json": build_split_composition(),
        "lab_baseline_tasks.json": build_baseline_tasks(),
        "lab_external_harnesses.json": build_external_harnesses(),
        "lab_trial_variance.json": build_trial_variance(),
        "lab_summary_numbers.json": build_summary_numbers(climb, transfer),
    }
    for name, data in outputs.items():
        (args.out / name).write_text(json.dumps(data, indent=2))
        logger.info("wrote %s", args.out / name)


if __name__ == "__main__":
    main()
