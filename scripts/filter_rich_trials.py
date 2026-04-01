from __future__ import annotations

import argparse
import json
import shutil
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


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Filter to trials with CT.gov participant flow (rich trials)."
    )
    parser.add_argument(
        "--index-in",
        default=str(Path("data") / "trials_index.ndjson"),
        help="Input index NDJSON (default: data/trials_index.ndjson).",
    )
    parser.add_argument(
        "--trials-dir",
        default=str(Path("data") / "trials"),
        help="Directory containing per-trial JSON (default: data/trials).",
    )
    parser.add_argument(
        "--out-dir",
        default=str(Path("data") / "rich_trials"),
        help="Output directory for rich trial JSON copies (default: data/rich_trials).",
    )
    parser.add_argument(
        "--index-out",
        default=str(Path("data") / "rich_trials_index.ndjson"),
        help="Output index NDJSON path (default: data/rich_trials_index.ndjson).",
    )
    parser.add_argument(
        "--copy",
        action="store_true",
        help="Copy trial JSON files into out-dir (default: off; writes index only).",
    )
    args = parser.parse_args()

    index_in = Path(args.index_in)
    trials_dir = Path(args.trials_dir)
    out_dir = Path(args.out_dir)
    index_out = Path(args.index_out)

    out_dir.mkdir(parents=True, exist_ok=True)
    index_out.parent.mkdir(parents=True, exist_ok=True)

    console = Console()
    console.print("[bold]Filtering rich trials[/bold] (has_participant_flow=true)")

    kept: list[dict[str, Any]] = []
    for row in _iter_ndjson(index_in):
        if not isinstance(row, dict):
            continue
        if row.get("has_participant_flow") is True:
            kept.append(row)

    with index_out.open("w", encoding="utf-8") as f:
        for row in kept:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    copied = 0
    missing = 0
    if args.copy:
        for row in kept:
            tid = row.get("trial_id")
            if not isinstance(tid, str) or not tid.startswith("NCT"):
                continue
            src = trials_dir / f"{tid}.json"
            dst = out_dir / f"{tid}.json"
            if not src.exists():
                missing += 1
                continue
            shutil.copyfile(src, dst)
            copied += 1

    console.print(f"[bold]Kept[/bold] {len(kept)} trials")
    console.print(f"[bold]Wrote[/bold] {index_out.resolve()}")
    if args.copy:
        console.print(f"[bold]Copied[/bold] {copied} JSON files to {out_dir.resolve()}")
        if missing:
            console.print(f"[yellow]Missing[/yellow] {missing} source trial JSON files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

