# Legal Agent Bench (Meta-Harness × Harvey LAB)

Apply [Meta-Harness](../README.md) to Harvey's **Legal Agent Benchmark (LAB)**: baseline an
open model in LAB's vanilla harness, compare it against a more sophisticated harness
(Goose), then optimize the harness with the meta-harness loop.

- **Model under eval:** `deepseek-ai/DeepSeek-V4-Pro` via Hugging Face Inference Providers
  (OpenAI-compatible router). Bills the token owner's own account by default; set `HF_BILL_TO`
  (or `--bill-to`) to charge an org via `X-HF-Bill-To`.
- **Judge:** LAB's default `claude-sonnet-4-6` (Anthropic API key), all-pass rubric scoring.
- **Metrics:** criterion pass rate (dense, the optimization target) + all-pass rate (headline).
- **Proposer (meta-harness):** Claude via the CLI subscription (no API key).

LAB itself is vendored (pinned) under `vendor/harvey-labs/`; we add a thin LAB adapter over the
repo-root shared HF router transport helpers, host + podman execution, a frozen approximate split,
a caching judge, sweep runners, external-harness comparisons, and the meta-harness optimization loop.

## Setup

```bash
cd legal_agent_bench
bash scripts/setup.sh          # clone+pin harvey-labs, create uv (py3.13) env, check pandoc/podman
```

Put credentials in `../.env` (repo root) or `./.env`:

```
HF_TOKEN=...            # fine-grained, "Make calls to Inference Providers"
# HF_BILL_TO=...        # optional: bill an org; unset = bill your own account
# HF_PROVIDERS=...      # optional: comma-separated provider failover order
# HF_ROUTER_CONTEXT_LIMIT=1000000  # optional: external-harness model metadata
ANTHROPIC_API_KEY=...   # judge only
```

Prerequisites: `pandoc` (required, for `.docx` read + judge scoring). `podman` is optional —
runs default to it for full isolation, but `--no-sandbox` host mode is faithful for
everything except container isolation and is the recommended local default over the
synthetic benchmark data. On macOS the podman `applehv` VM is fragile under concurrent
container creation (see `ideas.md`); prefer `--no-sandbox`, low `--parallel`, or a
Linux host for sandboxed sweeps.

## Run one task

```bash
uv run python run_task.py \
  --task real-estate/extract-psa-key-terms/scenario-01 \
  --no-sandbox
```

Writes `output/results/<run-id>/{config.json,transcript.jsonl,metrics.json,output/,scores.json}`.
`scores.json` carries `all_pass`, `n_passed/n_criteria`, and `criterion_pass_rate`.

## Outputs & the HF bucket

All run artifacts live under a single `output/` root so they can be published to one place:

- `output/results/<split>/…` — every rollout, deliverable, and `scores.json`.
- `output/logs/meta/` — meta-loop state (`frontier.json`, `loop_state.json`,
  `evolution_summary.jsonl`) and **`proposer_sessions/`** (one dir per iteration:
  `events.jsonl`, `response.md`, per-tool logs).

`output/` is **gitignored** and backed by the HF bucket
[`joelniklaus/LAB-results`](https://huggingface.co/buckets/joelniklaus/LAB-results), which is the
source of truth. It is mounted read-write with [`hf-mount`](https://github.com/huggingface/hf-mount)
(NFS backend — no root, no kernel extension), so writes stream straight to the bucket:

```bash
brew install hf-mount   # one-time (macOS/Linux)
# mount the bucket at output/ (advanced-writes = supports in-place edits + seeks)
HF_TOKEN=$(hf auth token) hf-mount start bucket joelniklaus/LAB-results \
  "$(pwd)/output" --advanced-writes
hf-mount status                 # list mounts
hf-mount stop "$(pwd)/output"   # unmount
```

If you'd rather run against local disk and push in one shot (bucket writes are eventually
consistent — files can be stale for ~10 s and there is no cross-writer locking), skip the mount
and sync instead:

```bash
hf buckets sync ./output hf://buckets/joelniklaus/LAB-results          # push
hf buckets sync hf://buckets/joelniklaus/LAB-results ./output          # pull
```

## Splits

The frozen, committed split (`splits/lab_split.json`) is a seeded approximation of Harvey's
*unpublished* train/test split over the 1,251 public tasks — two disjoint sets:

- `test` (100) — held out; proportional-by-area + coverage floors; final reporting only.
- `dev` (24) — one task per practice area, context-bucket-spread; the fast-iteration gate the
  meta-harness optimizes against (the proposer pre-checks subsets of it; the loop gates on all 24).

> **Limitation — the dev gate bounds what can be optimized.** With only 24 dev tasks, the loop can
> only discover and confirm fixes for failure modes that actually *occur in dev*. An issue absent
> from dev won't be surfaced or promoted, even if it's common on the full benchmark. The optimized
> harness is therefore shaped by dev's failure distribution; a **larger dev set would expand the
> reachable improvements** (at proportionally higher eval cost). `test` is the guard that the dev-
> driven wins generalize.
>
> **Dev size scales with eval cost.** LAB is expensive to score (an LLM judge, ~60 calls/task), so
> dev is kept small (24). When scoring is cheap and deterministic — e.g. multiple-choice grading as
> in HLE — make dev **much larger**. Whatever the budget, dev should cover **as many of the
> benchmark's distinct problem types / failure modes as possible**: coverage of the problem space,
> not raw count, is what determines how much of the harness can be optimized.

The design rationale (the `test` coverage floors, context-size-by-tokens, the >1M-token matter,
reproducibility) is documented in
[`splits/README.md`](splits/README.md). Regenerate with `build_profile.py` then
`build_split.py --force`.

## Baseline sweep

```bash
uv run python benchmark.py --subset dev  --no-sandbox --parallel 4
uv run python benchmark.py --subset test --no-sandbox --parallel 4 --group baseline
```

Parallel (joblib), cached by deterministic run-id (interrupted sweeps resume), `tqdm`
progress. Runs are written to `output/results/<split>/<group>/<model_short>/<task>/t<trial>/` and a
per-model summary to `output/results/<split>/<group>/<model_short>.summary.json` (pooled criterion pass
rate, macro criterion pass rate, all-pass rate). `model_short` precedes `<task>` so each
(harness, model) cell is a single subtree — clean for comparing one harness across many models,
and the per-model summary means multiple models under one group don't clobber each other.
`output/` is gitignored and synced to the HF bucket (see [Outputs & the HF bucket](#outputs--the-hf-bucket)).

`<split>` is `test` or `dev` (the named splits) or **`custom`** — the catch-all for any run
invoked with `--tasks <ids>` instead of `--subset` (e.g. the proposer's ad-hoc A/B fix/regression
slices). `output/results/custom/` is throwaway scratch; only `test` and `dev` hold reportable runs.

**Any HF-router model** can be swapped in with `--model` (e.g. `--model Qwen/Qwen3-235B-A22B-Instruct-2507`
or `--model deepseek-ai/DeepSeek-V4-Pro:together`). The adapter looks up that model's providers on
the router and fails over between them automatically; pin a preferred one with `model:provider`.
The generic HF-router plumbing lives in `../shared/hf_router/`: streaming Chat Completions, provider
discovery/failover, transient retry classification, billing headers, and provider probing. LAB-specific
agent behavior stays here; future benchmarks should import `shared/hf_router` and implement their own
benchmark-specific adapter/wrapper.

Provider probing is shared but still available through the LAB compatibility wrapper:

```bash
uv run python scripts/test_providers.py \
  --model deepseek-ai/DeepSeek-V4-Pro \
  --trials 3 \
  --input-ktokens 60 \
  --out scripts/provider_ranking.json
```

## Results

### Held-out test result — DeepSeek-V4-Pro, 100-task `test` split

1 trial, `claude-sonnet-4-6` judge. **Methodology:** transient provider failures (5xx / 429 /
stream drops) were re-run, so every remaining 0-score is a genuine model/harness failure, not infra.
Harnesses were found purely on `dev` and never selected on `test`.

| harness | pooled criterion | all-pass |
|---|---|---|
| baseline_vanilla | 63.4% | 0.0% |
| deliverable_landing_gate | 76.9% | 2.0% |
| **matter_audit_allwork** (frontier) | **80.1%** | **5.0%** |

The dev frontier (`matter_audit_allwork`, 83.3% dev pooled / 4.2% all-pass) **generalizes** to the
unseen test split: **+16.7pp pooled over vanilla (63.4% → 80.1%)** and **0% → 5% all-pass**, with no
task-specific hints in the harness — evidence of a transferable harness, not overfitting. The frontier
is a stack of compounding mechanisms (full catalog in `HARNESSES.md`).

0% all-pass for vanilla is expected on this hard, extreme-inclusive set (cf. Harvey: even frontier
models complete <10% end-to-end). The harness addresses two distinct failure axes: (1) **delivery
crashes** — the deliverable never lands in the graded `output/`; (2) **tool-call JSON corruption** —
the provider truncates a tool call and vanilla crashes (the baseline hard-fails 5 tasks outright that
the harness completes via `toolcall_json_repair`).

### Cross-model transfer

The V4-Pro-optimized `deliverable_landing_gate`, run **untouched** on other models (same fair basis):

| model | baseline | + harness | Δ |
|---|---|---|---|
| DeepSeek V4 Pro (tuned on) | 63.4% | 76.9% | **+13.5pp** |
| DeepSeek V4 Flash (same family) | 64.6% | 79.0% | **+14.4pp** |
| Nemotron-3 Ultra 550B (diff family) | 63.8% | 64.2% | **+0.4pp** (flat) |

Same-family transfer is near-complete; cross-family is flat — but the flat Nemotron net hides a
decomposition: the harness's **robustness** (`toolcall_json_repair`) recovers Nemotron's tool-call
crashes (≈10 baseline crashes → ≈1), while the V4-tuned **prompt playbooks hurt its capability** on
tasks it can complete (~−10pp), and the two roughly cancel. **Robustness mechanisms transfer; prompt
playbooks are model-specific.**

### Cross-trial variance (10 dev tasks × 3 trials, temperature 0)

| trial | pooled criterion | all-pass |
|---|---|---|
| t0 | 72.9% | 0/10 |
| t1 | 76.2% | 0/10 |
| t2 | 74.9% | 0/10 |

- **Aggregate pooled criterion pass rate is stable**: mean 74.7%, **std 1.36pp, range 3.3pp** —
  so a single trial is sufficient for the pooled headline on a 100-task split.
- **Per-task variance is large** (mean across-trial range 24pp, max 84pp), but it's driven by
  occasional **catastrophic single-trial blowups**, not smooth noise: 2 of 10 tasks had one trial
  collapse to 0% — one from an **invalid-JSON large `write` tool-call** (provider `400`), one from
  **finishing without writing the deliverable**. Both are specific, harness-fixable failure modes.
- **all-pass is a stable 0** here and is the noisiest metric in general; it benefits most from
  fixing the tail blowups (completion gate, robust file-format writes), which raise the mean *and*
  cut the variance.
- Implication for the meta-harness loop on `dev` (1 trial): a candidate's pooled improvement
  should clear roughly **>3–5pp** to be confidently real, and watch for single-task flips driving
  the delta.

## Fair External Harness Comparisons

```bash
uv run python benchmark_external.py --external-harness goose --subset dev --parallel 3
uv run python benchmark_external.py --external-harness pi --subset dev --parallel 3
uv run python benchmark_external.py --external-harness mini_swe_agent --subset dev --parallel 3
```

External harnesses receive a shared vanilla LAB contract via `external_harness_contract.py`: the same
`documents/` and `output/` workspace shape, exact deliverable filenames, vanilla LAB skill manuals and
skill scripts, task instructions, HF-router endpoint/provider/billing setup, and transient transport
retry policy. They **do not** receive any meta-harness-discovered mechanisms: no tool-call JSON repair,
deliverable landing/reassembly gates, matter audits, loop breakers, finish guards, or work-type prompt
playbooks. Those remain measured as part of the optimized LAB harness only.

External harness model calls are routed through a local OpenAI-compatible HF proxy that forwards
requests unchanged and records usage in each run directory (`hf_router_usage.jsonl`). Future external
runs therefore write `input_tokens`, `output_tokens`, `total_tokens`, and `usage_records` into
`metrics.json`. Older external runs created before the proxy was added may not have token counts.

`benchmark_external.py` runs Goose, Pi, or mini-swe-agent with the same cache/summary layout:
`output/results/<split>/<group>/<model_short>/<task>/t0/` plus
`output/results/<split>/<group>/<model_short>.summary.json`.

Goose is invoked at `~/.local/bin/goose` (where the official installer places it; no env override):
`curl -fsSL https://github.com/block/goose/releases/download/stable/download_cli.sh | CONFIGURE=false bash`.
Pi uses `pi` on PATH by default (override with `PI_BIN`). mini-swe-agent uses `mini` by default (override
with `MINI_SWE_BIN`).

Illustrative result on an earlier 10-task subset (superseded by the current split):
**vanilla LAB 72.7% pooled criterion / 10% all-pass vs Goose 46.9% / 0%**. The domain-specific
LAB harness beats the general agent here; Goose's main failure mode was bailing early without
producing the required deliverable(s).

## Meta-harness optimization

```bash
uv run python meta_harness.py --iterations 5 --eval-subset dev --no-sandbox   # continues prior run
uv run python meta_harness.py --iterations 5 --eval-subset dev --no-sandbox --restart  # fresh start
```

By default a relaunch on the same model+subset **continues** the prior run: it keeps the frontier and
**continues the global iteration count** (persisted in `output/logs/meta/loop_state.json`), so dev result dirs
stay a single contiguous `iterNN-<harness>` sequence. `--restart` archives the existing
frontier/history/candidate results and re-numbers from iteration 1. (A different model/subset requires
`--restart`, to avoid mixing optimizations.)

A Claude **subscription** proposer (no API key) reads run history + trajectories, researches
best practices online, and writes one candidate harness per iteration under `agents/<name>.py`.
To make wins **compound**, each candidate **copies the current frontier harness file and adapts it**
(adds one new mechanism on top), so improvements stack instead of competing. Loop-level safeguards
keep the search honest:

- **Promotion gate (blended score).** Candidates are evaluated on the eval subset with `--trials 3`
  (averages out model noise) and must beat the incumbent by `--min-delta` (1%) on a single blended
  score:

  ```
  score = pooled_criterion_rate  +  allpass_weight · all_pass_rate  −  cost_lambda · tokens/1M
  ```

  - **pooled criterion rate** is the dense, low-variance primary signal.
  - **all-pass rate** (LAB's headline whole-task metric) enters as a weighted *bonus*
    (`--allpass-weight`, default 0.5) rather than a one-sided guardrail, so a harness that reliably
    finishes more whole tasks is rewarded. At 0.5 a lone noisy all-pass run (~1.4pp at trials=3)
    stays under `min_delta`, so one lucky run can't promote alone, but a real pooled nudge + an
    all-pass gain compounds over the bar.
  - **cost** is a deliberately small penalty (`--cost-lambda`, default 0.005 ≈ 0.5pp per 1M tokens)
    so a much pricier harness isn't promoted for a marginal gain, without letting normal token
    variation dominate the gate.

  The incumbent is rescored under the current weights on every comparison, so changing the weights
  can't promote a worse harness at a weight boundary. `scripts/retro_rescore_frontier.py` recomputes
  the frontier across all completed dev evals when the weights change.
- **Leakage audit.** After each proposer session the loop rejects the iteration if it touched the
  held-out `test` split — either `output/results/test/` or any test-split task id (caught even when read
  directly under `vendor/`).
- Candidates customize the loop via `harness_loop.run_loop` (compaction + custom-tool hooks)
  instead of copy-pasting the vendored `run_agent`.

The judge keeps using the Anthropic key (restored after each proposer call).

### Optimization result (DeepSeek-V4-Pro, `dev` subset, trials=3)

The loop climbed the `dev` frontier by stacking general, anti-overfit mechanisms (each copied onto
the previous winner; promotion later became a blended pooled + all-pass − cost score):

| frontier step | mechanism added | dev pooled | all-pass |
|---|---|---|---|
| baseline_vanilla | — (stock LAB) | 63.1% | 0.0% |
| analysis_coverage_playbook | coverage/precision methodology for analyze+review | 69.0% | 0.0% |
| toolcall_json_repair | repair provider-corrupted tool-call JSON | 70.8% | 2.8% |
| drafting_matter_repair | lean drafting playbook for `draft` tasks | 72.8% | 1.4% |
| deliverable_landing_gate | deterministic post-solve deliverable-landing gate | 79.2% | 1.4% |
| matter_fidelity_finish_guard | + finish-hook + runtime matter-fidelity self-check | 80.6% | 0.0% |
| markup_loop_guard | + markup/redline playbook + repetition loop-guard | 82.7% | 2.8% |
| **matter_audit_allwork** | reliable matter audit (best-of-N) on draft+analyze+review | **83.3%** | **4.2%** |

The biggest emergent win — **matter fidelity** (catching long-context wrong-matter/distractor drafts)
— was *not* in the seeded idea list; the search found it. The full candidate catalog, including
rejected and noise-rejected near-misses, is in `HARNESSES.md`.

### Held-out test generalization

The dev frontier (found purely on `dev`) was run on the unseen 100-task `test` split — see the
[Held-out test result](#held-out-test-result--deepseek-v4-pro-100-task-test-split) above:
**`matter_audit_allwork` 80.1% vs vanilla 63.4% pooled (+16.7pp)**, all-pass 0% → 5.0%. The dev gain
transfers to held-out tasks, evidence the search found a transferable harness rather than overfitting.

## Layout

```
../shared/hf_router/       reusable HF router transport helpers (no optimized LAB mechanisms)
adapters/hf_chat.py        thin LAB ModelAdapter over shared HF router transport
caching_judge.py           LAB judge with Anthropic prompt caching (cuts judge cost ~5-8x)
external_harness_contract.py  shared vanilla LAB contract for Goose/Pi/mini-swe-agent
host_sandbox.py            --no-sandbox host execution (LAB Sandbox subclass)
podman_sandbox.py          podman sandbox that never auto-starts the VM (concurrency-safe)
harness_api.py             candidate-harness interface (BaseHarness)
harness_loop.py            reusable agent loop (compaction + custom-tool hooks) for candidates
agents/                    baseline_vanilla + meta-harness candidates + external harness runners
run_task.py                single task: run + score
benchmark.py               parallel sweep over a split subset (vanilla/candidate harnesses)
benchmark_external.py      parallel sweep over Goose/Pi/mini-swe-agent
meta_harness.py            optimization loop (subscription proposer -> candidate -> eval -> frontier)
splits/                    build_profile.py, build_split.py, frozen lab_split.json + README
vendor/harvey-labs/        pinned upstream benchmark (gitignored)
```

See `ideas.md` for the harness backlog and deferred items (CourtListener MCP, more comparison harnesses, podman-on-macOS).
