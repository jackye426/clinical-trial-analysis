"""
Fetch one or more trials from ClinicalTrials.gov and save them.

Usage:
    # Fetch a single trial by NCT ID
    python scripts/fetch_trial.py --id NCT04280497

    # Search and fetch (shows results, prompts before saving)
    python scripts/fetch_trial.py --search "type 2 diabetes" --phase PHASE3 --limit 5

    # Fetch a list of NCT IDs from a file (one per line)
    python scripts/fetch_trial.py --batch ids.txt
"""
from __future__ import annotations
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent.parent / "env")

from src.fetcher import fetch_study, search_studies, fetch_batch
from src.mapper import map_ctgov_to_trial
from src.validator import validate_trial
from src.storage import save_trial

try:
    from rich.console import Console
    from rich.table import Table
    console = Console()
except ImportError:
    console = None


def _print(msg, style=None):
    if console:
        console.print(msg, style=style)
    else:
        print(msg)


def _process_and_save(raw: dict, dry_run: bool = False) -> bool:
    """Map, validate, optionally save. Returns True on success."""
    try:
        trial = map_ctgov_to_trial(raw)
    except Exception as e:
        _print(f"[red]Mapping error: {e}[/red]" if console else f"Mapping error: {e}")
        return False

    result = validate_trial(trial)

    for w in result.warnings:
        _print(f"  [yellow]warn:[/yellow] {w}" if console else f"  warn: {w}")
    for e in result.errors:
        _print(f"  [red]error:[/red] {e}" if console else f"  error: {e}")

    if dry_run:
        _print(f"  [dim]dry-run — not saved[/dim]" if console else "  dry-run — not saved")
        return True

    if not result.valid:
        _print(f"  [red]Skipped (validation errors)[/red]" if console else "  Skipped (validation errors)")
        return False

    path = save_trial(trial)
    _print(f"  [green]Saved:[/green] {path}" if console else f"  Saved: {path}")
    return True


def cmd_id(nct_id: str, dry_run: bool):
    _print(f"\nFetching {nct_id}...")
    raw = fetch_study(nct_id)
    _process_and_save(raw, dry_run=dry_run)


def cmd_search(query: str, phase: str | None, limit: int, dry_run: bool):
    _print(f"\nSearching: '{query}'" + (f" phase={phase}" if phase else ""))
    resp = search_studies(query=query, phase=phase, page_size=min(limit, 20))
    studies = resp.get("studies", [])

    if not studies:
        _print("No results.", style="yellow")
        return

    if console:
        table = Table(title=f"Results ({len(studies)})", show_lines=True)
        table.add_column("NCT ID")
        table.add_column("Title", max_width=60)
        table.add_column("Phase")
        table.add_column("Status")
        for s in studies:
            proto = s.get("protocolSection", {})
            ident = proto.get("identificationModule", {})
            status = proto.get("statusModule", {})
            design = proto.get("designModule", {})
            table.add_row(
                ident.get("nctId", ""),
                ident.get("briefTitle", "")[:60],
                ", ".join(design.get("phases", [])),
                status.get("overallStatus", ""),
            )
        console.print(table)
    else:
        for s in studies:
            proto = s.get("protocolSection", {})
            ident = proto.get("identificationModule", {})
            print(f"  {ident.get('nctId')} — {ident.get('briefTitle', '')[:70]}")

    if not dry_run:
        answer = input(f"\nSave all {len(studies)} trials? [y/N] ").strip().lower()
        if answer != "y":
            _print("Aborted.", style="yellow")
            return

    saved = 0
    for s in studies:
        proto = s.get("protocolSection", {})
        nct_id = proto.get("identificationModule", {}).get("nctId", "?")
        _print(f"\n{nct_id}:")
        if _process_and_save(s, dry_run=dry_run):
            saved += 1

    _print(f"\nDone. {saved}/{len(studies)} saved.")


def cmd_batch(ids_file: str, dry_run: bool):
    ids = [line.strip() for line in Path(ids_file).read_text().splitlines() if line.strip()]
    _print(f"\nBatch fetch: {len(ids)} IDs")
    raws = fetch_batch(ids)
    saved = 0
    for raw in raws:
        proto = raw.get("protocolSection", {})
        nct_id = proto.get("identificationModule", {}).get("nctId", "?")
        _print(f"\n{nct_id}:")
        if _process_and_save(raw, dry_run=dry_run):
            saved += 1
    _print(f"\nDone. {saved}/{len(ids)} saved.")


def main():
    parser = argparse.ArgumentParser(description="Fetch trials from ClinicalTrials.gov")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--id", help="Fetch a single trial by NCT ID")
    group.add_argument("--search", help="Search term")
    group.add_argument("--batch", help="Path to file with one NCT ID per line")
    parser.add_argument("--phase", help="Phase filter for search, e.g. PHASE3")
    parser.add_argument("--limit", type=int, default=10, help="Max results for --search (default 10)")
    parser.add_argument("--dry-run", action="store_true", help="Parse and validate without saving")
    args = parser.parse_args()

    if args.id:
        cmd_id(args.id, dry_run=args.dry_run)
    elif args.search:
        cmd_search(args.search, phase=args.phase, limit=args.limit, dry_run=args.dry_run)
    elif args.batch:
        cmd_batch(args.batch, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
