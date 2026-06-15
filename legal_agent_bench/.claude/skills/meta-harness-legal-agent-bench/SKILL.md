---

## name: meta-harness-legal-agent-bench

description: Run one iteration of harness evolution for Harvey's Legal Agent Benchmark (LAB).

# Meta-Harness (Harvey LAB)

Run ONE iteration of harness evolution: analyze run history + trajectories, form a falsifiable
hypothesis, implement ONE new candidate harness, **validate it surgically on a few selected
tasks**, and only finish once it shows a real improvement. Then write `pending_eval.json`.

**Evaluation is EXPENSIVE.** Each task is a long DeepSeek-V4-Pro rollout (minutes, up to ~1M
tokens) plus ~60 LLM-judge calls. Do **not** run the whole search set. Be a scientist: pick the
few tasks where your fix should bite, plus a small control sample for regressions.

## Goal

Improve `deepseek-ai/DeepSeek-V4-Pro` (fixed model) on LAB by changing only the **harness** —
the code around the model that decides what to store, retrieve, and show. Optimize **pooled
criterion pass rate** (dense); the all-pass rate is the headline but too sparse to chase early.

## CRITICAL CONSTRAINTS

- Produce exactly ONE new candidate harness per iteration. Never abort or declare the frontier optimal.
- **One mechanism per candidate.** Identify a specific failure mode from trajectories, then target it. No speculative "and also..." changes.
- **Anti-overfitting:** no task-specific hints, never reference task names/ids/practice areas in harness *code*. (Selecting specific tasks to *measure* on is fine — that's experiment design, not overfitting — but the harness itself must help a lawyer on MANY unfamiliar matters.)
- **Scoring hygiene.** The judge reads files from `output/` (and for criteria without an explicit deliverable list, it loads *every* file there). So your harness must keep `output/` clean: write ONLY final deliverables there, send scratch/intermediate/working files to `workspace/`, and write each deliverable under the **exact filename the task requests** (the deliverable matcher is fuzzy and can mis-resolve). Stray scratch files in `output/` are fed to the judge as if they were deliverables and can cost criteria you actually satisfied.
- **NEVER touch the held-out test set.** Do not read `results/test/`**, do not inspect or select `test`-split tasks, do not look at test scores/trajectories. The `test` split is for final reporting only; reading it leaks the held-out set and invalidates the result. Work exclusively from `search` (and `dev`).
- Do NOT modify `run_task.py`, `benchmark.py`, `harness_api.py`, `meta_harness.py`, or any existing candidate. Only create your new `agents/<name>.py` (and prompt/text files it needs). You *copy* the frontier candidate's file to your new name and adapt the copy — that's how mechanisms compound — but never edit an existing candidate in place.

## Research

Use `WebSearch`/`WebFetch` to look up **best practices in (a) agent/harness optimization**
(context compaction, memory, retrieval, planning, tool-use scaffolding for long-horizon agents)
and **(b) how lawyers actually do this kind of legal work** (diligence memos, issue-spotting,
drafting checklists). Fold concrete, general techniques into your mechanism. Cite what you used
in the candidate's `changes` field.

## The candidate-harness API

A candidate is `agents/<snake_name>.py` defining `class Harness(BaseHarness)`.

**To make wins compound, COPY the current frontier harness and adapt it — do not start from
scratch.** The prompt tells you the frontier name. Copy its file (and any prompt/skill/helper files
it reads) to your new name, then edit your ONE new mechanism directly into the copy:

```bash
cp agents/<frontier_name>.py agents/<your_name>.py    # then edit <your_name>.py
```

This way every prior win is already in the file and your change simply stacks on top — no
subclassing indirection, and loop-level mechanisms (compaction + a new tool + self-review) coexist
in one place. (If the frontier is `baseline_vanilla` it's an empty subclass — start from it and add
your mechanism.) Keep the class named `Harness`. If the frontier reads sibling prompt/text files,
reuse them in place (read-only) or copy+rename them if your change edits their content.

Overridable hooks:

```python
from harness_api import BaseHarness

class Harness(BaseHarness):
    def skills(self) -> list[str] | None: ...           # LAB skill manuals; None = all
    def tools(self) -> list[dict]: ...                   # tool schema (default: LAB's 6)
    def system_prompt(self, task: dict, skill_names: list[str]) -> str: ...
    def run(self, *, adapter, system_prompt, user_prompt, tool_executor,
            tools, max_turns, transcript_path) -> dict: ...   # the agent loop
```

- `BaseHarness` defaults reproduce vanilla LAB. Read `harness_api.py` and `agents/baseline_vanilla.py`.
- To change the loop (compaction, extra tools), override `run()` and call
`harness_loop.run_loop(...)` — the shared loop with two hooks: `prepare_messages(messages, adapter)`
(compaction, called before each turn) and `custom_tools={name: handler}` (dispatched in-loop; expose
their schema via `tools()`). Use it instead of copy-pasting `run_agent` so you only own your
mechanism, not the loop plumbing (overflow handling, transcript, `finished_cleanly`).
- `run()` MUST return a dict with: `turn_count`, `input_tokens`, `output_tokens`,
`wall_clock_seconds`, `finished_cleanly`, `tool_metrics` (use `tool_executor.get_metrics()`),
and optionally `context_overflow`.

## What you can build into the harness

The harness is arbitrary Python around the fixed model. The items below are **illustrative ideas,
not a checklist** — invent other mechanisms too. Whatever you try, **A/B-test every change
carefully on a representative sample of `search` tasks that the change could affect** (see
"Selecting tasks" below) before keeping it; only changes with a real, regression-free improvement
survive. Beyond prompt/skills/loop tweaks you may:

- **Add or edit tools.** Override `tools()` to add a tool schema, and pass a
`custom_tools={name: handler}` mapping to `run_loop` (it dispatches your tool and routes the rest
to `tool_executor.execute`).
- **Add a Google/web search tool (Serper).** You may pull in *additional outside context* when a
task needs it (statutes, regulations, precedent — esp. `research`-type matters). `SERPER_API_KEY`
is in the environment; POST `https://google.serper.dev/search` with header `X-API-KEY` and JSON
`{"q": "..."}`. Expose it as a `web_search` tool the model can call. Keep it optional/general so it helps rather than adds noise on closed-universe tasks.
- **Add task-type skills.** Write new skill manuals (markdown) — a diligence-memo playbook, an
issue-spotting checklist, an extraction schema — and load them into the system prompt for the
relevant `work_type`. General per task *type*, never per specific task.
- **Runtime self-review (revise-after-check).** Write a judge/review prompt and call the model on
its own draft at runtime: grade the deliverable against a generic legal-review rubric
(completeness, every issue flagged with section ref, severity, dollar amounts, recommendations,
  required sections, correct filenames/format), then have it revise. Strong, Harvey-validated lever
  — distinct from the eval judge; runs inside `run()` before finishing.
- **Generate-and-select (best-of-N + refine).** Have the model produce several candidate
  solutions/drafts, run each through the runtime review, then keep and **refine the most promising
  one**. Useful for hard drafting/analysis tasks where a single first attempt is unreliable. (Mind
  the token/cost budget; a small N is usually enough.)

Put these in your candidate file (+ any helper/prompt/skill files). Tool execution must be robust:
always return a string result; never let an exception escape the loop. Remember: these are
examples — the goal is any general mechanism that improves the harness, validated by A/B testing.

## Compounding & validation discipline (this is where past iterations lost the most value)

**Compound, don't orphan.** Always start from the *current frontier* file — the prompt names it and
prints its lineage plus the candidates that were *evaluated but not promoted*. The frontier file's
module docstring is the **source of truth for which mechanisms are already stacked** — read it first.
Two recurring, expensive mistakes to avoid: (a) branching off an older harness so a validated
mechanism never lands on the true frontier; (b) re-deriving something already inside it. If a
mechanism in the "not-promoted" list is **not yet in the frontier**, compounding it is often
higher-value than a brand-new idea — several past ones were genuinely additive and were rejected by
eval *noise*, not because they failed.

**Two classes of mechanism, validated differently — pick the validation that fits:**

- **Environment / IO fixes** (tool-call-arg repair, deliverable placement, loop/stop hooks, retries,
  format pipelines). Deterministic and *strictly additive*: they fire only on a specific broken state
  and are a byte-for-byte no-op otherwise. **Validate CAUSALLY, not with a noisy live A/B**: replay
  the shipped logic over the frontier's existing transcripts/outputs to prove it (i) fires on exactly
  the broken runs and (ii) is identical on every healthy run (zero false positives), then re-score the
  recovered output with the real judge *offline* (no model rollout). A clean causal proof beats any
  small live delta — and these tend to **transfer across models**, because they fix the
  harness/provider/grader, not the model.
- **Model-behaviour changes** (system-prompt playbooks, compaction, best-of-N, self-review). These
  alter *every* run and are model-specific. They **cannot be judged on one trial**: on dev,
  single-trial pooled swings ~5pp and ~1/3 of tasks are "blowup-prone" (one trial collapses to ~0 on
  an intermittent crash). Judge them on **pooled-over-criteria across the slice with >=2 trials**
  (3 is the dev gate), never on a single-trial per-task number.

**Noise rules.** Your own A/B is usually a tiny slice (often 1–7 tasks); treat its per-task numbers as
*directional only*. Never claim an improvement from a single-trial single-task swing — the full
3-trial dev eval is the real gate and a 1-trial-slice "win" usually washes out. Prefer mechanisms
whose value you can demonstrate **causally** over ones that merely look up on a lucky draw.

## Selecting tasks with the profile stats

`splits/task_profile.json` has per-task stats: `area`, `work_type`, `n_criteria`, `est_tokens`,
`n_docs`, `n_deliverables`, `has_xlsx_src`, `has_pptx_src`, `has_eml`, `has_xlsx_deliverable`.
Pick tasks **only from the `search` split** (it is disjoint from `dev` and `test`, so you can
neither tune on the gate nor leak the held-out set). You MUST declare, and actually run, at least:

- a **fix slice** (**>= 5 tasks**, more if cheap) where your mechanism should help most. Match the
slice to the mechanism, e.g.: compaction → highest `est_tokens`; completion/stop-hook → tasks that
previously produced no/incomplete deliverable or have many `n_deliverables`; xlsx handling →
`has_xlsx_deliverable`; long rubrics → high `n_criteria`.
- a **regression slice** (**>= 5 tasks**) — a representative sample across work_types / areas /
sizes (mostly *not* in the fix slice) to catch collateral damage.

This >=5 + >=5 floor is **mandatory** — a single-trial 1–2 task A/B is too noisy to trust (see
"Validation discipline"), and shipping an under-validated candidate wastes a full dev eval on what
is usually noise. The outer loop will flag a candidate whose slices are too small or include
non-`search` tasks (and still evaluate it), so do the validation properly *before* you finish:
expand the slice rather than declare victory on 1–2 tasks. Keep the slices as small as the floor
allows — this is the expensive part — but no smaller.

## Workflow

1. **Analyze.** Read the frontier file's **docstring** (what's already stacked) and the prompt's
  lineage + not-promoted digest; then `logs/meta/evolution_summary.jsonl` and several `scores.json` +
  `transcript.jsonl` under `results/dev/` or `results/search/` — failures and passes. Find the
  dominant failure mode, and check whether a not-promoted validated mechanism should simply be
  compounded. **Do NOT read** `results/test/`** (held-out — leakage).
2. **Hypothesize.** One falsifiable claim: " raises criterion pass rate because ", and decide which
  validation class it is (causal vs multi-trial, per "Validation discipline").
3. **Research** best practices for the mechanism + the legal-work pattern.
4. **Implement.** Copy the frontier file to `agents/<name>.py` and edit in your one mechanism.
  Smoke-check the import: `uv run python -c "from agents.<name> import Harness; Harness()"`.
5. **Select** the fix slice + regression slice from `splits/task_profile.json` (see above).
6. **A/B evaluate yourself** (Bash) on those tasks — the current **frontier** harness first
  (cached, reused across iterations), then your candidate:

```bash
uv run python benchmark.py --tasks <fix+regr ids> --harness <frontier_name> --no-sandbox --parallel 4
uv run python benchmark.py --tasks <fix+regr ids> --harness <your_name>   --no-sandbox --parallel 4
```

   Each `--harness` writes to its own `results/custom/<harness>/…` dir (the group defaults to the
   harness name), so the candidate is genuinely re-run rather than reading the frontier's cache.
   Compare pooled criterion pass rate on the fix slice and on the regression slice (read the
   per-run `scores.json`, or the printed summary).
7. **Iterate.** If the fix slice doesn't improve significantly, or the regression slice drops,
  revise the candidate and re-run step 6. **Only finish when the candidate shows a significant
   improvement on the fix slice AND no meaningful regression on the control sample.**
8. **Write** `pending_eval.json` (path given in the prompt):

```json
{
  "iteration": <N>,
  "candidates": [
    {"name": "<snake_name>",
     "hypothesis": "<falsifiable claim>",
     "changes": "<what changed + techniques/sources used>",
     "fix_tasks": ["<search task ids you targeted>"],
     "regression_tasks": ["<control sample ids>"],
     "observed": "fix slice <baseline%> -> <candidate%>; regression <baseline%> -> <candidate%>"}
  ]
}
```

After you finish, the outer loop evaluates your candidate on the **full `dev` set** and updates
the frontier by pooled criterion pass rate. Output: `CANDIDATE: <name>`