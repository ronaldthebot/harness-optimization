"""Profile every LAB task (features + real parsed token estimate) into a cache.

One-time, CPU-only pass. Writes splits/task_profile.json: per-task practice area,
work_type, document count, file-type flags, #criteria, #deliverables, deliverable
types, total bytes, and an estimated context-token count (parsed text / 4). The
split builder reads this so context-size stratification uses ground truth, not
the (poorly-correlated) document count.

    uv run python splits/build_profile.py
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _vendor
from joblib import Parallel, delayed
from tqdm import tqdm

TASKS_ROOT = _vendor.BENCH_ROOT / "tasks"
PARSE_DOC = _vendor.VENDOR_ROOT / "sandbox" / "parsers" / "parse_doc.py"
OUT = Path(__file__).resolve().parent / "task_profile.json"
PARSEABLE = {".docx", ".pdf", ".pptx", ".xlsx"}
TEXT_EXT = {".eml", ".txt", ".md", ".csv", ".json", ".html"}


def profile(cfg_path: Path) -> dict:
    task_id = str(cfg_path.parent.relative_to(TASKS_ROOT)).replace("\\", "/")
    cfg = json.loads(cfg_path.read_text())
    docs_dir = cfg_path.parent / "documents"
    docs = [p for p in docs_dir.rglob("*") if p.is_file()] if docs_dir.exists() else []
    exts: dict[str, int] = {}
    total_bytes = 0
    chars = 0
    for p in docs:
        ext = p.suffix.lower()
        exts[ext] = exts.get(ext, 0) + 1
        total_bytes += p.stat().st_size
        if ext in PARSEABLE:
            try:
                r = subprocess.run(
                    [sys.executable, str(PARSE_DOC), ext[1:], str(p)],
                    capture_output=True, text=True, timeout=240,
                )
                if r.returncode == 0:
                    chars += len(r.stdout)
            except subprocess.SubprocessError:
                pass
        elif ext in TEXT_EXT or ext == "":
            try:
                chars += len(p.read_text(errors="replace"))
            except OSError:
                pass
    deliv = list(cfg.get("deliverables", {}).keys())
    deliv_exts = sorted({Path(d).suffix.lower() for d in deliv})
    return {
        "id": task_id,
        "area": task_id.split("/")[0],
        "work_type": cfg.get("work_type", "unknown"),
        "n_docs": len(docs),
        "exts": exts,
        "has_xlsx_src": ".xlsx" in exts,
        "has_pptx_src": ".pptx" in exts,
        "has_eml": ".eml" in exts,
        "est_tokens": chars // 4,
        "total_bytes": total_bytes,
        "n_criteria": len(cfg.get("criteria", [])),
        "n_deliverables": len(deliv),
        "deliverable_exts": deliv_exts,
        "has_xlsx_deliverable": ".xlsx" in deliv_exts,
    }


def main() -> None:
    cfgs = sorted(TASKS_ROOT.rglob("task.json"))
    print(f"profiling {len(cfgs)} tasks (parsing documents for token estimates)...")
    rows = Parallel(n_jobs=8, backend="threading", return_as="generator")(
        delayed(profile)(c) for c in cfgs
    )
    rows = list(tqdm(rows, total=len(cfgs), desc="profile"))
    OUT.write_text(json.dumps(rows, indent=2))
    toks = sorted(r["est_tokens"] for r in rows)
    n = len(toks)
    q = lambda p: toks[min(n - 1, int(p * n))]
    print(f"\nwrote {OUT}  ({n} tasks)")
    print(f"token quartiles: q25={q(0.25):,}  q50={q(0.50):,}  q75={q(0.75):,}  max={toks[-1]:,}")
    print(f">1M-token tasks: {sum(1 for t in toks if t > 1_000_000)}")


if __name__ == "__main__":
    main()
