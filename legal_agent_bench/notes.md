# Blog notes — meta-harness on Harvey's Legal Agent Benchmark (LAB)

Raw material for a write-up. Captures the non-obvious findings, gotchas, and design
decisions. Headline result: an automated harness search lifted **DeepSeek-V4-Pro from
63.4% → 80.1% pooled criterion on the held-out test set (+16.7pp), and 0% → 5.0% all-pass**,
with the harness (`matter_audit_allwork`) found purely on a 24-task `dev` split (dev: 63.1% →
83.3% pooled / 4.2% all-pass). Numbers are on a fair basis: transient provider failures were
re-run, so every remaining 0-score is a genuine model/harness failure, not infra.

---

## 1. The biggest lever is plumbing, not prompting

LAB's judge only loads files at the **top level of `output/`** under the **exact requested
filename**. Open models routinely do the legal work correctly but then **misplace, misname,
chunk, or never emit** the deliverable — so a perfectly good analysis scores ~0.

- The single most valuable mechanism family was **deterministic, zero-model-token
  post-solve "landing gates"** that move the right artifact to the right place/name
  (`deliverable_landing_gate` and `superset`/`multi`/`reassembly` variants,
  `deliverable_finish_guard`, `output_completion_gate`).
- **5 of the top 6 harnesses are harness *code*, not prompt edits.** The lesson: for weak
  agents, a lot of "capability" is actually I/O discipline the scaffold can guarantee.
- Harvey's own "harness engineering" write-up independently found the same: "stop hooks
  that validate deliverables before a run ends."

## 2. The optimizer discovered a failure mode we hadn't

We seeded ideas (completion gates, revise-after-check, compaction, playbooks). The
*single best emergent mechanism* — **matter fidelity** — was **not** on our list. On
long-context tasks the model drafts about a bundled **distractor** matter (e.g. a Title VII
employment complaint that's just sitting in the data room) instead of the assigned breach-of-
contract matter. A runtime self-check that detects the wrong-matter draft and forces a
redraft became the frontier (`matter_audit_allwork`). Good demonstration that automated
search finds things human priors miss.

## 3. Compounding by copy-and-adapt > clever objectives

Each candidate **copies the current frontier file and adds ONE mechanism**, so wins stack
instead of competing. Two payoffs:

- **"Orphan" mechanisms that look like noise solo become decisive when stacked.** The
  matter-fidelity check scored *below* the frontier on its own (rejected), but compounding
  it onto the frontier produced a real jump. The proposer is explicitly told to revisit
  "evaluated-but-not-promoted" candidates and stack them.
- **Robustness to a bad promotion** (see §4): even when a spurious harness got promoted,
  the next candidate copied it and kept the mechanism, so nothing was lost.

## 4. A subtle promotion bug: the cost-λ boundary (great cautionary tale)

`deliverable_finish_guard` got promoted even though it was **worse on every axis** than the
`deliverable_landing_gate` before it (pooled 78.7% vs 79.2%, all-pass 0% vs 1.4%, *more*
tokens). Why?

The gate promotes on a **cost-adjusted** score `pooled − λ·tokens/1M`. The incumbent's
adjusted score was **stored** from a prior run computed at `λ=0.02`; the challenger was
scored at the new `λ=0.01`. Apples-to-oranges:

- incumbent (stored @0.02) = 0.7545 · challenger (@0.01) = 0.7672 → +1.3% → **promoted**
- recompute *both* at 0.01: incumbent 0.7733 > challenger 0.7672 → **would be rejected**

Fix: always **recompute the incumbent under the current weights** instead of trusting the
stored value. Lessons: (a) never compare scores computed under different hyperparameters;
(b) persisted derived metrics go stale when the formula changes; (c) copy-and-adapt made it
self-healing — the mechanism still compounded into the frontier (verified the finish-hook is
still wired in `matter_audit_allwork`).

## 5. Designing the promotion gate around a noisy headline metric

LAB's headline is **all-pass** (whole-task success), but on 24 dev tasks × 3 trials it's
brutally sparse: a "+1.4pp all-pass improvement" is literally **one rollout out of ~72**
flipping. Chasing it directly = chasing noise.

- We optimize the **dense pooled criterion rate** as the primary signal and fold all-pass in
  as a **weighted bonus**: `score = pooled + 0.5·all_pass − 0.005·tokens/1M`.
- Why `0.5`: at trials=3 a single all-pass run (~1.4pp) must move the score **less than**
  `min_delta` (1%), so one lucky run can't promote on its own — but a real pooled gain *plus*
  an all-pass gain compounds over the bar.
- Cost is a **light** penalty (~0.5pp per 1M tokens) — enough to stop a much pricier harness
  winning on a marginal gain, not enough for normal token variation to dominate.
- Honest moment: the user's intuition "this higher-all-pass run should *for sure* promote"
  was, on inspection, a +1-run (noise-adjacent) signal — a good example of why you quantify
  before trusting a headline metric on a small set.

## 6. Cross-model transfer: robustness transfers, prompts don't

Took the harness optimized on **DeepSeek-V4-Pro** and ran it untouched on other models
(held-out test, 100 tasks, fair basis — infra re-run):

| model | baseline | + harness | Δ |
|---|---|---|---|
| DeepSeek V4 Pro (tuned on) | 63.4% | 76.9% | **+13.5pp** |
| DeepSeek V4 Flash (same family) | 64.6% | 79.0% | **+14.4pp** |
| Nemotron-3 Ultra 550B (diff family) | 63.8% | 64.2% | **+0.4pp** (flat) |

- **Same-family transfer is near-complete**; **cross-family is flat** — and the flat Nemotron
  net hides a **decomposition** worth its own paragraph: the harness's *robustness*
  (`toolcall_json_repair`) recovers Nemotron's tool-call/template crashes (≈10 baseline crashes
  → ≈1), while the V4-tuned *prompt playbooks* hurt its capability on tasks it can complete
  (~−10pp on the clean/completed-only basis), and the two roughly cancel. So **robustness
  mechanisms transfer across families; prompt playbooks are model-specific** — now backed by a
  crash-count decomposition, not just a net number.
- Decomposition: **robustness/code mechanisms transfer** (e.g. `toolcall_json_repair`, which
  repairs provider-corrupted tool-call JSON, eliminated Nemotron's turn-0 crashes too), while
  **prompt playbooks are model-specific** and can even hurt a different family.
- Practical implication: the meta-harness produces a **model-specific optimum**; a general,
  transferable harness is the robustness subset.

## 7. Provider reliability is a first-class research variable

Running open models via HF Inference Providers, infra flakiness repeatedly masqueraded as
model failure:

- **Stream drops / `RemoteProtocolError` / rate limits** are common on long (minutes-long,
  ~1–2M token) agent rollouts. We added **automatic runtime provider failover** (rotate to
  the next provider after repeated errors) and per-provider retries.
- **Nemotron** initially scored ~1/100 because the adapter didn't retry a bare
  `openai.APIError` (500) at turn 0 — a one-line fix turned a "model can't do legal work"
  conclusion into a real measurement.
- **GLM-5.2 was effectively *unevaluable*** via HF: only 2 providers, both with frequent
  stream drops, **~50% of hard tasks re-failed on retry**. You can't run a meta-harness loop
  (which needs stable, repeatable evals) on a model you can't reliably sample. Lesson:
  *evaluability* is a prerequisite, not a given.

## 8. FP8 nuance worth a sidebar

The scary GLM-FP8 degradation numbers floating around (AIME 95.3→76.7, GPQA 86.2→71.2) are
from **uncalibrated FP8 KV-cache** (a serving knob defaulting to scale 1.0), **not** the FP8
*weight* checkpoint (typically ~1–2 pts). And on a hosted router you don't control the KV-cache
dtype — so for a long-context agentic benchmark, prefer full precision for a clean measurement,
or you risk attributing a serving artifact to the model.

## 9. Running an LLM as the optimizer: the operational reality

The proposer is **Claude (subscription, not API key)** running one ~1–3h session per
iteration. Most of the engineering was making this robust:

- **Auto-resume** on session-limit (wait for reset), timeout, and transient Anthropic 5xx —
  a long iteration shouldn't be lost to the Team-plan quota. (The session limit was the real
  throughput bottleneck.)
- **Stop** cleanly (don't burn the iteration budget) on an unrecoverable **auth failure**
  (expired OAuth) — we lost 3 iterations to silent 401s before adding this.
- **Process-group kill** so a timed-out proposer doesn't leave orphaned rollout subprocesses.
- Leakage audit: reject any iteration where the proposer touched the held-out test split.

## 10. The plateau, and what the meta-harness does *not* do

The top six candidates cluster in a tight **0.83–0.84 blended** band — the matter-audit +
deliverable-landing family converged to a **local ceiling ~83% pooled** for this dev set.
What the optimizer reliably finds: I/O discipline, crash robustness, targeted failure-mode
fixes. What it doesn't crack: **deep substantive coverage** (e.g. the tax §382 task misses
~30/107 criteria *every* trial on quantitative/citation depth) — that looks model-capability-
bound, not harness-fixable, and second passes get cost-killed.

---

## Operational gotchas (good "lessons from the trenches" material)
- **Per-model summary clobbering**: results summary was keyed by group only, so each model
  overwrote the last. Fix: `results/<split>/<group>/<model_short>.summary.json`.
- **Stale `run_id` after a path migration**: when we moved run dirs into `model_short/`
  subtrees, the `run_id` *inside* each `scores.json` wasn't rewritten — and a later file
  rewrite corrupted mtimes too. To reconstruct chronological order we had to use the
  **internal `completed_at`** field, not file mtimes. Lesson: derive history from data the
  pipeline wrote at the time, not filesystem metadata.
- **Scratch hygiene**: the proposer generates dozens of throwaway analysis/validation scripts
  and ad-hoc eval groups (`results/custom/`); isolating them (gitignored `proposer-scripts/`)
  keeps the repo legible.

## Candidate numbers worth quoting (dev, trials=3, blended gate)
- baseline_vanilla 63.1% → frontier `matter_audit_allwork` 83.3% / 4.2% all-pass.
- Promoted lineage: analysis_coverage_playbook (69.0) → drafting_matter_repair (72.8) →
  deliverable_landing_gate (79.2) → deliverable_finish_guard (78.7, the λ artifact) →
  matter_fidelity_finish_guard (80.6) → markup_loop_guard (82.7) → matter_audit_allwork (83.3).
- `toolcall_json_repair`: the standout *transferable* mechanism (helped Nemotron too).

---

# The development story

The throughline: when this phase started, the meta-harness *worked* but couldn't be
*trusted* — it lost iterations to crashes, occasionally promoted the wrong harness, measured
models unfairly, and left a record no one could read. Almost all the work was turning a
working prototype into a trustworthy scientific instrument. **Most of the work was trust, not
search.**

## Act 1 — Making the optimizer survive its own runtime
The Claude proposer kept dying mid-iteration (Team-plan session limits, 3h timeouts), taking
the whole iteration with it. We hardened the loop the way you'd harden any long-running job:

- **Auto-resume**: classify *why* a session ended and resume the same session when
  recoverable — wait out a session-limit reset (parsed from the message), resume promptly on
  timeout. Also **consume a pre-existing `pending_eval.json`** so a manually-salvaged candidate
  isn't discarded. (A latent argparse `%`-in-help crash got fixed here too.)
- Each new failure became a rule: **stop cleanly on expired-OAuth 401s** (auto-resume can't fix
  a manual re-login — we'd burned 3 iterations on silent 401s); **resume on transient Anthropic
  5xx** (a good 10-min session died on a mid-turn 500, exit 0, no candidate — it had slipped
  past resume); **process-group kill** so a timed-out proposer leaves no orphaned rollouts.

Meta-point: an LLM-as-optimizer needs the same operational hardening as any distributed job —
retries, idempotent resume, clean failure. That was most of the engineering.

## Act 2 — Fixing the scientific instrument: the promotion gate
- **The cost-λ boundary bug.** `deliverable_finish_guard` had been promoted despite being worse
  on every axis than the `deliverable_landing_gate` before it. Cause: the gate compared the
  challenger's fresh cost-adjusted score to the incumbent's **stored** score, computed under a
  *different* `cost_lambda` (0.02 vs 0.01) in an earlier run. Fix: **always recompute the
  incumbent under current weights.** Lesson: never compare metrics computed under different
  hyperparameters; persisted derived numbers go stale when the formula changes.
- **The blended-gate redesign.** A candidate with *higher* all-pass kept just missing promotion
  because all-pass was only a one-sided downside guardrail. We debated a weighted blend vs a
  Pareto/OR rule. The honest twist: the "higher all-pass" was **one extra all-passing run out of
  ~72** — noise on a 24×3 set. So the gate had to reward all-pass *without chasing noise*. We
  landed on `score = pooled + 0.5·all_pass − 0.005·tokens/1M`: the 0.5 weight makes a lone
  all-pass run unable to clear `min_delta` alone, but a real pooled gain + an all-pass gain
  compounds over it. Dropped the redundant guardrail, lightened the cost term to a gentle nudge,
  then **retro-rescored** all history under the new gate (correctly elevating
  `matter_audit_allwork`). Lesson: the objective function *is* the product.

## Act 3 — Trusting the numbers: transfer and provider reliability
- **Cross-model transfer**: same-family transfers (V4 Flash +14.4pp, vs +13.5pp for the tuned
  model's landing_gate / +16.7pp at the full frontier), cross-family is flat (Nemotron +0.4pp —
  robustness recovers its crashes but the prompts hurt its capability ~−10pp, cancelling).
  Robustness/code mechanisms transfer; prompt playbooks are model-specific.
- **Provider reliability as a first-class variable.** Infra flakiness repeatedly masqueraded as
  model failure: Nemotron first scored ~1/100 until a one-line retry fix; we added automatic
  runtime provider failover; **GLM-5.2 was effectively unevaluable** (2 flaky providers, ~50% of
  hard tasks re-failing). Decision: *evaluability is a prerequisite* — don't optimize on a model
  you can't reliably sample. Also untangled the FP8 nuance (weight-FP8 fine; uncalibrated FP8
  KV-cache is the scary degradation, and a hosted router hides which you get).

## Act 4 — Making the artifact legible and reproducible
- **Per-model summaries**: `<group>.summary.json` was clobbered across models; fixed to
  `results/<split>/<group>/<model_short>.summary.json` + a regen tool.
- **Data-history hygiene**: an earlier migration moved run dirs into `model_short/` without
  rewriting the internal `run_id`, and later rewrites corrupted file mtimes — so reconstructing a
  linear dev history had to order by the internal `completed_at`, not mtimes (caught a wrong
  ordering and redid it), then migrate run_ids to match paths.
- **Continuous iteration numbering + `--restart`**: the counter reset each run (`iter1` appeared
  5×). Now a relaunch on the same model+subset continues a persisted global counter (contiguous
  `iterNN-` dirs); `--restart` archives and resets; a model/subset mismatch requires `--restart`.
- **Scratch isolation & docs**: the 72 `_*.py` scripts were the *proposer's* throwaways and
  `results/custom/` its ad-hoc A/B output — isolated into a gitignored `proposer-scripts/` (and
  told the proposer to write there). Consolidated `FUTURE_WORK.md` into `ideas.md`, wrote
  `HARNESSES.md`, fixed a stale README.

## Through-lines for the write-up
1. **Most of the work was trust, not search** — runtime survivability, a correct gate, fair
   measurement, a legible record.
2. **Copy-and-adapt compounding is forgiving** — even the one spurious promotion didn't cost us;
   the `finish_guard` mechanism still compounds into the frontier (verified in code).
3. **The optimizer out-found us** — its best mechanism (matter fidelity) wasn't on our idea list.
4. **It has a ceiling** — ~83% plateau; what it can't crack (deep substantive coverage, e.g. tax
   §382 missing ~30/107 criteria every trial) looks model-bound, not harness-fixable.
