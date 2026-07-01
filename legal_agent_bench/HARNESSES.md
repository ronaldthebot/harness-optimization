# Harness catalog — meta-harness optimization (Harvey LAB, DeepSeek-V4-Pro)

Every candidate harness the meta-harness proposer produced across **all** optimization runs,
evaluated on the 24-task `dev` split (trials=3). Each candidate **copies the current frontier
file and adds one mechanism**, so wins compound. Promotion is by the **blended gate**:

```
score = pooled_criterion_rate + 0.5 * all_pass_rate - 0.005 * tokens/1M
```

`dev pooled` = pooled criterion pass rate; `all-pass` = whole-task success rate (LAB headline);
`blended` = the gate score above; `tokens` = mean total tokens/run.

## Frontier lineage (promoted, in order)

The frontier climbed by stacking these mechanisms (each copied onto the previous winner):

| # | harness | mechanism added | type | dev pooled | all-pass |
|---|---------|-----------------|------|-----------:|---------:|
| 0 | baseline_vanilla | stock LAB harness | baseline | 63.1% | 0.0% |
| 1 | analysis_coverage_playbook | coverage/precision/issue-lens prompt for analyze+review tasks | prompt | 69.0% | 0.0% |
| 2 | drafting_matter_repair | lean `draft` playbook: matter-grounding + record-fidelity + output-first | prompt | 72.8% | 1.4% |
| 3 | deliverable_landing_gate | deterministic post-solve gate: land each deliverable at top level of `output/` | code | 79.2% | 1.4% |
| 4 | deliverable_finish_guard | finish-hook: refuse to end a run with an empty `output/` | code | 78.7% | 0.0% |
| 5 | matter_fidelity_finish_guard | + runtime matter-fidelity self-check (compounds the orphaned matter check) | code | 80.6% | 0.0% |
| 6 | markup_loop_guard | consolidate markup playbook + repetition loop-guard onto the stalled frontier | mixed | 82.7% | 2.8% |
| 7 | **matter_audit_allwork** | **matter audit (reliable best-of-N vote) extended from draft-only to analyze/review** | code | **83.3%** | **4.2%** |

**Net: +20.2pp pooled over vanilla (63.1% -> 83.3%), all-pass 0% -> 4.2% on dev.** Pooled isn't
strictly monotonic across the lineage (step 4) because the gate optimizes the blended/cost-adjusted
score, not raw pooled.

**Held-out test (100 tasks, fair basis — transient provider failures re-run):** the frontier
generalizes — vanilla **63.4% -> 80.1%** pooled (**+16.7pp**), all-pass **0% -> 5.0%**. (`deliverable_landing_gate`
midway: 76.9% / 2.0%.) See the README for the cross-model transfer table.

> `toolcall_json_repair` (repair provider-corrupted tool-call JSON) was **manually promoted** during
> an early run and its crash-robustness folded into the frontier file lineage, so it isn't a separate
> numbered step above.

## External baseline harness comparison (held-out `test`, DeepSeek-V4-Pro)

After optimizing the LAB-native harness, we compared against three general-purpose open-source
agent harnesses under a shared **vanilla LAB contract**: the same held-out tasks, same source
documents, same exact deliverable filenames, same LAB file-format skill manuals/scripts, same HF
router model, and the same Sonnet 4.6 judge. The external harnesses did **not** receive any
meta-harness-discovered mechanisms (no JSON repair, no deliverable landing gates, no matter audit,
no loop breakers, no work-type playbooks).

| harness | pooled | macro | all-pass | mean tokens | timeout runs | expected file type produced | notes |
|---|---:|---:|---:|---:|---:|---:|---|
| **matter_audit_allwork** (optimized LAB) | **80.1%** | **80.2%** | **5.0%** | 2.19M | n/a | n/a | final meta-harness frontier |
| baseline_vanilla (stock LAB) | 63.4% | 65.0% | 0.0% | 1.76M | n/a | n/a | stock LAB loop/tools/skills |
| Pi | 45.4% | 45.5% | 0.0% | n/a | 25/100 | 75/100 | best general harness, but far below vanilla LAB |
| Goose | 23.2% | 22.6% | 0.0% | n/a | 73/100 | 26/100 | frequent timeout/delivery failures |
| mini-swe-agent | 3.5% | 3.1% | 0.0% | 2.47M | 13/100 | 7/100 | bash-only SWE scaffold is a poor LAB fit |

Interpretation:

- **General software-agent scaffolds do not replace a domain harness.** Even with the same LAB
  workspace contract and skill manuals, all three external harnesses underperform the stock LAB
  harness. Pi is the strongest external baseline but is still **18.0pp pooled below vanilla** and
  **34.6pp below the optimized frontier**.
- **Delivery dominates the gap.** Pi produced an expected deliverable file type on 75/100 tasks
  and scored 56.8% on those, but only 11.6% on the 25 tasks where it did not. Goose and
  mini-swe-agent produced expected file types far less often (26/100 and 7/100 respectively).
- **Timeouts are fair harness outcomes, not infra exclusions.** The sweeps kept timeout failures
  scoreable and cached. Timeouts were common for Goose (73/100) and Pi (25/100), and less common
  but still damaging for mini-swe-agent (13/100).
- **Token accounting is uneven for old external runs.** Pi and Goose were launched before the
  local HF-router usage proxy was added, so their token counts are unavailable. The proxy was active
  for mini-swe-agent, giving a mean of 2.47M tokens/run. Future external-harness runs will record
  usage in `hf_router_usage.jsonl` and summarize it into `metrics.json`.
- **The smoke tasks were not representative.** Pi looked excellent on two bring-up examples
  (86.7% and 87.5%), but fell to 45.4% over the full held-out set. Report full-split numbers, not
  smoke-task impressions.

## Full candidate catalog (all runs, ranked by blended score)

| blended | dev pooled | all-pass | tokens | type | status | harness | mechanism |
|--------:|-----------:|---------:|-------:|------|--------|---------|-----------|
| 0.8431 | 83.3% | 4.2% | 2.14M | code | **frontier** | matter_audit_allwork | matter audit (best-of-N vote) on draft+analyze+review |
| 0.8402 | 82.3% | 5.6% | 2.03M | code | explored | multi_deliverable_landing_gate | landing gate hoists a misplaced deliverable in multi-deliverable tasks |
| 0.8373 | 83.4% | 2.8% | 2.09M | code | explored | deliverable_superset_gate | land the fuller *superset* of a multi-file deliverable |
| 0.8322 | 83.5% | 1.4% | 2.04M | code | explored | deliverable_reassembly_gate | reassemble a chunked-write-clobbered deliverable from write history |
| 0.8313 | 82.3% | 4.2% | 2.50M | code | explored | matter_audit_quorum | reliable matter audit via JSON-only majority vote (draft-only) |
| 0.8305 | 82.7% | 2.8% | 2.15M | mixed | frontier | markup_loop_guard | markup/redline playbook + repetition loop-guard |
| 0.8008 | 79.8% | 2.8% | 2.25M | prompt | explored | markup_review_playbook | redline/markup deliverable-structure prompt for review tasks |
| 0.7962 | 80.6% | 0.0% | 1.94M | code | frontier | matter_fidelity_finish_guard | matter-fidelity self-check + finish guard |
| 0.7896 | 79.2% | 1.4% | 1.88M | code | frontier | deliverable_landing_gate | land deliverables at top level of `output/` (judge load path) |
| 0.7771 | 78.7% | 0.0% | 1.98M | code | frontier | deliverable_finish_guard | finish-hook against empty `output/` |
| 0.7706 | 77.4% | 1.4% | 2.05M | code | explored | matter_fidelity_loop_breaker | matter-fidelity + investigation doom-loop breaker |
| 0.7576 | 76.7% | 0.0% | 1.91M | code | explored | matter_fidelity_review | draft-only runtime matter-fidelity self-check |
| 0.7535 | 75.5% | 1.4% | 1.67M | code | explored | landing_gate_loop_breaker | landing gate + repetition circuit-breaker |
| 0.7235 | 72.5% | 1.4% | 1.69M | code | explored | loop_circuit_breaker | detect repeated identical tool call, inject corrective |
| 0.7232 | 72.8% | 1.4% | 2.30M | prompt | frontier | drafting_matter_repair | lean `draft` playbook (matter-grounding + record-fidelity) |
| 0.7122 | 70.8% | 2.8% | 1.90M | code | promoted* | toolcall_json_repair | repair provider-corrupted/truncated tool-call JSON in-loop |
| 0.7031 | 70.5% | 1.4% | 1.71M | code | explored | delivery_assurance_gate | zero-token post-solve deliverable-assurance gate |
| 0.6807 | 69.0% | 0.0% | 1.76M | prompt | frontier | analysis_coverage_playbook | coverage/precision/issue-lens prompt for analyze+review |
| 0.6753 | 67.8% | 1.4% | 1.83M | prompt | explored | drafting_matter_playbook | lean drafting prompt for `draft` work type |
| 0.6482 | 66.1% | 0.0% | 2.46M | code | manual | self_review_revise | runtime self-review / verify-and-revise of first draft |
| 0.6238 | 63.1% | 0.0% | 1.42M | baseline | frontier | baseline_vanilla | stock LAB harness |
| 0.6125 | 61.9% | 0.0% | 1.38M | code | explored | output_completion_gate | stop-hook nudging final write + copy misplaced deliverable |
| 0.5540 | 57.2% | 0.0% | 3.52M | prompt | manual | issue_spotting_playbook | analytical-rigor/issue-spotting prompt (heavy; later distilled) |

`*` manually promoted during an early run; mechanism carried into the frontier lineage.
`manual` = run outside the loop (proposer didn't generate it as a loop iteration).

## Mechanism families

- **Deliverable landing / delivery (code).** The single biggest lever. The LAB judge only loads files
  at the top level of `output/` under the exact requested name; the model often does the legal work
  but leaves the deliverable misplaced, misnamed, chunked, or in `workspace/`. Deterministic
  post-solve gates that *land* the right file convert 0-score crashes into scored work
  (`deliverable_landing_gate` and its `superset`/`multi`/`reassembly` variants, `delivery_assurance_gate`,
  `output_completion_gate`, `deliverable_finish_guard`).
- **Matter fidelity (code).** On long-context tasks the model drafts about a bundled *distractor*
  matter instead of the assigned one. A runtime self-check/audit that detects the mismatch and forces
  a redraft fixes a reliable wrong-matter collapse — strongest once made reliable with a JSON-only
  best-of-N vote (`matter_audit_quorum` -> `matter_audit_allwork`, the final frontier).
- **Loop robustness (code).** Repair provider-corrupted tool-call JSON (`toolcall_json_repair`) and
  break repetition doom-loops (`loop_circuit_breaker`, `*_loop_breaker`). `toolcall_json_repair` is the
  most model-transferable mechanism (it fixed crashes for Nemotron too).
- **Prompt playbooks (prompt).** Work-type-specific methodology appended to the system prompt
  (coverage for analyze/review, matter-grounding for draft, redline structure for markup). These
  delivered the early gains but plateaued; the largest later gains came from code mechanisms.

## Takeaways

- **Code mechanisms dominate the top of the board.** 5 of the top 6 are deterministic harness-code
  gates/audits, not prompt edits — and they transfer across models better (see README cross-model table).
- **Compounding orphans matters.** Several mechanisms (matter-fidelity check, loop-breaker) scored as
  noise solo but were genuinely additive once stacked — `matter_audit_allwork` is the matter check made
  reliable and broadened, sitting at the top.
- **Clear plateau ~83% pooled.** The top six candidates sit in a tight 0.8305-0.8431 blended band; the
  matter-audit + deliverable-landing family has converged to a local ceiling for this dev set.
