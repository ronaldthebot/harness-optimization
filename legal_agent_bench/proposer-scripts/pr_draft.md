# PR draft: `sizegated_compaction` — live-size-gated BRIDGE compaction on the frontier

*Draft only. Ak reviews and sends; this file is not an opened PR.*

## Summary

Adds `agents/sizegated_compaction.py`: a copy-lineage candidate inheriting the
current frontier (`matter_audit_allwork`) plus exactly one mechanism — context
compaction that is **dormant unless live context pressure is real**, fires at
document boundaries, and replaces raw read history with a cumulative BRIDGE
memo. Strictly additive; all frontier behavior is reused.

Mechanism (authoritative spec in the lineage docstring):

- `usable = model_ctx − reserve`, `reserve = max(15K, 1.5 × expected deliverable)`.
- Soft fire: fill ≥ 0.40 **and** a document just finished processing. Hard
  fire: fill ≥ 0.75 or imminent overflow. Below the floor: structural no-op.
- Cap: 4 compactions. At the cap with full ledgered coverage → draft-now
  directive; with incomplete coverage → fail fast. Never a fifth.
- `model_ctx` provenance: `LAB_MODEL_CTX` env → measured serving window
  (`proposer-scripts/measured_ctx.json`) → hard error. Model-card numbers are
  never trusted (measured Together window: 483,109 vs 1M card; measured direct
  DeepSeek window: ≥525,009).
- BRIDGE contents: task restatement; fact ledger with source pins;
  per-document findings; provisional conclusions; open questions with
  **mandatory retirement** (a carried question is never an instruction to keep
  reading); authoritative FILES READ (do-not-reread) and FILES REMAINING lists.
- Per-turn sidecar (`transcript.ctx.jsonl`): estimated vs router-reported
  context, fill, firings. Estimator reconciled to ≤5% typical error (median
  0.95% on the fire-proof run).

## Why: two complementary failure findings

1. **When to compact.** Always-on compaction previously regressed −24pts on
   3–7-doc matters: compacting a matter that fits in context is pure loss.
   Hence the live-fill gate — never upfront matter size — and dormancy below
   the floor.
2. **What the memo must contain.** An earlier external system died at 9
   compactions (turn 196/200, zero artifact) because its memos carried open
   questions forward as instructions to keep reading. Hence the files-read
   ledger, files-remaining list, and mandatory question retirement.

## Evidence

### XL fire-proof (rail-clean): `tax/draft-cross-border-acquisition-tax-memo`

578K-token corpus (22 docx, 3 deliverables), outside both eval splits. Serving:
DeepSeek-V4-Pro via Together (measured 483K window). Evidence:
`evidence/p4_{frontier,candidate}_metrics.json`, `evidence/p4_candidate_ctx_sidecar.jsonl`.

|                       | frontier (stock) | candidate |
|-----------------------|------------------|-----------|
| finished / overflow   | yes / no         | yes / no  |
| turns                 | 37               | 30        |
| input tokens          | 8.72M            | **6.59M (−24%)** |
| compactions           | —                | 1 (soft, doc boundary, fill 0.4501) |
| reread attempts       | —                | 0         |
| docs read             | 18/22            | 18/22 (different skips) |
| deliverable landing   | expected set + chunk debris | **exact expected set, clean** |

Finding that reframes the mechanism's value: on current serving the stock
loop's XL failure mode is **not** a crash — it silently under-covers and
overspends (~15× corpus via full-history resends). The candidate buys token
headroom, reread immunity, and clean landings; it does not (below the cap)
force fuller coverage. Framed exactly that way.

Supplementary (provenance-caveated): a separate session ran the 1.58M-token
held-out-test matter — stock finished only 6/10 docs at 11.5M input tokens
with rereads; candidate: 7/10 docs, 1.9M tokens (−83%), 1 compaction, 10
reread attempts blocked, valid docx. Kept as supplementary evidence only
because the task is in the held-out split.

### Regression check at matched serving (mini8, direct DeepSeek)

8 dev tasks stratified by corpus size (23.8K–132.9K) × 2 trials × both
harnesses, `deepseek-v4-pro` direct, `LAB_MODEL_CTX=525009`, judge
`claude-sonnet-4-6`, back-to-back serving windows. Evidence:
`evidence/mini8_{sizegated,frontier}_summary.json`.

|            | candidate | incumbent |
|------------|-----------|-----------|
| pooled     | 88.7%     | 88.5%     |
| macro      | 86.6%     | 86.9%     |
| all-pass   | 0.0%      | 0.0%      |
| mean tokens| 1.67M     | 1.62M     |
| blended    | **0.8782**| 0.8767    |

Delta +0.0016 — parity within noise, with **0 compaction fires in 16 runs**
(the 525K window puts the soft floor at ~204K; no mini8 run reached it).
Dormancy is the designed dev behavior: the mechanism costs nothing where it
isn't needed. One natural experiment from the earlier Together dev sweep:
the single dev fire (antitrust, fill 0.4981) produced that task family's best
trial (59/60) — the historical small-matter regression did not reproduce
under the live-fill gate.

### Honest protocol notes

- **This is not the official dev-24 × trials-3 promotion gate.** The owner
  descoped to mini8 × 2 after a provider migration mid-evaluation; the +1%
  blended gate is therefore not claimed. The promotion argument rests on the
  XL evidence plus zero dev regression at matched serving.
- **Provider migration.** All HF-router inference was discontinued by owner
  directive mid-project. Together-era artifacts (P4 fire-proof; a dev-24 ×3
  candidate sweep, `evidence/together_dev24_sizegated_summary.json`, pooled
  78.2% blended 0.7835 after storm repair) are reported with provenance labels
  and never compared across lanes: same-day measurements showed ~5pp
  provider-level shifts on identical harnesses (author's published 63.1%
  vanilla / 83.3% frontier vs same-pin local 57.6% / 78.2%), 5× the gate.
- **Storm repair.** 19/72 Together candidate units died in an evening
  rate-limit storm (15 in one hour; several refused before turn 1) and were
  re-run once in a calm window (quarantine manifest:
  `evidence/storm_quarantined_run_ids.json`). House precedent: the HARNESSES.md
  held-out comparison used a "fair basis — transient provider failures re-run".
- The direct-lane runs depend on the repo's OpenAI-compatible adapter work
  (`adapters/openai_compat.py`, separate in-flight change by the owner's other
  session); this PR does not include that plumbing.

## Files

- `agents/sizegated_compaction.py` — the candidate (lineage docstring inside).
- `proposer-scripts/compaction_eval_notes.md` — full evaluation log.
- `proposer-scripts/measure_v4_context.py`, `measured_ctx.json` — serving-window
  probe and result.
- `proposer-scripts/build_pressure_table.py`, `pressure_table.json` — dev
  pressure analysis.
- `proposer-scripts/evidence/` — compact evidence set cited above.
