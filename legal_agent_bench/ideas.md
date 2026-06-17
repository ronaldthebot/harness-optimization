# LAB harness — ideas & deferred work

Started as a pre-optimizer brainstorm; the meta-harness loop has since run (frontier
**`matter_audit_allwork`**, 83.3% dev pooled / 4.2% all-pass — full catalog in `HARNESSES.md`).
This is now the living backlog: which ideas were realized, what's still untried, and deferred
infra/comparison work.

Status tags: **[done]** shipped as a harness · **[partial]** partly covered · **[untried]** not yet attempted.

Optimize **criterion pass rate** (dense) and **all-pass** (headline) via the blended gate
(`pooled + 0.5*all_pass - 0.005*tokens/1M`). Anti-overfit: no task-specific hints, never reference
task names/ids/areas in harness *code*.

## Sources
- Harvey "Initial Results" — three trends that raise all-pass: (1) thorough research / >90% doc
  coverage before drafting, (2) **revise-after-check** loop, (3) structured analysis via code/shell.
  <https://www.harvey.ai/blog/legal-agent-benchmark-initial-results>
- Harvey × Baseten — **natural-language compaction** (read fully; periodically write a structured
  memo that replaces read history): +5–7 criterion pts, all-pass 2.6–3.7×; frontier models hit ~90%
  doc coverage, weak open models lean on `grep`.
  <https://www.harvey.ai/blog/post-training-open-legal-agents-with-baseten-research>
- Artificial Lawyer on Harvey "harness engineering" (Grupen): auto-generated toolkits took 12 tasks
  **40.8% → 87.7%**; emergent mechanisms: **stop hooks that validate deliverables before exit**,
  **structured fact sheets for drafting**, **cross-document review playbooks**, **file-conversion
  pipelines producing the correct output type/format**.
  <https://www.artificiallawyer.com/2026/04/07/harvey-drives-legal-agent-learning-via-harness-engineering/>
- Harvey "Introducing LAB" (benchmark design, all-pass rationale):
  <https://www.harvey.ai/blog/introducing-harveys-legal-agent-benchmark>
- arXiv 2503.13657 *Why Do Multi-Agent LLM Systems Fail?* (termination control / hard tool evidence
  before exit): <https://arxiv.org/abs/2503.13657>
- arXiv 2510.16492 *Selectively Quitting Improves LLM Agent Safety*: <https://arxiv.org/abs/2510.16492>
- LAB source: <https://github.com/harveyai/harvey-labs> · CourtListener MCP:
  <https://mcp.courtlistener.com> · Serper (Google search API): <https://serper.dev> · Model fusion:
  <https://openrouter.ai/blog/announcements/fusion-beats-frontier/>

## Observed failure modes (from our trajectories)
1. **Premature termination / empty `output/`** — model stops with "Now I'll create the document…"
   and no tool call. → addressed by the completion/finish/landing gates **[done]**.
2. **Deliverable naming/format drift** — writes `*.md` instead of required `*.docx`, relying on the
   scorer's fuzzy match. → largely addressed by the deliverable-landing gates **[done]**; exact
   format conversion still **[partial]**.
3. **Context overflow on huge matters** — the 1.58M-token task exceeds the window; the stock loop
   breaks. → **[untried]** in the promoted line (size-gated compaction below).
4. **Weak issue-spotting & missing structure** — criteria reward a separate "Flags/Open Issues"
   section, section references, severity ratings, dollar reconciliation. → **[partial]** via the
   coverage / drafting / markup playbooks.
5. **Wrong-matter / distractor collapse** — on long-context tasks the model drafts about a bundled
   *distractor* matter. → the optimizer's biggest emergent win: the matter-fidelity audit **[done]**
   (this was *not* in the original idea list — the loop discovered it).
6. **Compaction is lossy on small matters** — `bridge_compaction` hurt 3–7-doc tasks (−24pts).
   Compaction must be size-gated.

## Realized mechanisms (see `HARNESSES.md` for metrics)
- **Delivery & completion gates [done]** — deterministic post-solve gates that land each declared
  deliverable at the top level of `output/` under the exact name (`deliverable_landing_gate` and the
  `superset`/`multi`/`reassembly` variants, `deliverable_finish_guard`, `output_completion_gate`).
  The single biggest lever.
- **Matter fidelity [done]** — runtime self-check/best-of-N audit that detects a wrong-matter draft
  and forces a redraft (`matter_audit_allwork`, the frontier; `matter_audit_quorum`).
- **Loop robustness [done]** — repair provider-corrupted tool-call JSON (`toolcall_json_repair`, the
  most model-transferable mechanism) and break repetition doom-loops (`*_loop_breaker`).
- **Per-work_type prompt playbooks [done]** — coverage/precision for analyze+review
  (`analysis_coverage_playbook`), matter-grounding for draft (`drafting_matter_repair`), redline
  structure for markup (`markup_review_playbook`), issue-spotting (`issue_spotting_playbook`).
- **Revise-after-check [partial]** — `self_review_revise` shipped but was cost-negative; worth
  revisiting in a cheaper, targeted form (only on low-confidence first drafts).

## Untried ideas worth exploring
- **Web search tool (Serper) [untried]** — `SERPER_API_KEY` is in `.env`. Add a `web_search` tool for
  **`research` work_type** (statute/case/precedent lookup). Caveat: LAB is **closed-universe** and the
  podman sandbox is `--network=none`, so this only works in `--no-sandbox` host mode and is arguably
  out-of-distribution — measure its effect specifically on the `research` slice and gate it off
  elsewhere. (CourtListener MCP is the legal-specific version — see Deferred work.) The proposer never
  tried this in the runs so far.
- **Structured analysis via code/shell [untried]** — encourage `bash`/python to compute and verify:
  dollar-amount totals, date/timeline construction, cross-document reconciliation, xlsx parsing.
  Turns fuzzy checks into verifiable ones (Harvey-validated trend).
- **Size-gated natural-language compaction [untried]** — re-use `bridge_compaction` but engage **only
  above a token threshold** (context > ~300k or on overflow): read one doc/turn, write a structured
  memento (facts, open questions, provisional conclusions, files-read) that replaces read history.
  Critical for the >1M-token task and the XL band; must be off for small matters (failure mode #6).
- **Deliverable schema enforcement [untried]** — for xlsx deliverables (39 tasks) ensure a real
  spreadsheet (openpyxl) with the expected columns; for docx ensure the headings/tables criteria
  expect (severity tables, issue sections). Complements the landing gates with format fidelity.
- **High-coverage forced read phase [untried]** — bias the loop toward opening/reading most documents
  before drafting (frontier models hit ~90% coverage); discourage `grep`-only skimming. Expensive —
  watch cost against the blended gate.
- **Model fusion [untried]** — combine multiple models' drafts/judgments
  (<https://openrouter.ai/blog/announcements/fusion-beats-frontier/>). Heavier and changes the
  fixed-model premise; treat as a separate experiment.

## Deferred infra & comparisons
### CourtListener MCP for legal research
The hosted [CourtListener MCP](https://mcp.courtlistener.com) (Free Law Project) exposes case-law
search, citation verification, dockets, judges, and oral-argument data over Streamable HTTP with
OAuth 2.0 — potentially useful on `research` tasks. Tension: LAB is **closed-universe** and runs
execute in a `--network=none` podman sandbox, so it requires either relaxing the sandbox to allow
egress only to `mcp.courtlistener.com`, running host mode (`--no-sandbox`) for MCP runs, or enabling
it only for `research` tasks. It's arguably out-of-distribution for a closed-universe benchmark — gate
it behind a flag and measure its effect on the `research` slice specifically.

### Additional comparison harnesses
We currently compare LAB-vanilla vs **Goose**. Others to add later, each driven by the same model on
the same closed workspace + task prompt, scored with the identical LAB judge: **Pi**, **OpenCode**,
**mini-swe-agent**, **ReAct** (minimal baseline scaffold).

### Podman on macOS (applehv) stability
The macOS `applehv` VM wedges into "Currently starting" under concurrent `podman run` during sweeps
(a single container is stable). Options for full-fidelity sandboxed sweeps on macOS: run the podman
path at `--parallel 1`, install `podman-mac-helper`, or run sweeps on a Linux host (podman is
daemonless and far more robust there). `--no-sandbox` host mode is faithful to LAB except for
container isolation and is the recommended local default.
