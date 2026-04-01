"""Read/write trials as JSON files with a central index."""
from __future__ import annotations
import json
from pathlib import Path
from typing import Optional
from .schema import Trial

DATA_DIR = Path(__file__).parent.parent / "data" / "trials"
INDEX_PATH = Path(__file__).parent.parent / "data" / "index.json"


def _ensure_dirs():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)


def save_trial(trial: Trial) -> Path:
    _ensure_dirs()
    path = DATA_DIR / f"{trial.trial_id}.json"
    path.write_text(trial.model_dump_json(indent=2), encoding="utf-8")
    _update_index(trial)
    return path


def load_trial(trial_id: str) -> Trial:
    path = DATA_DIR / f"{trial_id}.json"
    if not path.exists():
        raise FileNotFoundError(f"No trial found for id: {trial_id}")
    return Trial.model_validate_json(path.read_text(encoding="utf-8"))


def list_trials() -> list[dict]:
    if not INDEX_PATH.exists():
        return []
    return json.loads(INDEX_PATH.read_text(encoding="utf-8"))


def _update_index(trial: Trial):
    entries = list_trials()
    entry = {
        "trial_id": trial.trial_id,
        "title": trial.title,
        "indication": trial.indication,
        "phase": trial.phase,
        "year": trial.year,
        "primary_failure_node": trial.primary_failure_node,
        "failure_type": trial.failure_type,
        "predictable_upstream": trial.predictable_upstream,
        "enrollment_over_interest": trial.derived.enrollment_over_interest,
    }
    entries = [e for e in entries if e["trial_id"] != trial.trial_id]
    entries.append(entry)
    entries.sort(key=lambda e: e["trial_id"])
    INDEX_PATH.write_text(json.dumps(entries, indent=2), encoding="utf-8")


def delete_trial(trial_id: str) -> bool:
    path = DATA_DIR / f"{trial_id}.json"
    if not path.exists():
        return False
    path.unlink()
    entries = [e for e in list_trials() if e["trial_id"] != trial_id]
    INDEX_PATH.write_text(json.dumps(entries, indent=2), encoding="utf-8")
    return True
