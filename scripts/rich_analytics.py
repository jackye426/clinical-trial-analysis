from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from rich.console import Console


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _iter_trial_json(trials_dir: Path):
    for fp in sorted(trials_dir.glob("NCT*.json")):
        yield fp, _read_json(fp)


def _safe_str(x: Any) -> str | None:
    if isinstance(x, str):
        s = x.strip()
        return s or None
    return None


def _safe_int(x: Any) -> int | None:
    if isinstance(x, int):
        return x
    if isinstance(x, str) and x.strip().isdigit():
        return int(x.strip())
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Analytics on rich CT.gov trials subset.")
    parser.add_argument(
        "--trials-dir",
        default=str(Path("data") / "rich_trials"),
        help="Directory of rich trial JSON (default: data/rich_trials).",
    )
    parser.add_argument(
        "--outdir",
        default=str(Path("data") / "analytics"),
        help="Output directory (default: data/analytics).",
    )
    args = parser.parse_args()

    trials_dir = Path(args.trials_dir)
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    console = Console()
    console.print(f"[bold]Rich analytics[/bold] input={trials_dir.resolve()}")

    n_trials = 0
    by_status = Counter()
    biggest_loss_stage = Counter()
    dropout_category = Counter()
    dropout_by_stage = defaultdict(Counter)
    stopped_reason_text_missing = 0
    stopped_reason_text_present = 0
    stopped_why_category = Counter()

    completion_rates = []

    # Completed-only (within rich trials)
    completed_n = 0
    completed_dropout_category = Counter()
    completed_completion_rates = []
    completed_enrolled = []
    completed_completed = []

    for _, t in _iter_trial_json(trials_dir):
        n_trials += 1

        status = _safe_str(t.get("ctgov_status", {}).get("overall_status")) or "unknown"
        by_status[status] += 1

        dmetrics = t.get("derived_metrics", {}) if isinstance(t.get("derived_metrics"), dict) else {}
        bls = _safe_str(dmetrics.get("biggest_loss_stage")) or "unknown"
        biggest_loss_stage[bls] += 1

        cr = dmetrics.get("completion_rate")
        if isinstance(cr, (int, float)):
            completion_rates.append(float(cr))

        # Dropout reasons (stage-attached)
        dr = t.get("dropout_reasons")
        if isinstance(dr, list):
            for r in dr:
                if not isinstance(r, dict):
                    continue
                stage = _safe_str(r.get("stage")) or "unknown"
                cat = _safe_str(r.get("category")) or "unknown"
                cnt = _safe_int(r.get("count")) or 0
                dropout_category[cat] += cnt if cnt > 0 else 1
                dropout_by_stage[stage][cat] += cnt if cnt > 0 else 1
                if status == "COMPLETED":
                    completed_dropout_category[cat] += cnt if cnt > 0 else 1

        # Stopped trials reason (whyStopped)
        why = _safe_str(t.get("ctgov_status", {}).get("why_stopped"))
        if status in {"TERMINATED", "WITHDRAWN"}:
            if why:
                stopped_reason_text_present += 1
            else:
                stopped_reason_text_missing += 1

            # If the per-trial JSON already carries a category, use it. Otherwise, unknown.
            cat = _safe_str(t.get("ctgov_status", {}).get("why_stopped_category")) or "unknown"
            stopped_why_category[cat] += 1

        # Completed-only counts/rates
        if status == "COMPLETED":
            completed_n += 1
            if isinstance(cr, (int, float)):
                completed_completion_rates.append(float(cr))
            fc = t.get("funnel_counts", {}) if isinstance(t.get("funnel_counts"), dict) else {}
            en = _safe_int(fc.get("enrolled"))
            co = _safe_int(fc.get("completed"))
            if en is not None:
                completed_enrolled.append(en)
            if co is not None:
                completed_completed.append(co)

    def _mean(xs: list[float]) -> float | None:
        if not xs:
            return None
        return sum(xs) / len(xs)

    summary = {
        "n_trials": n_trials,
        "by_overall_status": dict(by_status.most_common()),
        "biggest_loss_stage": dict(biggest_loss_stage.most_common()),
        "dropout_category_counts": dict(dropout_category.most_common()),
        "completed_only": {
            "n_trials": completed_n,
            "completion_rate": {
                "n_with_value": len(completed_completion_rates),
                "mean": _mean(completed_completion_rates),
            },
            "enrolled": {
                "n_with_value": len(completed_enrolled),
                "mean": _mean([float(x) for x in completed_enrolled]) if completed_enrolled else None,
            },
            "completed": {
                "n_with_value": len(completed_completed),
                "mean": _mean([float(x) for x in completed_completed]) if completed_completed else None,
            },
            "dropout_category_counts": dict(completed_dropout_category.most_common()),
        },
        "stopped": {
            "n_stopped": int(by_status.get("TERMINATED", 0) + by_status.get("WITHDRAWN", 0)),
            "why_stopped_text_present": stopped_reason_text_present,
            "why_stopped_text_missing": stopped_reason_text_missing,
            "why_stopped_category": dict(stopped_why_category.most_common()),
        },
        "completion_rate": {
            "n_with_value": len(completion_rates),
            "mean": _mean(completion_rates),
        },
    }

    (outdir / "rich_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Write CSV: biggest loss stage distribution
    with (outdir / "rich_biggest_loss_stage.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["biggest_loss_stage", "n_trials"])
        for k, v in biggest_loss_stage.most_common():
            w.writerow([k, v])

    # Write CSV: dropout categories by stage
    with (outdir / "rich_dropout_by_stage.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["stage", "category", "count"])
        for stage, ctr in sorted(dropout_by_stage.items()):
            for cat, cnt in ctr.most_common():
                w.writerow([stage, cat, cnt])

    console.print(f"[bold]Wrote[/bold] {outdir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

