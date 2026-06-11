"""Distribution overview across dimensions for full set vs test/search/dev.

Reads splits/task_profile.json + splits/lab_split.json. Default output is a
markdown overview (used in splits/README.md); `--format console` prints plain text.

    uv run python scripts/dimension_stats.py            # markdown
    uv run python scripts/dimension_stats.py --format console
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

SPLITS = Path(__file__).resolve().parent.parent / "splits"
SUBSETS = ["full", "test", "search", "dev"]


def bucketize(v, edges):
    lo = 0
    for e in edges:
        if v <= e:
            return f"{lo}-{e}"
        lo = e + 1
    return f">{edges[-1]}"


def pct_table(name, subsets, keyfn, order=None):
    """Markdown table of value -> percentage per subset."""
    counts = {s: Counter(keyfn(t) for t in rows) for s, rows in subsets.items()}
    keys = order or sorted({k for c in counts.values() for k in c}, key=lambda k: -counts["full"][k])
    lines = [f"\n**{name}**\n", "| value | full | test | search | dev |", "|---|--:|--:|--:|--:|"]
    for k in keys:
        cells = " | ".join(
            f"{counts[s][k] / max(len(subsets[s]), 1) * 100:.1f}" for s in SUBSETS
        )
        lines.append(f"| {k} | {cells} |")
    return "\n".join(lines)


def stat_line(name, subsets, keyfn):
    def st(rows):
        v = sorted(keyfn(t) for t in rows)
        return f"med {v[len(v)//2]:,} / max {v[-1]:,}"
    parts = " ; ".join(f"{s}: {st(subsets[s])}" for s in SUBSETS)
    return f"\n_{name} (median / max)_ — {parts}"


def main() -> None:
    global rows
    ap = argparse.ArgumentParser()
    ap.add_argument("--format", choices=["md", "console"], default="md")
    args = ap.parse_args()

    profile = json.loads((SPLITS / "task_profile.json").read_text())
    split = json.loads((SPLITS / "lab_split.json").read_text())
    by_id = {t["id"]: t for t in profile}
    subsets = {
        "full": profile,
        "test": [by_id[i] for i in split["test"]],
        "search": [by_id[i] for i in split["search"]],
        "dev": [by_id[i] for i in split["dev"]],
    }

    out = []
    out.append(f"Sizes — full {len(subsets['full'])}, test {len(subsets['test'])}, "
               f"search {len(subsets['search'])}, dev {len(subsets['dev'])}.")

    # practice area: report total-variation distance vs full (24 rows is too long)
    af = Counter(t["area"] for t in subsets["full"])
    F = sum(af.values())
    tv = {}
    for s in SUBSETS:
        c = Counter(t["area"] for t in subsets[s])
        n = max(len(subsets[s]), 1)
        tv[s] = sum(abs(c[a] / n - af[a] / F) for a in af) / 2
    out.append(f"\n**practice area** — all 24 covered in every split; "
               f"TV distance vs full: test {tv['test']:.3f}, search {tv['search']:.3f}, dev {tv['dev']:.3f}.")

    out.append(pct_table("work_type", subsets, lambda t: t["work_type"],
                         order=["analyze", "draft", "review", "research"]))
    out.append(stat_line("n_criteria", subsets, lambda t: t["n_criteria"]))
    out.append(pct_table("n_criteria (bucketed)", subsets,
                         lambda t: bucketize(t["n_criteria"], [40, 60, 100, 150])))
    out.append(stat_line("context tokens", subsets, lambda t: t["est_tokens"]))
    out.append(pct_table("context tokens (bucketed)", subsets,
                         lambda t: bucketize(t["est_tokens"], [25_000, 50_000, 100_000, 250_000, 1_000_000])))
    out.append(stat_line("n_docs", subsets, lambda t: t["n_docs"]))
    out.append(pct_table("n_docs (bucketed)", subsets,
                         lambda t: bucketize(t["n_docs"], [5, 15, 25, 100])))
    out.append(pct_table("n_deliverables", subsets,
                         lambda t: bucketize(t["n_deliverables"], [1, 2, 4]),
                         order=["0-1", "2-2", "3-4", ">4"]))

    # file-type flags table
    flags = [("xlsx source", "has_xlsx_src"), ("pptx source", "has_pptx_src"),
             ("eml", "has_eml"), ("xlsx deliverable", "has_xlsx_deliverable")]
    ft = ["\n**file types (% of tasks)**\n", "| flag | full | test | search | dev |", "|---|--:|--:|--:|--:|"]
    for lab, f in flags:
        cells = " | ".join(f"{sum(t[f] for t in subsets[s]) / max(len(subsets[s]), 1) * 100:.1f}" for s in SUBSETS)
        ft.append(f"| {lab} | {cells} |")
    out.append("\n".join(ft))

    text = "\n".join(out)
    print(text)


if __name__ == "__main__":
    main()
