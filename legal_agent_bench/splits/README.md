# LAB Splits — design and decisions

This directory defines the frozen train/test split used throughout `legal_agent_bench`.
The committed `lab_split.json` (explicit task-id lists) is the **reproducibility contract**;
`task_profile.json` is the cached per-task profile it was built from; `build_profile.py` and
`build_split.py` regenerate them.

## Why this exists (and why it's an approximation)

Harvey's actual train/test split for the Baseten post-training work is **not published**. The
blog only states they "leveraged the public LAB tasks and created a hold-out test set that is
distributionally similar to the training set." So we cannot reproduce their split — we build a
documented, seeded **approximation** over the 1,251 public tasks (pinned to harvey-labs commit
`38936c4`).

## The four... three splits, and what each is for

| split | size | role | how it's built |
|---|---:|---|---|
| `test` | 100 | **held-out** final reporting; never seen during optimization | proportional-by-area + coverage floors |
| `search` | 200 | **optimization set** the meta-harness iterates on (frontier chosen here) | coverage floors + proportional-area, **over-weighted toward large tasks** |
| `dev` | 24 | fast-iteration / smoke subset of `search` | **one task per practice area**, balanced over work_type/context/criteria |

All three use the **same procedure** — forced inclusions + ≥1/area + the multi-dimensional
proportional fill — `search`/`dev` just with more leeway (looser forces; `search` over-weights
large; `dev` is one-per-area). `test` is disjoint from `search`; `dev ⊂ search`. (`bringup` was
removed — `dev` is now the smoke set.)

The split sizes are **free knobs**, not fixed by a percentage: because we *force* coverage rather
than sample purely proportionally, size is decoupled from the 5% rule. Lower bound ≈ 40 (enough to
satisfy the forced coverage); upper bound is the task pool.

## Decisions

### 1. `test` follows the global distribution across multiple dimensions
`test` must be an **unbiased estimate** of real-world performance, so a multi-dimensional
deficit-scoring fill (`fill_to_proportions`) jointly drives **practice area, work_type,
criteria-bucket, and xlsx-source** toward their global fractions after the forced picks (each step
adds the task that most reduces the summed per-dimension deficit). This keeps area, work_type, and
rubric-size distributions all close to global (see `scripts/dimension_stats.py` for the all-vs-test
overview). We do **not** over-weight rare/hard cells in the aggregate — that would distort the
headline — beyond minimum floors that keep them *measurable*, reported as separate slices.

### 2. `search` deliberately over-weights large/hard tasks
`search` is a **training signal**, not an unbiased estimate: the meta-harness optimizes the average
on it, so to make it discover context-handling wins we over-represent large-context tasks
(XL ≈ 40% vs ~25% natural) and keep higher research/file-type floors. Biasing `search` is good;
biasing `test` is misleading.

### 3. Coverage floors + forced hard extremes (so hard regimes are exercised)
`test` is forced to contain, at minimum: every one of the 24 practice areas; all work types incl.
the rare `research`; xlsx-deliverable and pptx-source tasks. It also force-includes the **hard
extremes**: the single **>1M-token matter**, every **very-many-deliverable** task (≥5 deliverables,
incl. the 11-deliverable one), and the **highest-criteria** tasks (≥150 criteria, incl. the global
max ~194), plus a few 3–4-deliverable tasks. Use `scripts/dimension_stats.py` to audit coverage.

### 4. Context size is measured by parsed tokens, not document count
Document count is a poor proxy: the largest matter (`funds-asset-management/respond-to-comment-memo`,
~1.58M tokens) has only 10 documents, while a 55-document task is ~121k tokens (per-doc density
varies ~20×). So `build_profile.py` parses every task once (cached in `task_profile.json`) and we
bucket by **token quartiles** (S/M/L/XL).

### 5. Force-include the >1M-token matter in `test`
It exceeds DeepSeek-V4-Pro's ~1M context window, so the vanilla harness will overflow and score ~0
on it — the key stress case motivating context compaction. It was in no split before. **Report it
separately**, since it drags the pooled `test` number down by ~1–1.5 points and isn't representative
of typical matters.

### 6. `dev` = one task per practice area, context-bucket-spread
A 24-task set that sees every area once and spans S/M/L/XL context sizes — cheap to run each
iteration while still exercising small *and* large matters (so compaction-style changes show signal
during development).

### 7. Reproducibility
`lab_split.json` stores the explicit task-id lists, the seed (`20260611`), the pinned source commit,
and the token-quartile edges. `build_split.py` refuses to overwrite it without `--force`. The cached
`task_profile.json` lets the split be rebuilt without re-parsing all documents.

## Regenerating

```bash
uv run python splits/build_profile.py          # once: parse all tasks -> task_profile.json (~15 min)
uv run python splits/build_split.py --force    # rebuild lab_split.json from the profile
```

Edit the size / floor constants at the top of `build_split.py` to change the design.
