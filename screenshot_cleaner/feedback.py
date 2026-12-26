"""User feedback rule memory and rollout graduation tracker backed by SQLite (v0.4.0).

Stores in `<desktop>/.screenshot-cleaner/cleaner.db`:
1. `rules` table: user corrections and standing preferences learned over time.
2. `metrics` table: per-run audit metrics tracking `false_positives` (target: 0)
   and `ask_count` (target: <= 2.0/run).

Graduation policy (v0.4.0):
- Evaluates **5 cumulative valid runs** by default (`window_days=None`) so
  low-volume days without screenshots never reset graduation progress.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

from .store import db_path, get_connection, load_config


def rules_path(desktop_dir: Path) -> Path:
    return db_path(desktop_dir)


def metrics_path(desktop_dir: Path) -> Path:
    return db_path(desktop_dir)


def load_rules(desktop_dir: Path) -> List[Dict]:
    conn = get_connection(desktop_dir)
    try:
        rows = conn.execute(
            "SELECT id, created_at, action, rule, source_file FROM rules ORDER BY id ASC"
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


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

    conn = get_connection(desktop_dir)
    try:
        existing = conn.execute(
            "SELECT id, created_at, action, rule, source_file FROM rules WHERE action = ? AND rule = ?",
            (action, cleaned_rule),
        ).fetchone()
        if existing:
            return dict(existing)

        count = conn.execute("SELECT COUNT(*) FROM rules").fetchone()[0]
        next_num = count + 1
        while conn.execute("SELECT 1 FROM rules WHERE id = ?", (f"rule-{next_num:03d}",)).fetchone():
            next_num += 1

        entry = {
            "id": f"rule-{next_num:03d}",
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "action": action,
            "rule": cleaned_rule,
            "source_file": source_file,
        }
        conn.execute(
            """
            INSERT INTO rules (id, created_at, action, rule, source_file)
            VALUES (:id, :created_at, :action, :rule, :source_file)
            """,
            entry,
        )
        conn.commit()
        return entry
    finally:
        conn.close()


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
    """Append one run's dual-metric evaluation entry to SQLite."""
    entry = {
        "timestamp": (timestamp or datetime.now()).isoformat(timespec="seconds"),
        "mode": mode,
        "total_scanned": int(total_scanned),
        "trash_count": int(trash_count),
        "keep_count": int(keep_count),
        "ask_count": int(ask_count),
        "false_positives": int(false_positives),
        "notes": notes or "",
    }
    conn = get_connection(desktop_dir)
    try:
        conn.execute(
            """
            INSERT OR IGNORE INTO metrics
            (timestamp, mode, total_scanned, trash_count, keep_count, ask_count, false_positives, notes)
            VALUES (:timestamp, :mode, :total_scanned, :trash_count, :keep_count, :ask_count, :false_positives, :notes)
            """,
            entry,
        )
        conn.commit()
    finally:
        conn.close()
    return entry


def summarize_metrics(
    desktop_dir: Path,
    window_days: Optional[int] = None,
    min_runs: Optional[int] = None,
    max_avg_ask: Optional[float] = None,
    now: Optional[datetime] = None,
) -> Dict:
    """Summarize rollout metrics cumulatively (default) or over `window_days`."""
    cfg = load_config(desktop_dir)
    target_min_runs = int(min_runs if min_runs is not None else cfg.get("shadow_min_runs", 5))
    target_max_ask = float(max_avg_ask if max_avg_ask is not None else cfg.get("shadow_max_avg_ask", 2.0))

    ref_now = now or datetime.now()
    cutoff = (ref_now - timedelta(days=window_days)) if window_days is not None else None

    conn = get_connection(desktop_dir)
    try:
        rows = conn.execute(
            "SELECT timestamp, mode, total_scanned, trash_count, keep_count, ask_count, false_positives, notes "
            "FROM metrics ORDER BY timestamp ASC"
        ).fetchall()
    finally:
        conn.close()

    entries: List[Dict] = []
    for row in rows:
        item = dict(row)
        if cutoff is not None:
            try:
                ts = datetime.fromisoformat(item["timestamp"])
                if ts < cutoff:
                    continue
            except ValueError:
                continue
        entries.append(item)

    run_entries = [e for e in entries if e.get("mode") in {"shadow", "auto"}]
    total_runs = len(run_entries)
    total_fp = sum(int(e.get("false_positives", 0)) for e in entries)
    total_ask = sum(int(e.get("ask_count", 0)) for e in run_entries)
    avg_ask = round(total_ask / total_runs, 2) if total_runs > 0 else 0.0

    ready_for_auto = (
        total_runs >= target_min_runs
        and total_fp == 0
        and avg_ask <= target_max_ask
    )

    return {
        "window_days": window_days,
        "evaluation_mode": "cumulative" if window_days is None else f"last_{window_days}_days",
        "total_runs": total_runs,
        "total_false_positives": total_fp,
        "total_ask": total_ask,
        "avg_ask_per_run": avg_ask,
        "graduation_criteria": {
            "min_runs": target_min_runs,
            "max_false_positives": 0,
            "max_avg_ask_per_run": target_max_ask,
        },
        "ready_for_auto": ready_for_auto,
    }
