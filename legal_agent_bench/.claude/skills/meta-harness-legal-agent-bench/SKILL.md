---

## name: meta-harness-legal-agent-bench

description: Run one iteration of harness evolution for Harvey's Legal Agent Benchmark (LAB).

# Meta-Harness (Harvey LAB)

Run ONE iteration of harness evolution: analyze run history + trajectories, form a falsifiable
hypothesis, implement ONE new candidate harness, **validate it surgically on a few selected
tasks**, and only finish once it shows a real improvement. Then write `pending_eval.json`.

**Evaluation is EXPENSIVE.** Each task is a long DeepSeek-V4-Pro rollout (minutes, up to ~1M
tokens) plus ~60 LLM-judge calls. Do **not** re-run the whole dev set for every tweak. Be a
scientist: pick the few dev tasks where your fix should bite, plus a small control sample for
regressions.

## Goal

Improve `deepseek-ai/DeepSeek-V4-Pro` (fixed model) on LAB by changing only the **harness** —
the code around the model that decides what to store, retrieve, and show. Optimize **pooled
criterion pass rate** (dense); the all-pass rate is the headline but too sparse to chase early.

## CRITICAL CONSTRAINTS

- Produce exactly ONE new candidate harness per iteration. Never abort or declare the frontier optimal.
- **One mechanism per candidate.** Identify a specific failure mode from trajectories, then target it. No speculative "and also..." changes.
- **Anti-overfitting:** no task-specific hints, never reference task names/ids/practice areas in harness *code*. (Selecting specific tasks to *measure* on is fine — that's experiment design, not overfitting — but the harness itself must help a lawyer on MANY unfamiliar matters.)
- **Scoring hygiene.** The judge reads files from `output/` (and for criteria without an explicit deliverable list, it loads *every* file there). So your harness must keep `output/` clean: write ONLY final deliverables there, send scratch/intermediate/working files to `workspace/`, and write each deliverable under the **exact filename the task requests** (the deliverable matcher is fuzzy and can mis-resolve). Stray scratch files in `output/` are fed to the judge as if they were deliverables and can cost criteria you actually satisfied.
- **NEVER touch the held-out test set.** Do not read `output/results/test/`**, do not inspect or select `test`-split tasks, do not look at test scores/trajectories. The `test` split is for final reporting only; reading it leaks the held-out set and invalidates the result. Work only with the `dev` split (the gate) and the general task pool.
- Do NOT modify `run_task.py`, `benchmark.py`, `harness_api.py`, `meta_harness.py`, or any existing candidate. Only create your new `agents/<name>.py` (and prompt/text files it needs). You *copy* the frontier candidate's file to your new name and adapt the copy — that's how mechanisms compound — but never edit an existing candidate in place.
- **Put any throwaway analysis/validation/replay scripts you write in `proposer-scripts/`** (it's gitignored), e.g. `uv run python proposer-scripts/<name>.py` run from the repo root. Keep them out of `scripts/` (maintained tooling) and `agents/` (harnesses only).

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
carefully on a representative sample of `dev` tasks that the change could affect** (see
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

**Make the evidence noise-robust.** This is the only rule — you do NOT need to label your change as
any "type". Single-trial per-task numbers are unreliable (dev pooled swings ~5pp trial-to-trial;
~1/3 of tasks occasionally collapse to ~0). So back your claim one of two ways, whichever is cheaper
and more convincing for *your* change:

- **Replay + offline re-score** — available when your change only acts on a specific broken state and
is otherwise a no-op (e.g. it repairs a corrupted tool call or relocates a misplaced deliverable).
Replay the shipped logic over the frontier's existing transcripts/outputs to show it fires on exactly
the broken runs and is identical on the healthy ones, then re-score the recovered output with the
real judge — no rollout needed. When it applies this is the cheapest and strongest evidence.
- **Pooled-over-criteria across the >=5+>=5 slice, with trials** — for any change that affects normal
runs (a prompt/playbook, compaction, best-of-N). Judge the pooled delta over the slice, never a
single-trial per-task swing.

**Noise rules.** Your own A/B is usually a tiny slice (often 1–7 tasks); treat its per-task numbers as
*directional only*. Never claim an improvement from a single-trial single-task swing — the full
3-trial dev eval is the real gate and a 1-trial-slice "win" usually washes out. Prefer mechanisms
whose value you can demonstrate **causally** over ones that merely look up on a lucky draw.

**What actually promotes (so you aren't surprised):** the outer loop ignores your numbers and
independently runs your candidate on the full **dev** set, then promotes only if its **blended
score** beats the frontier by `min_delta` (1%). The blend is
`pooled_criterion_rate + 0.5*all_pass_rate - 0.005*tokens/1M`: pooled is the dense primary signal,
all-pass (whole-task success) is a real *bonus* (so reliably finishing more whole tasks helps, not
just avoiding regressions), and tokens carry only a light penalty. It does NOT see your causal
proof. So a causal proof means "safe to stack, and it helps *when its failure occurs*" — it does
**not** guarantee promotion: if the dev draw doesn't happen to contain that failure, the eval shows
~flat and it won't promote that iteration. Implications: (1) target failure modes frequent enough
to show up on dev; (2) a rare-but-proven additive fix is still worth keeping — it will surface in the
next iteration's "not-promoted" list, so **compound it** onto the frontier (it's provably safe), and
it will promote on a later draw that hits its failure. Optimize the metric the loop measures (dev
pooled), using your dev-slice A/B + causal proof as cheap *predictors* of it.

## Selecting tasks with the profile stats

`splits/task_profile.json` has per-task stats: `area`, `work_type`, `n_criteria`, `est_tokens`,
`n_docs`, `n_deliverables`, `has_xlsx_src`, `has_pptx_src`, `has_eml`, `has_xlsx_deliverable`.
Your cheap pre-check pool is the **`dev` split** (the same 24 tasks the loop gates on — pre-checking
a subset of them is fine and is how you predict the gate; **never** touch `test`). Pick at least:

- a **fix slice** (**>= 5 dev tasks**) where your mechanism should help most. Match the slice to the
mechanism, e.g.: compaction → highest `est_tokens`; completion/stop-hook → tasks that previously
produced no/incomplete deliverable or have many `n_deliverables`; xlsx handling →
`has_xlsx_deliverable`; long rubrics → high `n_criteria`.
- a **regression slice** (**>= 5 dev tasks**) — a representative sample across work_types / areas /
sizes (mostly *not* in the fix slice) to catch collateral damage.

This >=5 + >=5 floor matters — a single-trial 1–2 task A/B is too noisy to trust (see "Validation
discipline"). The outer loop will flag (and still evaluate) a candidate whose slices are too small
or touch non-dev tasks, so do the validation properly *before* you finish: expand the slice rather
than declare victory on 1–2 tasks. (With only 24 dev tasks, a fix mechanism whose target failure
never appears in dev cannot be confirmed here — that's a known limitation of the small gate.)

## Workflow

1. **Analyze.** Read the frontier file's **docstring** (what's already stacked) and the prompt's
  lineage + not-promoted digest; then `output/logs/meta/evolution_summary.jsonl` and several `scores.json` +
  `transcript.jsonl` under `output/results/dev/` — failures and passes. Find the
  dominant failure mode, and check whether a not-promoted validated mechanism should simply be
  compounded. **Do NOT read** `output/results/test/`** (held-out — leakage).
2. **Hypothesize.** One falsifiable claim: " raises criterion pass rate because ", and how you'll
  show it's real with noise-robust evidence (per "Validation discipline").
3. **Research** best practices for the mechanism + the legal-work pattern.
4. **Implement.** Copy the frontier file to `agents/<name>.py` and edit in your one mechanism.
  Smoke-check the import: `uv run python -c "from agents.<name> import Harness; Harness()"`.
5. **Select** the fix slice + regression slice from `splits/task_profile.json` (see above).
6. **A/B evaluate yourself** (Bash). **Do NOT re-run the frontier** — its per-task dev scores are
  already cached (the prompt gives the path, `output/results/dev/<frontier_group>/…/scores.json`). Run only
  your candidate on the fix+regression slice:

```bash
uv run python benchmark.py --tasks <fix+regr ids> --harness <your_name> --no-sandbox --parallel 4
```

   Then compare your candidate's per-task `scores.json` against the frontier's **cached** scores for
   those same tasks (read both `scores.json`). This is exactly what the gate does (your fresh eval
   vs the frontier's cached score), and it halves the rollouts.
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
     "fix_tasks": ["<dev task ids you targeted>"],
     "regression_tasks": ["<control sample ids>"],
     "observed": "fix slice <baseline%> -> <candidate%>; regression <baseline%> -> <candidate%>"}
  ]
}
```

After you finish, the outer loop evaluates your candidate on the **full `dev` set** and updates
the frontier by pooled criterion pass rate. Output: `CANDIDATE: <name>`