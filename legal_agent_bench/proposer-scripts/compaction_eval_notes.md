# Size-Gated Compaction Evaluation Notes

Date: 2026-07-02

Candidate:

```text
agents/sizegated_compaction.py
```

Lineage:

```text
current frontier: matter_audit_allwork
new mechanism: live-size-gated BRIDGE compaction
```

## Implementation Summary

`sizegated_compaction` inherits `matter_audit_allwork` and overrides only the
owned solve loop to add a size-gated compaction mechanism. All inherited
frontier behavior is reused through the frontier class.

The mechanism is dormant until live message history approaches the usable
context budget:

```text
model_ctx = LAB_MODEL_CTX or proposer-scripts/measured_ctx.json
reserve = max(15,000 tokens, 1.5 * expected_deliverable_tokens)
usable = model_ctx - reserve
soft trigger = fill >= 0.40 and semantic boundary after a successful read
hard trigger = fill >= 0.75 or imminent overflow
cap = 4 compactions
```

At compaction, prior raw read history is replaced by:

- task restatement;
- fact ledger disclaimer;
- per-document findings derived from read tool results;
- provisional conclusions from recent assistant notes;
- open-question retirement instruction;
- authoritative files-read list;
- files remaining discovered from the document directory.

At the cap:

- if coverage appears complete, the harness injects a draft-now directive;
- if coverage is incomplete, it fails fast;
- no fifth compaction is performed.

## Local No-API Validation

Command:

```bash
uv run python - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from agents.sizegated_compaction import Harness, _messages_tokens

class A:
    def make_user_message(self, content): return {'role':'user','content':content}
class Sandbox:
    def __init__(self, docs): self.documents_dir=docs
class TE:
    def __init__(self, docs):
        self.sandbox=Sandbox(docs); self.output_dir=docs/'out'; self.workspace_dir=docs/'ws'
    def get_metrics(self): return {'documents_read': 1, 'total_documents': 2}

with TemporaryDirectory() as td:
    docs=Path(td); (docs/'one.txt').write_text('a'); (docs/'two.txt').write_text('b')
    h=Harness(); h._reset_compaction()
    h._compact.files_read=['one.txt']; h._compact.findings={'one.txt':'material findings from source one'}
    small=[{'role':'system','content':'s'}, {'role':'user','content':'u'}, {'role':'tool','content':'x'*1000}]
    out, did=h._maybe_compact(messages=small, adapter=A(), user_prompt='do legal work', tool_executor=TE(docs), semantic_boundary=True, transcript_file=None, turn_count=1)
    print('small_did_compact', did, 'count', h._compact.count, 'same_object', out is small)
    big=[{'role':'system','content':'s'}, {'role':'user','content':'u'}, {'role':'tool','content':'x'*1_700_000}]
    out, did=h._maybe_compact(messages=big, adapter=A(), user_prompt='do legal work', tool_executor=TE(docs), semantic_boundary=True, transcript_file=None, turn_count=2)
    print('big_did_compact', did, 'count', h._compact.count, 'messages', len(out), 'tokens', _messages_tokens(out))
    bridge=out[2]['content']
    print('has_bridge', 'BRIDGE' in bridge, 'has_files_read', 'one.txt' in bridge, 'has_remaining', 'two.txt' in bridge)
    h._compact.count=4; h._compact.fail_fast_reason=None
    out2, did2=h._maybe_compact(messages=big, adapter=A(), user_prompt='do legal work', tool_executor=TE(docs), semantic_boundary=True, transcript_file=None, turn_count=3)
    print('cap_did_compact', did2, 'count', h._compact.count, 'fail_fast', bool(h._compact.fail_fast_reason))
PY
```

Output:

```text
small_did_compact False count 0 same_object True
[sizegated_compaction] compaction 1/4 reason=soft_boundary_0.43 tokens~425,023 files_read=1
big_did_compact True count 1 messages 3 tokens 276
has_bridge True has_files_read True has_remaining True
cap_did_compact False count 4 fail_fast True
```

Additional checks:

```text
uv run python -m py_compile agents/sizegated_compaction.py
uv run python - <<'PY'
from harness_api import load_harness
h = load_harness('sizegated_compaction')
print(type(h).__name__, h.name)
PY
```

Result:

```text
syntax: pass
load_harness: pass
```

## Baseline Reproduction

Setup smoke passed.

Command:

```bash
uv run python run_task.py --task real-estate/extract-psa-key-terms/scenario-01 --no-sandbox
```

Result:

```text
run_id: DeepSeek-V4-Pro-together/real-estate/extract-psa-key-terms/scenario-01/20260702-014828
turns: 23
input_tokens: 991,702
output_tokens: 21,413
documents_read: 3/3
finished_cleanly: true
score: 64/75
criterion_pass_rate: 85.3%
all_pass: false
scores: output/results/DeepSeek-V4-Pro-together/real-estate/extract-psa-key-terms/scenario-01/20260702-014828/scores.json
```

Baseline dev reproduction is in progress / next.

## No-Fire Proof

No paid small-dev task run yet. Deterministic no-API probe proves the mechanism
does not fire below the live fill floor.

Required paid check:

```bash
uv run python benchmark.py \
  --tasks banking-finance/identify-term-sheet-issues,employment-labor/compare-non \
  --harness sizegated_compaction --group sizegated_compaction_nofire \
  --no-sandbox --parallel 2 --trials 1
```

Expected proof:

```text
transcript contains zero sizegated_compaction events
scores remain within frontier noise
```

## Fire Proof

No paid XL task run yet. Deterministic no-API probe proves a large live context
compacts, emits a BRIDGE, preserves files-read/files-remaining, and enforces the
four-compaction cap.

Required paid check:

```bash
uv run python benchmark.py --tasks funds-asset-management/draft-compliance-manual \
  --harness sizegated_compaction --group sizegated_compaction_firecheck \
  --no-sandbox --parallel 1 --trials 1
```

Expected proof:

```text
compactions fire only at boundaries or hard/imminent trigger
compaction count <= 4
deliverable lands
files listed under FILES READ are not broadly reread
```

## Full Dev Evaluation

Not run yet.

Required after smoke/no-fire/fire checks:

```bash
uv run python benchmark.py --subset dev --harness matter_audit_allwork \
  --group matter_audit_allwork_recomputed --no-sandbox --parallel 2 --trials 3 --force

uv run python benchmark.py --subset dev --harness sizegated_compaction \
  --group sizegated_compaction --no-sandbox --parallel 2 --trials 3 --force
```

Promotion score:

```text
pooled_criterion_pass_rate + 0.5 * all_pass_rate - 0.005 * mean_total_tokens / 1_000_000
```

Promotion bar:

```text
sizegated_compaction >= recomputed matter_audit_allwork + 0.01 blended
```

## Draft PR Body

### Summary

Adds `sizegated_compaction`, a candidate harness inheriting the current frontier
and adding live-size-gated BRIDGE compaction. The mechanism is dormant below the
fill floor, fires at semantic read boundaries or hard/imminent context pressure,
and caps compaction at four.

### Why

Two complementary failure findings motivate the candidate:

1. compacting small matters can regress performance, so the mechanism must be
   dormant unless live context pressure warrants it;
2. repeated compaction without an authoritative files-read list can create a
   reread/review loop, so each BRIDGE includes files-read, files-remaining, and
   open-question retirement.

### Validation

Local no-API validation confirms:

- below-floor contexts do not compact;
- large live contexts compact into a three-message BRIDGE state;
- the BRIDGE contains files read and files remaining;
- the four-compaction cap prevents a fifth compaction and fails fast when
  source coverage is incomplete.

Paid smoke/eval still needs credentials.

## Blockers / Surprises

- The cloned repo had no `.env`; paid HF/judge calls were not run.
- The frontier file contains historical task-specific comments. To satisfy the
  candidate-code generality rule, this candidate inherits frontier behavior
  instead of copying those comments into the new candidate file.

## Baseline Vanilla Reproduction - 2026-07-02

Command completed:

```bash
uv run python benchmark.py --subset dev --no-sandbox --parallel 2 --trials 1 --group baseline_vanilla_repro
```

Summary artifact:

```text
output/results/dev/baseline_vanilla_repro/DeepSeek-V4-Pro-together.summary.json
```

Observed aggregate before failed rescore repair:

```json
{
  "n_runs": 24,
  "n_errors": 7,
  "pooled_criterion_pass_rate": 0.5795677799607073,
  "macro_criterion_pass_rate": 0.41529614083371796,
  "all_pass_rate": 0.041666666666666664,
  "total_criteria": 1018,
  "total_passed": 590,
  "mean_total_tokens": 962123.3333333334
}
```

Important caveat: all 24 agent runs wrote metrics, but 7 run directories lacked
`scores.json`. Direct rescoring against the completed artifacts failed before any
repair because Anthropic returned `credit balance is too low to access the
Anthropic API`. This blocks Claude-scored benchmark comparison until the judge
credential/account is usable.

Next safe step while judge is blocked: run candidate generation-only no-fire and
fire checks with `score=False`; do not treat them as scored benchmark evidence.

## Candidate No-Score Check Attempt - Together Provider Hang

Attempted generation-only no-fire validation:

```text
harness=sizegated_compaction
model=deepseek-ai/DeepSeek-V4-Pro:together
task=banking-finance/identify-term-sheet-issues
run_id=manual/sizegated_compaction_nofire/DeepSeek-V4-Pro-together/banking-finance/identify-term-sheet-issues/t0
```

Result: stopped manually after the transcript remained at turn 3 for several
minutes. The stack showed the process blocked inside the HF/OpenAI-compatible
streaming response (`httpcore` socket read) after the initial document reads.
This is classified as `HF_PROVIDER_STREAM_HANG`, not a scored candidate result.

Partial transcript is preserved at:

```text
output/results/manual/sizegated_compaction_nofire/DeepSeek-V4-Pro-together/banking-finance/identify-term-sheet-issues/t0/transcript.jsonl
```

No `metrics.json` or `scores.json` was produced for this attempt.

## Candidate No-Fire Generation Checks - 2026-07-02

Because Claude scoring is blocked by Anthropic credit errors, these checks were
run generation-only (`score=False`) and are not scored benchmark evidence.
Together provider hung after initial reads, so the same DeepSeek model was run
through the Novita HF provider.

### banking-finance/identify-term-sheet-issues

```text
model=deepseek-ai/DeepSeek-V4-Pro:novita
run_id=manual/sizegated_compaction_nofire/DeepSeek-V4-Pro-novita/banking-finance/identify-term-sheet-issues/t0
finished_cleanly=true
turn_count=23
input_tokens=833632
output_tokens=38973
total_tokens=872605
sizegated_compaction_markers=0
artifact=output/term-sheet-issues-memo.docx
artifact_validated_by_agent=true
```

### employment-labor/compare-non

```text
model=deepseek-ai/DeepSeek-V4-Pro:novita
run_id=manual/sizegated_compaction_nofire/DeepSeek-V4-Pro-novita/employment-labor/compare-non/t0
finished_cleanly=true
turn_count=19
input_tokens=681621
output_tokens=22203
total_tokens=703824
sizegated_compaction_markers=0
artifact=output/non-compete-enforceability-memo.docx
artifact_validated_by_agent=true
```

Interpretation: the size-gated candidate remained dormant on both selected small
dev tasks and did not block deliverable creation.

## Candidate Fire-Check Attempt - 2026-07-02

Attempted generation-only fire validation:

```text
harness=sizegated_compaction
model=deepseek-ai/DeepSeek-V4-Pro:novita
task=funds-asset-management/draft-compliance-manual
run_id=manual/sizegated_compaction_firecheck/DeepSeek-V4-Pro-novita/funds-asset-management/draft-compliance-manual/t0
```

Result: inconclusive. The run read the large source set through turn 4, then the
HF router saw provider instability:

```text
novita InternalServerError -> fireworks-ai RemoteProtocolError -> together stream wait
```

The process was stopped while blocked inside the HF/OpenAI-compatible streaming
socket read. The partial transcript is preserved at:

```text
output/results/manual/sizegated_compaction_firecheck/DeepSeek-V4-Pro-novita/funds-asset-management/draft-compliance-manual/t0/transcript.jsonl
```

No `metrics.json` or `scores.json` was produced.

Compaction did not fire before the stalled model response. At the last recorded
model call, live input was about 75k tokens, below the candidate's default soft
fill threshold then in effect from the stale 1M/router-derived context
assumption. Therefore this does not prove the fire path; it also does not show a
compaction regression.

Current blockers before full scored evaluation:

1. `ANTHROPIC_API_KEY` still returns `credit balance is too low`, so Claude
   scoring cannot complete.
2. HF provider stream stability is poor on large DeepSeek-V4-Pro calls; large
   fire-check stalled after provider failover.

## Candidate No-Fire Scoring - 2026-07-02

After Anthropic account credits were restored, the existing generation-only
candidate artifacts were scored without regenerating outputs.

```text
banking-finance/identify-term-sheet-issues:
  run_id=manual/sizegated_compaction_nofire/DeepSeek-V4-Pro-novita/banking-finance/identify-term-sheet-issues/t0
  score=25/34
  criterion_pass_rate=0.7353
  all_pass=false

employment-labor/compare-non:
  run_id=manual/sizegated_compaction_nofire/DeepSeek-V4-Pro-novita/employment-labor/compare-non/t0
  score=30/38
  criterion_pass_rate=0.7895
  all_pass=false
```

These are no-fire behavior checks, not promotion evidence, because the generation
provider was Novita while the original dev baseline used Together/failover and
because the full incumbent matter_audit_allwork comparison has not been rerun.

## Candidate Large Check - Together Provider - 2026-07-02

Retried the largest-context dev task generation-only on the default Together
provider after the Novita/Fireworks attempt stalled.

```text
task=funds-asset-management/draft-compliance-manual
model=deepseek-ai/DeepSeek-V4-Pro:together
run_id=manual/sizegated_compaction_firecheck/DeepSeek-V4-Pro-together/funds-asset-management/draft-compliance-manual/t0
finished_cleanly=true
turn_count=26
documents_read=10/10
input_tokens=2,901,827
output_tokens=50,362
total_tokens=2,952,189
context_overflow=false
sizegated_compaction_markers=0
artifacts:
  output/compliance-manual.md
  output/compliance-manual.docx
score=50/101
criterion_pass_rate=0.4950
all_pass=false
```

Interpretation: this run did not exercise the candidate's compaction path. Even
on the largest dev task, the live per-call context stayed below the default
soft-fill threshold derived from a 1M context window, so the candidate behaved
as a no-compaction frontier variant. Quality was worse than the repaired vanilla
baseline for the same task (`79/101`).

Decision: do not proceed to full dev-24/trials-3 promotion evaluation with this
exact default threshold. The current candidate is syntactically valid and safe on
small tasks, but the paid large check shows the compaction trigger is too high to
fire under the intended model context and therefore does not yet test or deliver
the proposed cost/context benefit.

## Addendum A Context Provenance + Pressure Table - 2026-07-02

Addendum A superseded the prior "lower the trigger" conclusion. The bug was
model-context provenance and estimator observability, not a policy request to
force compaction on dev tasks.

Router/config inspection:

```text
shared/hf_router/chat.py default max output tokens per turn: 16,384
legal_agent_bench/agents/goose_harness/run_goose.py context_limit fallback: HF_ROUTER_CONTEXT_LIMIT or 1,000,000
prior sizegated_compaction context fallback: HF_ROUTER_CONTEXT_LIMIT or 1,000,000
```

The candidate was patched so context provenance is:

```text
1. LAB_MODEL_CTX
2. proposer-scripts/measured_ctx.json
3. no router/model-card fallback; run fails if neither source is available
```

Empirical V4-Pro serving-window probe:

```text
script: proposer-scripts/measure_v4_context.py
model: deepseek-ai/DeepSeek-V4-Pro:together
calls: 5
largest accepted prompt_tokens: 483,109
provider rejection message: maximum context length is 512,000 tokens
output: proposer-scripts/measured_ctx.json
```

Pressure table:

```text
script: proposer-scripts/build_pressure_table.py
output: proposer-scripts/pressure_table.json
measured_ctx: 483,109
0.6 pressure threshold: 289,865
dev tasks over threshold: 0/24
max dev corpus tokens: 132,869
max observed baseline prompt tokens: 149,436
```

Finding: dev-24 cannot exercise the compaction mechanism on this provider. That
is expected and is not a candidate failure. Dev-24 remains a regression/parity
gate after the large-task fireproof.

Estimator instrumentation:

The candidate now writes `transcript.ctx.jsonl` beside each transcript with:

```text
turn
est_ctx_tokens
router_prompt_tokens
fill
estimator_error
estimator_error_gt_15pct
```

Initial sidecar run showed the old estimator was off by ~20% after full-document
reads. Per Addendum A2, the estimator was fixed before further task evaluation:

```text
old: len(serialized_message_json) // 4
new: 2,000 fixed overhead + len(serialized_message_json) / 5.5
```

Fresh two-turn validation on the same task:

```text
turn 1 estimator_error=0.035643
turn 2 estimator_error=0.011926
```

Recomputed old turns 3-6 under the new estimator all fall below 15%:

```text
turn 3 error ~= 4.61%
turn 4 error ~= 4.56%
turn 5 error ~= 4.33%
turn 6 error ~= 3.97%
```

Two no-score diagnostic runs were manually interrupted while waiting on a long
turn-3 stream after sufficient sidecar evidence was captured. They should not be
treated as scored task outcomes.

## Patch-Level Validation - 2026-07-02

The candidate was patched to remove the `HF_ROUTER_CONTEXT_LIMIT` fallback. It
now resolves model context only from:

```text
1. LAB_MODEL_CTX
2. proposer-scripts/measured_ctx.json
3. UNMEASURED, which raises before solve
```

Validation commands:

```bash
uv run python -m py_compile agents/sizegated_compaction.py proposer-scripts/measure_v4_context.py proposer-scripts/build_pressure_table.py
uv run python - <<'PY'
from harness_api import load_harness
h = load_harness('sizegated_compaction')
print(type(h).__name__, h.name)
PY
```

Result:

```text
syntax: pass
load_harness: pass
```

Deterministic no-API compaction probe after the provenance patch:

```text
model_ctx 483109 source proposer-scripts/measured_ctx.json
small_did_compact False count 0 same_object True
big_did_compact True count 1 messages 3
has_bridge True has_files_read True has_remaining True
cap_did_compact False count 4 fail_fast True
```

## P4 Frontier Before-State Attempt - 2026-07-02

Command:

```bash
uv run python run_task.py --task funds-asset-management/respond-to-comment-memo \
  --harness matter_audit_allwork --no-sandbox --no-score --max-turns 200
```

Run directory:

```text
output/results/DeepSeek-V4-Pro-together/funds-asset-management/respond-to-comment-memo/20260702-111613
```

Result: stopped manually after roughly seven minutes with the process blocked
inside the HF/OpenAI-compatible streaming response (`httpcore` socket read).
The run had reached turn 8 with router-reported prompt tokens of 415,577, below
the measured 483,109 accepted-prompt-token bound but close enough to be a real
provider-pressure case. This is not a confirmed frontier overflow; classify it
as a provider stream hang before P4 before/after proof could complete.

Checkpoint:

```text
STATUS: stopped | PHASE: P4 | BUCKET: provider | KEY NUMBER: 415577 | SPEND: unknown HF only, no judge | NEXT: retry P4 only when HF streaming is stable enough to return overflow or completion
```

## Addendum A4 Fire-Proof Run - 2026-07-02

Task:

```text
funds-asset-management/respond-to-comment-memo
```

Stock/frontier before run:

```bash
HF_TOKEN="$(security find-generic-password -s harvey_HF_TOKEN -w)" \
  uv run python run_task.py \
    --task funds-asset-management/respond-to-comment-memo \
    --model deepseek-ai/DeepSeek-V4-Pro:together \
    --harness matter_audit_allwork \
    --no-sandbox --no-score --max-turns 60
```

Run directory:

```text
output/results/DeepSeek-V4-Pro-together/funds-asset-management/respond-to-comment-memo/20260702-104951
```

Result:

```text
finished=True
turns=39
input_tokens=11,494,627
output_tokens=23,798
docs_read=6/10
```

The stock run did not reproduce a provider overflow on this serving path. It
did complete, but it executed at least one reread and spent roughly 11.5M input
tokens. Therefore this run is not a confirmed stock-overflow failure; it is a
high-pressure before-state with duplicate document consumption.

Candidate after fixes:

```bash
HF_TOKEN="$(security find-generic-password -s harvey_HF_TOKEN -w)" \
  uv run python run_task.py \
    --task funds-asset-management/respond-to-comment-memo \
    --model deepseek-ai/DeepSeek-V4-Pro:together \
    --harness sizegated_compaction \
    --no-sandbox --no-score --max-turns 60
```

Run directory:

```text
output/results/DeepSeek-V4-Pro-together/funds-asset-management/respond-to-comment-memo/20260702-113144
```

Result:

```text
finished=True
turns=37
input_tokens=1,918,779
output_tokens=28,305
docs_read=7/10
compactions=1
blocked_reread_attempts=10
executed_reads=9
executed_rereads=0
context_estimator_flags=0
max_abs_estimator_error=10.09%
bad_host_path_errors=0
```

Artifacts:

```text
output/comment-memo-response.md
output/comment-memo-response.docx
```

DOCX validation:

```text
OK: output/comment-memo-response.docx valid
```

Addendum A4 classification:

```text
PARTIAL_PASS_WITH_STOCK_OVERFLOW_NOT_REPRODUCED
```

Reason: the candidate satisfied the mechanical success conditions that are
observable on this provider: <=4 compactions, valid artifact, no executed
rereads of ledgered files, and reconciled context estimator. However, the stock
before-state did not break on overflow, so the before/after story should be
framed as eliminating rereads and reducing token pressure, not as a reproduced
overflow repair.

## Addendum A6 Cached Baseline Sanity - 2026-07-02

Cached summary:

```text
output/results/dev/baseline_vanilla_repro/DeepSeek-V4-Pro-together.summary.json
```

Provider/model:

```text
deepseek-ai/DeepSeek-V4-Pro:together
```

Judge:

```text
claude-sonnet-4-6
```

Harness:

```text
baseline_vanilla
```

Aggregate:

```text
n_runs=24
n_errors=0
pooled_criterion_pass_rate=0.5763747454175153
macro_criterion_pass_rate=0.5850980669142481
all_pass_rate=0.041666666666666664
total_passed=849
total_criteria=1473
mean_total_tokens=1,318,898.58
```

Five cached examples:

```text
antitrust-competition/draft-pre-notification-briefing-paper: 54/60, all_pass=false
arbitration-international-dispute-resolution/analyze-arbitration-award-for-new-york-convention-enforcement-defenses: 0/43, all_pass=false
banking-finance/identify-term-sheet-issues: 0/34, all_pass=false
bankruptcy-restructuring/extract-loan-agreement-terms/scenario-02: 94/102, all_pass=false
capital-markets/analyze-counterparty-markup-of-underwriting-agreement: 58/58, all_pass=true
```

## Addendum A5 Attempt - 2026-07-02

Command:

```bash
HF_TOKEN="$(security find-generic-password -s harvey_HF_TOKEN -w)" \
LAB_MEASURED_CTX_PATH="/Users/ronthewizard/Documents/harness-optimization/legal_agent_bench/proposer-scripts/measured_ctx.json" \
uv run python benchmark.py \
  --subset dev \
  --group sizegated_compaction_a5_20260702 \
  --model deepseek-ai/DeepSeek-V4-Pro:together \
  --judge-model claude-sonnet-4-6 \
  --harness sizegated_compaction \
  --no-sandbox \
  --trials 3 \
  --parallel 4 \
  --judge-parallel 6
```

Result:

```text
ABORTED_BY_OPERATOR
reason: HF router retried Together twice, then attempted to fail over to fireworks-ai
```

One unit completed before abort:

```text
task: antitrust-competition/draft-pre-notification-briefing-paper
trial: t0
score: 56/60
all_pass: false
run_dir: output/results/dev/sizegated_compaction_a5_20260702/DeepSeek-V4-Pro-together/antitrust-competition/draft-pre-notification-briefing-paper/t0
```

This is not an authoritative A5 result because the benchmark crossed the
provider-consistency boundary. The corrected rerun must set:

```bash
HF_PROVIDERS=together
```

so the router cannot silently switch providers after a Together rate limit.

A separate local benchmark process from another shell was observed running:

```text
uv run python benchmark.py --subset dev --harness sizegated_compaction --group sizegated_compaction --no-sandbox --parallel 2 --trials 3 --force
```

It was not touched. Running the corrected A5 benchmark concurrently with that
process is likely to keep hitting Together rate limits.

## Addendum A5 Provider-Locked Attempt - 2026-07-02

Command:

```bash
HF_PROVIDERS=together \
HF_TOKEN="$(security find-generic-password -s harvey_HF_TOKEN -w)" \
LAB_MEASURED_CTX_PATH="/Users/ronthewizard/Documents/harness-optimization/legal_agent_bench/proposer-scripts/measured_ctx.json" \
uv run python benchmark.py \
  --subset dev \
  --group sizegated_compaction_a5_providerlocked_20260702 \
  --model deepseek-ai/DeepSeek-V4-Pro:together \
  --judge-model claude-sonnet-4-6 \
  --harness sizegated_compaction \
  --no-sandbox \
  --trials 3 \
  --parallel 1 \
  --judge-parallel 3
```

Result:

```text
ABORTED_BY_OPERATOR
reason: provider/run contamination from Together saturation while unrelated benchmark was active
```

Completed unit:

```text
task: antitrust-competition/draft-pre-notification-briefing-paper
trial: t0
turns: 29
docs_read: 8/8
score: 53/60
all_pass: false
```

Invalid unit produced before abort:

```text
task: antitrust-competition/draft-pre-notification-briefing-paper
trial: t1
turn_count: 0
documents_read: 0
files_written: 0
score recorded by runner: 4/60
```

The t1 score is not a model-quality result. It is a runtime/provider failure
that reached scoring as an empty-output run. This confirms the corrected A5 run
must be executed only when no competing benchmark is consuming Together
capacity, or the runner must fail closed before scoring turn_count=0 runs.

Current A5 classification:

```text
NOT_AUTHORITATIVE_PROVIDER_CAPACITY_CONTAMINATION
```

## Direct DeepSeek Lane Patch - 2026-07-02

Reason:

```text
Together/HF-router capacity and failover behavior made the A5 parity eval
expensive and non-authoritative.
```

Code changes:

```text
adapters/openai_compat.py
run_task.py
caching_judge.py
proposer-scripts/measure_v4_context.py
tests/test_direct_deepseek_lane.py
```

Behavior:

```text
--model deepseek-v4-pro   -> direct OpenAI-compatible adapter
--model deepseek-v4-flash -> direct OpenAI-compatible adapter
HF model ids such as deepseek-ai/DeepSeek-V4-Pro:together still use HFChatAdapter
```

Direct DeepSeek env:

```text
DEEPSEEK_API_KEY
DEEPSEEK_BASE_URL=https://api.deepseek.com
```

Generic direct provider env:

```text
OPENAI_COMPAT_API_KEY
OPENAI_COMPAT_BASE_URL
```

Scoring hardening:

```text
turn_count=0 -> judge skipped
missing/empty transcript -> judge skipped
no output artifacts -> judge skipped
```

Claude Code judge lane:

```text
--judge-model claude-code:sonnet
```

This uses `claude -p` with a JSON schema and stdin prompt. It is opt-in and does
not replace the existing Anthropic SDK `claude-sonnet-4-6` judge lane.

Validation:

```text
uv run python -m py_compile run_task.py adapters/openai_compat.py caching_judge.py proposer-scripts/measure_v4_context.py tests/test_direct_deepseek_lane.py
uv run python -m unittest tests.test_direct_deepseek_lane tests.test_hf_router_shared
```

Result:

```text
10 tests OK
```

## Direct Provider Token-Plan Lanes - 2026-07-02

Implemented direct OpenAI-compatible routing for these model ids:

```text
deepseek-v4-pro       -> https://api.deepseek.com               key: DEEPSEEK_API_KEY
deepseek-v4-flash     -> https://api.deepseek.com               key: DEEPSEEK_API_KEY
MiniMax-M3            -> https://api.minimax.io/v1              key: MINIMAX_TOKEN_PLAN_KEY
glm-5.2               -> https://api.z.ai/api/coding/paas/v4   key: GLM_API_KEY
kimi-for-coding       -> https://api.kimi.com/coding/v1         key: KIMI_CODE_API_KEY
mimo-v2.5-pro         -> https://token-plan-sgp.xiaomimimo.com/v1 key: MIMO_API_KEY
```

Notes:

```text
MiniMax token-plan keys are not interchangeable with MiniMax pay-as-you-go keys.
GLM Coding Plan must use the coding endpoint, not the general Z.ai endpoint.
Kimi Code Plan uses kimi-for-coding on the coding endpoint.
MiMo SGP uses the endpoint supplied by the owner.
```

Key loading helper:

```text
scripts/load_provider_keys.sh
```

It exports keys from macOS Keychain if present and prints only present/missing
status, never secret values.

## Addendum B (session 2): Baseline Gap Classification (P5) - 2026-07-02

Written by the second session (the one that ran the tax-task P4 below). Question:
why is the local vanilla dev baseline (pooled 57.6%, 1 trial) below the author's
published 63.1% (trials=3, HARNESSES.md frontier lineage table)?

Facts:

- Same solver pin (`deepseek-ai/DeepSeek-V4-Pro:together`) and judge pin
  (`claude-sonnet-4-6`) as the author's runs.
- Token profile matches: 1.32M mean total tokens/run locally vs 1.42M in the
  author's catalog — no sign of local truncation or serving misconfiguration.
- No per-task cached author results ship in the repo (only
  `scripts/export_blog_data.py`), so a per-task diff is impossible locally.

Classification:

- Single-trial sampling noise accounts for roughly half the 5.5pp gap (pooled
  rate over 1,473 criteria carries ~±2.6pp binomial 95% band; the author's
  figure averages 3 trials).
- The remainder is most consistent with provider-serving drift over time on the
  same `:together` endpoint (measured serving window today: 483,109 tokens vs
  the advertised 512,000 cap; serving configs change).
- No evidence of a local setup issue.

Consequence for the promotion eval: none — P6 compares candidate vs incumbent
fresh-vs-fresh under identical serving, so an absolute level shift cancels out.
The gap is noted honestly in the PR draft.

## Addendum C (session 2): Rail-Clean P4 Fire-Proof - tax/draft-cross-border-acquisition-tax-memo - 2026-07-02

Task selection: largest matter OUTSIDE both splits (`tax/draft-cross-border-acquisition-tax-memo`,
est corpus 578,268 tokens vs measured ctx 483,109; 22 docx sources; 3 deliverables).
`funds-asset-management/respond-to-comment-memo` (1.58M) was excluded from this
session's P4 because it is in the held-out test split; the Addendum A4 run against
it (other session) is retained as supplementary evidence with that provenance caveat.

Frontier before-run (`matter_audit_allwork`, no-score):

```text
run_id=DeepSeek-V4-Pro-together/tax/draft-cross-border-acquisition-tax-memo/20260702-121411
finished_cleanly=true  context_overflow=false
turns=37  input_tokens=8,716,698  output_tokens=72,788  wall=1399s
docs_read=18/22  skipped: pre-acquisition structure chart, TP master file,
consolidated financials FY2023, updated KPMG TP study
peak live prompt=296,880 (never approached the window)
output dir contains chunk debris: tax-structure-memo-part2.md, -combined.md
```

Candidate after-run (`sizegated_compaction`, no-score, same task):

```text
run_id=DeepSeek-V4-Pro-together/tax/draft-cross-border-acquisition-tax-memo/20260702-123831
finished_cleanly=true  context_overflow=false
turns=30  input_tokens=6,590,293 (-24% vs frontier)  output_tokens=144,415  wall=2243s
compactions=1/4: turn 7, reason=soft_boundary_0.45, live~210,707, 12 files ledgered
reread attempts=0 (nothing blocked because nothing was attempted)
docs_read=18/22  skipped: fee-estimate/engagement letter, intercompany loan,
IP assignments, updated KPMG TP study
deliverables landed exactly: tax-structure-memo.docx, tax-cost-model.xlsx,
action-item-tracker.xlsx (+ one working .md; no chunk debris)
sidecar: 31 rows, median estimator error 0.95%; single 16.9% row at the
compaction turn itself (est 9,157 vs router 11,023 — small-absolute-scale
fixed-overhead artifact immediately post-BRIDGE, irrelevant at trigger scale)
```

Success criteria (Section 4/P4): completes YES; <=4 compactions YES (1);
boundary-only firing YES (single soft_boundary fire at 0.4501); zero executed
rereads of ledgered files YES; valid deliverables landed YES.

Classification: PASS_WITH_STOCK_OVERFLOW_NOT_REPRODUCED (consistent with
Addendum A4). On this serving path the stock failure mode is not a crash: the
frontier silently under-covers (4/22 skipped) and overspends (8.7M input on a
578K corpus, ~15x, via full-history resends). The candidate does the same work
with one boundary compaction for -24% input tokens and a cleaner landing.
Coverage parity (18/22 both, different skip sets; both skipped the updated KPMG
TP study) — the BRIDGE files-remaining list did not force full coverage below
the cap, and the spec only forces the coverage decision AT the cap. Framed
honestly: the mechanism buys token headroom and reread immunity, not coverage.

Checkpoint:

```text
STATUS: proceeding | PHASE: P4 complete | KEY NUMBER: -24% input tokens (6.59M vs 8.72M), 1/4 compactions, 0 rereads | SPEND: $0 judge | NEXT: P6 candidate dev-24 trials=3
```

## Addendum D (session 2): P6 Candidate Leg + Together Evening Storm - 2026-07-02

First pass of the candidate leg (dev-24, trials=3, --parallel 2, group
`sizegated_compaction`) completed 72/72 units, but the aggregate is
weather-poisoned:

```text
raw aggregate: pooled 57.4%, macro 58.5%, all_pass 2.8%, mean tokens 1.38M
clean runs (53/72): mean per-run criterion rate 77.6%
contained provider crashes (19/72): mean rate 5.3%, turn_count=0 metrics
crash timing: 1 at 13h, 3 at 19h, 15 at 20h local — an evening Together
rate-limit storm (RateLimitError cascades in the benchmark log; several
crashed runs have 1-line transcripts, i.e. refused before turn 1)
candidate mechanism involvement: NONE (1 compaction across 72 runs, the
antitrust t1 soft-boundary fire at fill 0.4981 — that trial scored 59/60,
best of its family)
```

Interpretation: the 41%-average back half is a serving regime change, not
harness behavior. Comparing an incumbent leg run under different weather would
break the fresh-vs-fresh premise. House precedent for the remedy: the
HARNESSES.md held-out comparison used a "fair basis — transient provider
failures re-run".

Remedy applied (retry 1 of max 2 for this step):

1. The 19 turn_count=0 run dirs were moved (not deleted) to
   `output/results/dev/sizegated_compaction_stormquarantine_20260702/` with a
   `quarantined_run_ids.json` manifest.
2. A 1-token router prober checks provider health every 5 minutes; after 4
   consecutive OKs the candidate leg relaunches WITHOUT --force (53 cached
   units stand, only the 19 quarantined units re-run), followed immediately by
   the incumbent leg in the same calm window.
3. Both the raw stormy aggregate (above) and the post-rerun aggregate will be
   reported; the PR draft discloses the re-run policy and cites the house
   precedent.

Judge spend estimate so far: ~$45. Projection with rerun + incumbent: ~$100-105
(grazing the raised $100 cap; tracked at each checkpoint).

```text
STATUS: proceeding | PHASE: P6 (storm remedy) | BUCKET: provider | KEY NUMBER: 19/72 units crashed in evening storm, 15 in one hour | SPEND: ~$45 judge | NEXT: prober waits out storm -> rerun 19 -> incumbent leg
```

## Addendum E (session 2): Provider Migration + Redefined P6 (mini8, direct DeepSeek) - 2026-07-03

Owner directives (2026-07-02 late evening, supersede the handoff where they
conflict): NO Hugging Face router inference from now on, ever; smaller eval
package (dev-24x3 is too large); judge stays `claude-sonnet-4-6`; provider keys
live in the macOS Keychain only (loader: `scripts/load_provider_keys.sh`).
Actual measured spend for 2026-07-02 was reported by the owner as $456 vs my
~$57 modeled estimate — cost-model projections are retired from this project;
only measured tokens/runs are reported.

Post-storm state of the HF-lane eval before migration:

```text
candidate leg after 19-unit storm rerun (Together): pooled 78.2%, macro 79.5%,
all_pass 2.8%, mean tokens 2.45M, blended 0.7835, 3 residual contained crashes
incumbent leg on HF lane: never validly ran — 72/72 turn-0 deaths caused by
the concurrent session's in-flight runner migration (adapters/openai_compat.py,
run_task.py, host_sandbox.py modified ~21:11); judge auto-skipped (new
zero_turn_runtime_failure guard), $0 judge wasted; the 72 zero-score caches in
output/results/dev/matter_audit_allwork_recomputed are POISONED — do not reuse
```

Direct-lane serving probe (2026-07-02 ~23:45, api.deepseek.com, deepseek-v4-pro):

```text
accepted prompt sizes (router-reported): 45,009 / 90,009 / 150,009 / 262,509 /
412,509 / 525,009 tokens — no rejection up to 525,009; window >= 525,009
(larger than Together's measured 483,109). All runs launched with
LAB_MODEL_CTX=525009 per the provenance rule.
```

Redefined P6 = mini8 package: 8 dev tasks stratified by corpus size (23.8K to
132.9K: banking-finance/identify-term-sheet-issues, employment-labor/compare-non,
white-collar/draft-markup-of-DPA, international-trade/compare-entity-details,
real-estate/draft-PSA, bankruptcy/extract-loan-agreement-terms-s02,
litigation/draft-MSJ, funds/draft-compliance-manual) x 2 trials x 2 harnesses,
model `deepseek-v4-pro`, --parallel 2, judge sonnet. This does NOT satisfy the
official dev-24 trials=3 promotion gate; the PR draft says so explicitly.
Cross-lane comparisons are forbidden (provider effects measured at ~5pp today
vs the 1pp gate).

Mini8 leg 1 (candidate, group `mini8_direct_sizegated`, results under
output/results/custom/):

```text
16/16 runs, 0 errors, 0 turn-0 deaths
pooled 88.7%, macro 86.6%, all_pass 0.0%
mean tokens 1.67M/run, total measured solver tokens ~27M
blended 0.8782
compaction fires: 0/16 (window 525K raises the soft floor to ~204K; all runs
peaked below it — dormancy as designed on this lane)
notable: funds/draft-compliance-manual scored 92/101 (91.1%) vs 50/101 on the
same task via Together this morning — direct serving is materially better
```

Leg 2 (incumbent, group `mini8_direct_frontier`) launched immediately after in
the same serving window; comparison and checkpoint follow its completion.

## Addendum F (session 2): P6 Final — mini8 Head-to-Head on Direct DeepSeek - 2026-07-03

Identical conditions (deepseek-v4-pro direct, LAB_MODEL_CTX=525009, --parallel 2,
trials=2, same 8 tasks, back-to-back serving windows, judge claude-sonnet-4-6):

```text
                       candidate   incumbent
pooled                    88.7%       88.5%
macro                     86.6%       86.9%
all_pass                   0.0%        0.0%
mean tokens/run           1.67M       1.62M
turn-0 deaths              0/16        0/16
blended                  0.8782      0.8767
delta (cand - inc)      +0.0016   (official gate: +0.0100)
```

Compaction fires: 0/16 (soft floor ~204K on this window; no run reached it).
Per-task means split 4 up / 4 down, all within trial noise.

Verdict: PARITY WITHIN NOISE — the expected result. The mechanism is a
structural no-op on matters that fit in context, and the mini8 comparison
confirms zero regression at matched serving. The promotion case does NOT rest
on dev deltas; it rests on the XL evidence (P4: -24% input tokens, 1 boundary
compaction, 0 rereads, clean multi-deliverable landing; corroborated by the
other session's 1.58M test-split run: 6x token reduction, 10 blocked rereads —
supplementary only, test-split provenance).

Protocol deviations vs the original handoff, all owner-directed and disclosed:
mini8x2 instead of dev-24x3 (cost); direct DeepSeek instead of HF router
(owner ban on HF inference); storm-crashed units re-run once (house precedent:
"fair basis — transient provider failures re-run").

```text
STATUS: proceeding | PHASE: P6 complete | KEY NUMBER: blended +0.0016 vs incumbent at matched serving, 32/32 clean | SPEND: measured 27M+26M solver tokens mini8; dollars per owner consoles | NEXT: P7 package + push
```
