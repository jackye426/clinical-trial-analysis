from __future__ import annotations

import argparse
import json
import random
import shutil
from collections import defaultdict
from pathlib import Path
from typing import Any

from rich.console import Console


def _iter_ndjson(path: Path):
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            yield json.loads(line)


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Select a gold curation set (30–50 trials).")
    parser.add_argument(
        "--rich-index",
        default=str(Path("data") / "rich_trials_index.ndjson"),
        help="Rich trials index (default: data/rich_trials_index.ndjson).",
    )
    parser.add_argument(
        "--rich-dir",
        default=str(Path("data") / "rich_trials"),
        help="Directory with rich per-trial JSON (default: data/rich_trials).",
    )
    parser.add_argument(
        "--outdir",
        default=str(Path("data") / "gold_trials"),
        help="Output directory for gold trial JSON copies (default: data/gold_trials).",
    )
    parser.add_argument(
        "--index-out",
        default=str(Path("data") / "gold_trials_index.ndjson"),
        help="Output gold index NDJSON (default: data/gold_trials_index.ndjson).",
    )
    parser.add_argument("--n", type=int, default=40, help="Gold set size (default: 40).")
    parser.add_argument("--seed", type=int, default=1337, help="Random seed.")
    args = parser.parse_args()

    n = max(1, int(args.n))
    rng = random.Random(int(args.seed))

    rich_index = Path(args.rich_index)
    rich_dir = Path(args.rich_dir)
    outdir = Path(args.outdir)
    index_out = Path(args.index_out)
    outdir.mkdir(parents=True, exist_ok=True)
    index_out.parent.mkdir(parents=True, exist_ok=True)

    # Load rich index rows
    rows = [r for r in _iter_ndjson(rich_index) if isinstance(r, dict)]
    if not rows:
        raise SystemExit(f"No rows found in {rich_index}")

    # Stratify by overall_status and (if present) why_stopped_category in the trial JSON
    buckets: dict[str, list[str]] = defaultdict(list)  # bucket -> [trial_id]
    for r in rows:
        tid = r.get("trial_id")
        if not isinstance(tid, str) or not tid.startswith("NCT"):
            continue
        trial_path = rich_dir / f"{tid}.json"
        if not trial_path.exists():
            continue
        t = _read_json(trial_path)
        status = (t.get("ctgov_status", {}) or {}).get("overall_status") or "unknown"
        status = str(status)
        cat = (t.get("ctgov_status", {}) or {}).get("why_stopped_category") or "none"
        cat = str(cat)
        bucket = f"{status}__{cat}"
        buckets[bucket].append(tid)

    # Target composition:
    # - keep a meaningful slice of COMPLETED
    # - ensure stopped trials include recruitment_failure when available
    completed = []
    recruitment_fail = []
    other_stopped = []

    for bucket, tids in buckets.items():
        if bucket.startswith("COMPLETED__"):
            completed.extend(tids)
        elif "__recruitment_failure" in bucket:
            recruitment_fail.extend(tids)
        elif bucket.startswith("TERMINATED__") or bucket.startswith("WITHDRAWN__"):
            other_stopped.extend(tids)

    rng.shuffle(completed)
    rng.shuffle(recruitment_fail)
    rng.shuffle(other_stopped)

    # Heuristic allocation for n=40:
    #  - 20 completed
    #  - 10 recruitment_failure stopped (if available)
    #  - 10 other stopped
    n_completed = min(len(completed), max(1, int(round(0.5 * n))))
    n_recruit = min(len(recruitment_fail), max(1, int(round(0.25 * n))))
    n_other = n - n_completed - n_recruit
    n_other = max(0, min(len(other_stopped), n_other))

    selected = completed[:n_completed] + recruitment_fail[:n_recruit] + other_stopped[:n_other]

    # If we came up short, fill from remaining rich trials.
    if len(selected) < n:
        remaining = [r.get("trial_id") for r in rows if isinstance(r.get("trial_id"), str)]
        remaining = [t for t in remaining if t.startswith("NCT") and t not in set(selected)]
        rng.shuffle(remaining)
        for tid in remaining:
            trial_path = rich_dir / f"{tid}.json"
            if not trial_path.exists():
                continue
            selected.append(tid)
            if len(selected) >= n:
                break

    selected = selected[:n]

    # Copy + write index
    kept_rows = []
    for tid in selected:
        src = rich_dir / f"{tid}.json"
        dst = outdir / f"{tid}.json"
        shutil.copyfile(src, dst)
        kept_rows.append({"trial_id": tid})

    with index_out.open("w", encoding="utf-8") as f:
        for row in kept_rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    console = Console()
    console.print(f"[bold]Gold set selected[/bold] n={len(selected)} seed={args.seed}")
    console.print(f"[bold]Wrote[/bold] {index_out.resolve()}")
    console.print(f"[bold]Copied[/bold] JSON files to {outdir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

