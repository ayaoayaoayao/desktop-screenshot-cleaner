"""User feedback rule memory and dual-metric rollout tracker (v0.2).

Stores:
1. `<desktop>/.screenshot-cleaner-rules.json`:
   User corrections and standing preferences learned over time (e.g.,
   "Pricing pages under 72h -> ask", "Receipts with local PDF copy -> trash").
2. `<desktop>/.screenshot-trash/metrics.jsonl`:
   Per-run audit metrics tracking:
   - false_positives (mistakes corrected by user; target: 0)
   - ask_count (number of gray-zone questions asked; target: <= 2/run)
   Used to evaluate Week-1 shadow rollout readiness before switching to auto mode.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

from .trash import TRASH_DIR_NAME

RULES_FILENAME = ".screenshot-cleaner-rules.json"
METRICS_FILENAME = "metrics.jsonl"


def rules_path(desktop_dir: Path) -> Path:
    return desktop_dir / RULES_FILENAME


def metrics_path(desktop_dir: Path) -> Path:
    return desktop_dir / TRASH_DIR_NAME / METRICS_FILENAME


def load_rules(desktop_dir: Path) -> List[Dict]:
    path = rules_path(desktop_dir)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except json.JSONDecodeError:
        return []


def add_rule(
    desktop_dir: Path,
    rule: str,
    action: str,
    source_file: Optional[str] = None,
) -> Dict:
    """Append a deduplicated user correction rule."""
    if action not in {"trash", "keep", "keep_until", "ask"}:
        raise ValueError(f"Invalid rule action: {action}. Expected trash, keep, keep_until, or ask.")

    cleaned_rule = rule.strip()
    if not cleaned_rule:
        raise ValueError("Rule text cannot be empty.")

    existing = load_rules(desktop_dir)
    for item in existing:
        if item.get("rule") == cleaned_rule and item.get("action") == action:
            return item

    entry = {
        "id": f"rule-{len(existing) + 1:03d}",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "action": action,
        "rule": cleaned_rule,
        "source_file": source_file,
    }
    existing.append(entry)
    rules_path(desktop_dir).write_text(
        json.dumps(existing, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return entry


def record_metrics(
    desktop_dir: Path,
    mode: str,
    total_scanned: int,
    trash_count: int,
    keep_count: int,
    ask_count: int,
    false_positives: int = 0,
    notes: str = "",
    timestamp: Optional[datetime] = None,
) -> Dict:
    """Append one run's dual-metric evaluation entry to metrics.jsonl."""
    mpath = metrics_path(desktop_dir)
    mpath.parent.mkdir(parents=True, exist_ok=True)

    entry = {
        "timestamp": (timestamp or datetime.now()).isoformat(timespec="seconds"),
        "mode": mode,
        "total_scanned": total_scanned,
        "trash_count": trash_count,
        "keep_count": keep_count,
        "ask_count": ask_count,
        "false_positives": false_positives,
        "notes": notes,
    }
    with mpath.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def summarize_metrics(
    desktop_dir: Path,
    window_days: int = 7,
    min_runs: int = 7,
    max_avg_ask: float = 2.0,
    now: Optional[datetime] = None,
) -> Dict:
    """Summarize rollout metrics over the last `window_days` days."""
    mpath = metrics_path(desktop_dir)
    ref_now = now or datetime.now()
    cutoff = ref_now - timedelta(days=window_days)

    entries: List[Dict] = []
    if mpath.exists():
        for line in mpath.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
                ts = datetime.fromisoformat(item["timestamp"])
                if ts >= cutoff:
                    entries.append(item)
            except (json.JSONDecodeError, KeyError, ValueError):
                continue

    run_entries = [e for e in entries if e.get("mode") in {"shadow", "auto"}]
    total_runs = len(run_entries)
    total_fp = sum(int(e.get("false_positives", 0)) for e in entries)
    total_ask = sum(int(e.get("ask_count", 0)) for e in run_entries)
    avg_ask = round(total_ask / total_runs, 2) if total_runs > 0 else 0.0

    ready_for_auto = (
        total_runs >= min_runs
        and total_fp == 0
        and avg_ask <= max_avg_ask
    )

    return {
        "window_days": window_days,
        "total_runs": total_runs,
        "total_false_positives": total_fp,
        "total_ask": total_ask,
        "avg_ask_per_run": avg_ask,
        "graduation_criteria": {
            "min_runs": min_runs,
            "max_false_positives": 0,
            "max_avg_ask_per_run": max_avg_ask,
        },
        "ready_for_auto": ready_for_auto,
    }
