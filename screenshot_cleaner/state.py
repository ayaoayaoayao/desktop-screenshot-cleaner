"""Per-screenshot SHA-256 lifecycle state cache backed by SQLite (v0.4.0).

Stores records in `<desktop>/.screenshot-cleaner/cleaner.db` (`states` table):
- Prevents re-sending already-confirmed `keep` screenshots to the vision model
  on every scheduled run (saving tokens and preventing model drift).
- Supports time-bounded `keep_until` entries (e.g., refund proofs, delivery
  tracking, temporary troubleshooting) that stay quiet until `expires_at`,
  then automatically surface as `expired_review` for re-evaluation.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Set

from .store import db_path, get_connection

VALID_STATE_ACTIONS = {"keep", "keep_until"}


def state_path(desktop_dir: Path) -> Path:
    """Return the backing SQLite database path."""
    return db_path(desktop_dir)


def load_state(desktop_dir: Path) -> Dict[str, Dict]:
    conn = get_connection(desktop_dir)
    try:
        rows = conn.execute(
            "SELECT sha256, filename, action, reason, decided_at, expires_at FROM states"
        ).fetchall()
        return {row["sha256"]: dict(row) for row in rows}
    finally:
        conn.close()


def parse_expiry(
    expires_at: Optional[str] = None,
    ttl_days: Optional[float] = None,
    now: Optional[datetime] = None,
) -> Optional[str]:
    """Normalize `expires_at` or `ttl_days` into an ISO-8601 timestamp string."""
    ref_now = now or datetime.now()
    if expires_at:
        cleaned = expires_at.strip()
        if len(cleaned) == 10:  # YYYY-MM-DD -> end of that day
            dt = datetime.fromisoformat(f"{cleaned}T23:59:59")
        else:
            dt = datetime.fromisoformat(cleaned)
        return dt.isoformat(timespec="seconds")
    if ttl_days is not None:
        dt = ref_now + timedelta(days=float(ttl_days))
        return dt.isoformat(timespec="seconds")
    return None


def record_state(
    desktop_dir: Path,
    sha256: str,
    filename: str,
    action: str,
    reason: str = "",
    expires_at: Optional[str] = None,
    ttl_days: Optional[float] = None,
    now: Optional[datetime] = None,
) -> Dict:
    """Persist a per-screenshot `keep` or `keep_until` lifecycle decision."""
    if action not in VALID_STATE_ACTIONS:
        raise ValueError(f"Invalid state action: {action}. Expected one of {sorted(VALID_STATE_ACTIONS)}.")

    ref_now = now or datetime.now()
    resolved_expiry = parse_expiry(expires_at=expires_at, ttl_days=ttl_days, now=ref_now)
    if action == "keep_until" and not resolved_expiry:
        raise ValueError("`keep_until` requires `expires_at` or `ttl_days`.")

    entry = {
        "sha256": sha256,
        "filename": filename,
        "action": action,
        "reason": reason,
        "decided_at": ref_now.isoformat(timespec="seconds"),
        "expires_at": resolved_expiry if action == "keep_until" else None,
    }
    conn = get_connection(desktop_dir)
    try:
        conn.execute(
            """
            INSERT INTO states (sha256, filename, action, reason, decided_at, expires_at)
            VALUES (:sha256, :filename, :action, :reason, :decided_at, :expires_at)
            ON CONFLICT(sha256) DO UPDATE SET
                filename=excluded.filename,
                action=excluded.action,
                reason=excluded.reason,
                decided_at=excluded.decided_at,
                expires_at=excluded.expires_at
            """,
            entry,
        )
        conn.commit()
    finally:
        conn.close()
    return entry


def evaluate_state_entry(entry: Optional[Dict], now: Optional[datetime] = None) -> str:
    """Return lifecycle status: `cached_keep`, `cached_keep_until`, `expired_review`, or `none`."""
    if not entry:
        return "none"
    action = entry.get("action")
    if action == "keep":
        return "cached_keep"
    if action == "keep_until":
        exp_raw = entry.get("expires_at")
        if not exp_raw:
            return "expired_review"
        try:
            exp_dt = datetime.fromisoformat(exp_raw)
        except ValueError:
            return "expired_review"
        ref_now = now or datetime.now()
        return "expired_review" if ref_now >= exp_dt else "cached_keep_until"
    return "none"


def list_state_entries(desktop_dir: Path, now: Optional[datetime] = None) -> List[Dict]:
    """Return all cached entries annotated with current lifecycle status."""
    state = load_state(desktop_dir)
    ref_now = now or datetime.now()
    items: List[Dict] = []
    for entry in state.values():
        enriched = dict(entry)
        enriched["status"] = evaluate_state_entry(entry, now=ref_now)
        items.append(enriched)
    items.sort(key=lambda item: (item.get("filename") or "", item.get("decided_at") or ""))
    return items


def clear_state(
    desktop_dir: Path,
    filename: Optional[str] = None,
    sha256: Optional[str] = None,
    active_shas: Optional[Set[str]] = None,
    clear_all: bool = False,
) -> int:
    """Remove entries by filename, sha256, active set pruning, or all."""
    conn = get_connection(desktop_dir)
    try:
        if clear_all:
            cur = conn.execute("DELETE FROM states")
        elif sha256:
            cur = conn.execute("DELETE FROM states WHERE sha256 = ?", (sha256,))
        elif filename:
            target = Path(filename).name
            cur = conn.execute("DELETE FROM states WHERE filename = ?", (target,))
        elif active_shas is not None:
            if not active_shas:
                cur = conn.execute("DELETE FROM states")
            else:
                placeholders = ",".join("?" for _ in active_shas)
                cur = conn.execute(f"DELETE FROM states WHERE sha256 NOT IN ({placeholders})", tuple(active_shas))
        else:
            return 0
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()
