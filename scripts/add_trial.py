"""
CLI to add or update a trial record from a JSON file or inline dict.

Usage:
    python scripts/add_trial.py --file path/to/trial.json
    python scripts/add_trial.py --id NCT12345678  (load existing for review)
    python scripts/add_trial.py --list            (show index)
"""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.schema import Trial
from src.validator import validate_trial
from src.storage import save_trial, load_trial, list_trials

try:
    from rich.console import Console
    from rich.table import Table
    from rich.json import JSON
    console = Console()
except ImportError:
    console = None


def _print(msg, style=None):
    if console:
        console.print(msg, style=style)
    else:
        print(msg)


def cmd_add(file_path: str):
    raw = json.loads(Path(file_path).read_text(encoding="utf-8"))
    trial = Trial.model_validate(raw)
    result = validate_trial(trial)

    if result.errors:
        _print("\n[bold red]Validation errors:[/bold red]" if console else "\nValidation errors:")
        for e in result.errors:
            _print(f"  • {e}", style="red")
        _print("Trial NOT saved.", style="red")
        sys.exit(1)

    if result.warnings:
        _print("\n[yellow]Warnings:[/yellow]" if console else "\nWarnings:")
        for w in result.warnings:
            _print(f"  • {w}", style="yellow")

    path = save_trial(trial)
    _print(f"\n[green]Saved:[/green] {path}" if console else f"\nSaved: {path}")

    if console:
        console.print("\n[bold]Derived metrics:[/bold]")
        console.print(JSON(trial.derived.model_dump_json(indent=2)))
    else:
        print("\nDerived metrics:")
        print(trial.derived.model_dump_json(indent=2))


def cmd_show(trial_id: str):
    trial = load_trial(trial_id)
    if console:
        console.print(JSON(trial.model_dump_json(indent=2)))
    else:
        print(trial.model_dump_json(indent=2))


def cmd_list():
    entries = list_trials()
    if not entries:
        _print("No trials in index.", style="yellow")
        return

    if console:
        table = Table(title="Trial Index", show_lines=True)
        for col in ["trial_id", "indication", "phase", "year", "primary_failure_node", "failure_type", "enrollment_over_interest"]:
            table.add_column(col, overflow="fold")
        for e in entries:
            table.add_row(*(str(e.get(c, "")) for c in ["trial_id", "indication", "phase", "year", "primary_failure_node", "failure_type", "enrollment_over_interest"]))
        console.print(table)
    else:
        for e in entries:
            print(e)


def main():
    parser = argparse.ArgumentParser(description="Clinical Trial Funnel CLI")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--file", help="Path to trial JSON file to add/update")
    group.add_argument("--id", help="Show a saved trial by ID")
    group.add_argument("--list", action="store_true", help="List all trials in index")
    args = parser.parse_args()

    if args.file:
        cmd_add(args.file)
    elif args.id:
        cmd_show(args.id)
    elif args.list:
        cmd_list()


if __name__ == "__main__":
    main()
