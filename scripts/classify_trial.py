"""
Classify one or all unclassified trials using Claude.

Usage:
    python scripts/classify_trial.py --id NCT04280497
    python scripts/classify_trial.py --all
    python scripts/classify_trial.py --all --model claude-haiku-4-5  # cheaper for bulk
"""
from __future__ import annotations
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent.parent / "env")

from src.classifier import classify_trial, MODEL
from src.storage import load_trial, save_trial, list_trials

try:
    from rich.console import Console
    from rich.panel import Panel
    console = Console()
except ImportError:
    console = None


def _print(msg, style=None):
    if console:
        console.print(msg, style=style)
    else:
        print(msg)


def _needs_classification(trial) -> bool:
    return trial.primary_failure_node is None or trial.primary_failure_node == "unknown"


def cmd_classify_one(trial_id: str, model: str, dry_run: bool):
    trial = load_trial(trial_id)

    if not _needs_classification(trial) and not dry_run:
        _print(f"[yellow]{trial_id} already classified ({trial.primary_failure_node}). Use --force to reclassify.[/yellow]" if console else f"{trial_id} already classified.")
        return

    _print(f"\nClassifying [bold]{trial_id}[/bold]..." if console else f"\nClassifying {trial_id}...")

    updated, reasoning = classify_trial(trial, model=model)

    if console:
        console.print(Panel(reasoning, title="Model reasoning", expand=False))
        console.print(f"  primary_failure_node:   [cyan]{updated.primary_failure_node}[/cyan]")
        console.print(f"  primary_failure_reason: [cyan]{updated.primary_failure_reason}[/cyan]")
        console.print(f"  failure_type:           [cyan]{updated.failure_type}[/cyan]")
        console.print(f"  predictable_upstream:   [cyan]{updated.predictable_upstream}[/cyan]")
        console.print(f"  intake_ownership:       [cyan]{updated.intake_ownership}[/cyan]")
        console.print(f"  recruitment_model:      [cyan]{updated.recruitment_model}[/cyan]")
        console.print(f"  value_opportunity:      [cyan]{updated.value_opportunity.category} / {updated.value_opportunity.strength}[/cyan]")
    else:
        print(f"  reasoning: {reasoning}")
        print(f"  primary_failure_node: {updated.primary_failure_node}")
        print(f"  failure_type: {updated.failure_type}")
        print(f"  predictable_upstream: {updated.predictable_upstream}")

    if not dry_run:
        save_trial(updated)
        _print(f"[green]Saved.[/green]" if console else "Saved.")
    else:
        _print("[dim]dry-run — not saved[/dim]" if console else "dry-run — not saved")


def cmd_classify_all(model: str, dry_run: bool, force: bool):
    entries = list_trials()
    if not entries:
        _print("No trials in index.", style="yellow")
        return

    targets = [
        e["trial_id"] for e in entries
        if force or not e.get("primary_failure_node") or e.get("primary_failure_node") == "unknown"
    ]

    if not targets:
        _print("All trials already classified.", style="green")
        return

    _print(f"\nClassifying {len(targets)} trial(s) with {model}...")

    done, failed = 0, 0
    for trial_id in targets:
        try:
            _print(f"\n[bold]{trial_id}[/bold]" if console else f"\n{trial_id}")
            trial = load_trial(trial_id)
            updated, reasoning = classify_trial(trial, model=model)

            _print(f"  → {updated.primary_failure_node} / {updated.failure_type} / upstream={updated.predictable_upstream}")

            if not dry_run:
                save_trial(updated)
            done += 1
        except Exception as e:
            _print(f"  [red]Error: {e}[/red]" if console else f"  Error: {e}")
            failed += 1

    _print(f"\nDone. {done} classified, {failed} failed." + (" (dry-run)" if dry_run else ""))


def main():
    parser = argparse.ArgumentParser(description="Classify trials with Claude")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--id", help="Classify a single trial by ID")
    group.add_argument("--all", action="store_true", help="Classify all unclassified trials")
    parser.add_argument("--model", default=MODEL, help=f"Model to use (default: {MODEL} / haiku)")
    parser.add_argument("--dry-run", action="store_true", help="Run without saving")
    parser.add_argument("--force", action="store_true", help="Reclassify already-classified trials")
    args = parser.parse_args()

    if args.id:
        cmd_classify_one(args.id, model=args.model, dry_run=args.dry_run)
    elif args.all:
        cmd_classify_all(model=args.model, dry_run=args.dry_run, force=args.force)


if __name__ == "__main__":
    main()
