# Harness ideas to try (manual iteration before the optimizer)

Goal: understand LAB by hand-building a few harness variants and measuring them on `dev`
(24 tasks, one/area, S/M/L/XL spread) — then feed the winners/insights into the meta-harness
loop. Implement each as an `agents/<name>.py` subclass of `harness_api.BaseHarness` (override
`system_prompt` / `skills` / `tools` / `run`), then:

```bash
uv run python benchmark.py --subset dev --harness <name> --no-sandbox --parallel 4
```

Optimize **criterion pass rate** (dense); watch **all-pass** (headline). Anti-overfit: no
task-specific hints, never reference task names.

## Sources informing these ideas
- Harvey "Initial Results" blog — three trends that raise all-pass: (1) thorough research /
  >90% document coverage before drafting, (2) **revise-after-check** loop, (3) structured
  analysis via code/shell to compute/verify evidence.
  <https://www.harvey.ai/blog/legal-agent-benchmark-initial-results>
- Harvey × Baseten blog — **natural-language compaction** (read fully; periodically write a
  structured memo that replaces read history): +5–7 criterion pts, all-pass 2.6–3.7×; frontier
  models hit ~90% doc coverage and read end-to-end, weak open models lean on `grep`.
  <https://www.harvey.ai/blog/post-training-open-legal-agents-with-baseten-research>
- Artificial Lawyer on Harvey "harness engineering" (Grupen): auto-generated toolkits took 12
  tasks from **40.8% → 87.7%**; emergent mechanisms: **stop hooks that validate deliverables
  before a run ends**, **structured fact sheets for drafting**, **cross-document review
  playbooks**, **file-conversion pipelines producing the correct output type/format**.
  <https://www.artificiallawyer.com/2026/04/07/harvey-drives-legal-agent-learning-via-harness-engineering/>
- Harvey "Introducing LAB" (benchmark design, all-pass rationale):
  <https://www.harvey.ai/blog/introducing-harveys-legal-agent-benchmark>
- arXiv 2503.13657 *Why Do Multi-Agent LLM Systems Fail?* (termination control / hard tool
  evidence before exit): <https://arxiv.org/abs/2503.13657>
- arXiv 2510.16492 *Selectively Quitting Improves LLM Agent Safety*: <https://arxiv.org/abs/2510.16492>
- LAB source repo: <https://github.com/harveyai/harvey-labs> · CourtListener MCP:
  <https://mcp.courtlistener.com> · Serper (Google search API): <https://serper.dev>
- Our own runs (bring-up + Goose + meta iters) — see "Observed failure modes" below.

## Observed failure modes (from our trajectories)
1. **Premature termination / empty `output/`** — model stops with "Now I'll create the
   document…" and no tool call (antitrust `draft-consent-decree` 6.9%; gift-tax run produced
   no deliverable after 260s of over-deliberation). Biggest, most fixable lever.
2. **Deliverable naming/format drift** — agent writes `*.md` instead of the required `*.docx`,
   relying on the scorer's fuzzy/LLM filename match (IP, gift-tax). Fragile.
3. **Context overflow on huge matters** — the 1.58M-token task exceeds the model window; the
   stock loop just breaks. Needs compaction or selective/chunked reading.
4. **Weak issue-spotting & missing structure** — drafting/analysis criteria reward a separate
   "Flags/Open Issues" section, **PSA section references**, severity ratings, and dollar-amount
   reconciliation; these are missed without a template.
5. **Compaction is lossy on small matters** — `bridge_compaction` hurt on 3–7-doc tasks
   (-24pts). Compaction must be size-gated.

---

## Tier 1 — highest expected value (target the dominant failure modes)

### 1. Completion gate / stop hook  (addresses failure #1, #2)
Override `run()`: when the model returns no tool calls, **don't exit yet** — check that every
required deliverable (from `task.json` `deliverables`) exists in `output/` with the right
filename+extension. If not, inject one targeted reminder ("you have not written <name>.docx to
output/; produce it now") and continue (cap ~2). Harvey calls these "stop hooks that validate
deliverables before a run ends." (Our earlier `completion_verifier` only checked *emptiness*;
make it deliverable-name/extension aware and pass the expected names in.)
- Test on `dev`; expect the worst (near-0) tasks to recover most.

### 2. File-format / conversion pipeline  (addresses #2)
Give the harness a reliable "write the deliverable as .docx/.xlsx with the exact required name"
path: a tool or system-prompt convention that writes markdown then converts via the docx/xlsx
skill (or pandoc) to the exact deliverable filename. Removes reliance on the scorer's fuzzy
match and the wrong-extension penalty.

### 3. Revise-after-check loop  (Harvey-validated)
After a first deliverable exists, run a self-critique pass: prompt the model to grade its own
draft against a generic legal-review checklist (completeness, every issue flagged with section
ref, severity, dollar amounts, recommendations, required sections), then revise. This is
Harvey's #2 trend. Keep it generic (no task rubric leakage).

## Tier 2 — research/coverage and structured analysis

### 4. Read-everything / high-coverage research phase  (Harvey-validated)
System-prompt + loop bias toward opening and reading most documents before drafting (frontier
models hit ~90% coverage). Discourage `grep`-only skimming. Possibly a forced phase: "list all
docs, read each (or summarize), THEN draft." Watch cost (this is the expensive strategy).

### 5. Structured analysis via code/shell  (Harvey-validated)
Encourage using `bash`/python to compute and verify: dollar-amount totals, date/timeline
construction, cross-document reconciliation (e.g. the PSA SF discrepancy), xlsx parsing for
extraction tasks. Turns fuzzy checks into verifiable ones.

### 6. Size-gated natural-language compaction  (Harvey×Baseten)
Re-use `bridge_compaction` but **only engage above a token threshold** (e.g. context > ~300k or
on overflow). Read one doc/turn, write a structured memento (facts, open questions, provisional
conclusions, files-read) that replaces read history; continue. Critical for the >1M task and the
XL band; must be off for small matters (where it hurt).

### 7. Structured fact sheet for drafting  (Harvey harness-eng)
Before drafting, extract a structured fact sheet (parties, dates, amounts, defined terms, issues
w/ source section) to a working file, then draft from it. Improves grounding + section refs.

### 8. Per-work_type playbooks / cross-document review playbooks  (Harvey harness-eng)
Different system prompts/checklists per `work_type` (analyze/draft/review/research): e.g. a
diligence-memo template (exec summary + risk map + contract-by-contract + severity +
recommendations), an issue-spotting matrix, an extraction schema. Generic per-type, not
per-task.

## Tier 3 — your seeds & exploration

### 9. Web search tool (Google/Serper)  (your seed)
`SERPER_API_KEY` is in `.env`. Add a `web_search` tool (Serper) for **`research` work_type
tasks** (statute/case/precedent lookup). Caveats: LAB is **closed-universe** and the podman
sandbox is `--network=none`, so this only works in `--no-sandbox` host mode and is arguably
out-of-distribution — measure its effect specifically on the `research` slice, and gate it off
elsewhere to avoid noise/contamination. (CourtListener MCP is the legal-specific version — see
`FUTURE_WORK.md`.)

### 10. "Draft early, refine later" anti-over-deliberation
Goose's gift-tax run burned 260s deliberating and never wrote output. Encourage: produce a
complete first draft of every deliverable early, then improve — pairs well with #1 and #3.

### 11. Rubric-category self-prompt (without leakage)
Prompt the model to enumerate the *categories* a partner would check (facts, each issue +
severity + exposure + recommendation, deadlines, citations, required sections, formatting) and
self-verify coverage — generalizing the all-pass structure without seeing the actual rubric.

### 12. Deliverable schema enforcement
For xlsx deliverables (39 tasks) ensure a real spreadsheet (openpyxl) with expected
columns/structure; for docx ensure headings/tables the criteria expect (severity tables, issue
sections).

## Suggested manual sequence
1. #1 completion gate (deliverable-aware) → biggest fixable failure.
2. + #2 file-format pipeline.
3. + #3 revise-after-check.
4. #6 size-gated compaction (test specifically on XL/`dev` large tasks + the 1.58M task).
5. #4/#5 coverage + structured analysis.
6. #9 web search on the `research` slice only.

Measure each on `dev`; promote the best combination, then hand the strongest ideas + observed
failure modes to `meta_harness.py` so the proposer can refine/combine them on `search`.
