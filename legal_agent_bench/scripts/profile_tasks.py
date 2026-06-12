"""Profile all LAB tasks to inform split stratification.

Cheap pass over every task.json + documents/ dir: practice area, work_type,
#documents, file-type mix, total document bytes, #criteria, #deliverables and
deliverable file types. Then parse the largest-by-bytes tasks to estimate actual
context tokens (to find the >1M-token matters).

    uv run python scripts/profile_tasks.py --parse-top 20
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _vendor
from joblib import Parallel, delayed

TASKS_ROOT = _vendor.BENCH_ROOT / "tasks"
PARSE_DOC = _vendor.VENDOR_ROOT / "sandbox" / "parsers" / "parse_doc.py"
PARSEABLE = {".docx", ".pdf", ".pptx", ".xlsx"}
TEXT_EXT = {".eml", ".txt", ".md", ".csv", ".json", ".html"}


def profile_task(cfg_path: Path) -> dict:
    task_id = str(cfg_path.parent.relative_to(TASKS_ROOT)).replace("\\", "/")
    cfg = json.loads(cfg_path.read_text())
    docs_dir = cfg_path.parent / "documents"
    docs = [p for p in docs_dir.rglob("*") if p.is_file()] if docs_dir.exists() else []
    ext_counts = Counter(p.suffix.lower() for p in docs)
    total_bytes = sum(p.stat().st_size for p in docs)
    deliv = list(cfg.get("deliverables", {}).keys())
    return {
        "id": task_id,
        "area": task_id.split("/")[0],
        "work_type": cfg.get("work_type", "unknown"),
        "n_docs": len(docs),
        "exts": dict(ext_counts),
        "total_bytes": total_bytes,
        "n_criteria": len(cfg.get("criteria", [])),
        "n_deliverables": len(deliv),
        "deliverable_exts": sorted({Path(d).suffix.lower() for d in deliv}),
    }


def est_tokens(cfg_path: Path) -> int:
    docs_dir = cfg_path.parent / "documents"
    if not docs_dir.exists():
        return 0
    total_chars = 0
    for p in docs_dir.rglob("*"):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext in PARSEABLE:
            r = subprocess.run(
                [sys.executable, str(PARSE_DOC), ext[1:], str(p)],
                capture_output=True, text=True, timeout=180,
            )
            total_chars += len(r.stdout) if r.returncode == 0 else 0
        elif ext in TEXT_EXT or ext == "":
            try:
                total_chars += len(p.read_text(errors="replace"))
            except OSError:
                pass
    return total_chars // 4  # ~4 chars/token


def _bucket(n: int, edges: list[int]) -> str:
    lo = 0
    for e in edges:
        if n <= e:
            return f"{lo}-{e}"
        lo = e + 1
    return f">{edges[-1]}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parse-top", type=int, default=20, help="Parse the N largest-by-bytes tasks for token estimates")
    args = ap.parse_args()

    cfgs = sorted(TASKS_ROOT.rglob("task.json"))
    rows = Parallel(n_jobs=8, backend="threading")(delayed(profile_task)(c) for c in cfgs)
    print(f"profiled {len(rows)} tasks\n")

    def dist(transform):
        c = Counter(transform(r) for r in rows)
        return dict(sorted(c.items(), key=lambda kv: (str(type(kv[0])), kv[0]) if False else -kv[1]))

    print("== work_type ==");           [print(f"  {k:<12}{v}") for k, v in dist(lambda r: r["work_type"]).items()]
    print("\n== n_docs buckets ==");     [print(f"  {k:<10}{v}") for k, v in dist(lambda r: _bucket(r["n_docs"], [0,5,15,40,100])).items()]
    print("\n== total MB buckets ==");   [print(f"  {k:<10}{v}") for k, v in dist(lambda r: _bucket(r["total_bytes"]//1_000_000, [0,1,3,10,30])).items()]
    print("\n== n_criteria buckets =="); [print(f"  {k:<10}{v}") for k, v in dist(lambda r: _bucket(r["n_criteria"], [20,40,60,100])).items()]
    print("\n== n_deliverables ==");      [print(f"  {k:<6}{v}") for k, v in dist(lambda r: r["n_deliverables"]).items()]

    # file-type presence (how many tasks contain each extension)
    ext_present = Counter()
    for r in rows:
        for e in r["exts"]:
            ext_present[e] += 1
    print("\n== tasks containing each source file type ==")
    for e, n in ext_present.most_common():
        print(f"  {e or '(noext)':<8}{n}")

    # deliverable types
    dl = Counter()
    for r in rows:
        for e in r["deliverable_exts"]:
            dl[e] += 1
    print("\n== deliverable file types (tasks) ==")
    for e, n in dl.most_common():
        print(f"  {e or '(noext)':<8}{n}")

    # largest tasks by bytes, then parse top-N for real token estimates
    biggest = sorted(rows, key=lambda r: -r["total_bytes"])[: args.parse_top]
    print(f"\n== top {args.parse_top} tasks by document bytes (parsing for token estimate) ==")
    id_to_cfg = {str(c.parent.relative_to(TASKS_ROOT)).replace("\\", "/"): c for c in cfgs}
    toks = Parallel(n_jobs=6, backend="threading")(delayed(est_tokens)(id_to_cfg[r["id"]]) for r in biggest)
    for r, tk in sorted(zip(biggest, toks), key=lambda x: -x[1]):
        flag = "  <-- >1M tokens" if tk > 1_000_000 else ""
        print(f"  {tk:>9,} tok  {r['total_bytes']//1_000_000:>3}MB  {r['n_docs']:>3}docs  {r['id'][:60]}{flag}")


if __name__ == "__main__":
    main()
