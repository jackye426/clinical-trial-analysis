from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from rich.console import Console


def _read_ndjson(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Summarize terminated/withdrawn reasons.")
    parser.add_argument(
        "--stopped",
        default=str(Path("data") / "ctgov" / "terminated_withdrawn.ndjson"),
        help="NDJSON file from ctgov_batch_load.py (default: data/ctgov/terminated_withdrawn.ndjson).",
    )
    parser.add_argument(
        "--out",
        default=str(Path("data") / "ctgov" / "terminated_withdrawn_summary.json"),
        help="Output summary JSON path (default: data/ctgov/terminated_withdrawn_summary.json).",
    )
    args = parser.parse_args()

    stopped_path = Path(args.stopped)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    rows = _read_ndjson(stopped_path)

    by_status = Counter()
    by_category = Counter()
    missing_why = 0

    for r in rows:
        status = r.get("overall_status") or "unknown"
        by_status[str(status)] += 1
        cat = r.get("why_stopped_category") or "unknown"
        by_category[str(cat)] += 1
        if not r.get("why_stopped"):
            missing_why += 1

    summary = {
        "n_rows": len(rows),
        "missing_why_stopped": missing_why,
        "by_overall_status": dict(by_status.most_common()),
        "by_why_stopped_category": dict(by_category.most_common()),
    }

    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    console = Console()
    console.print(f"[bold]Wrote[/bold] {out_path.resolve()}")
    console.print("[bold]Top categories[/bold]")
    for k, v in by_category.most_common(10):
        console.print(f"- {k}: {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

