"""Per-screenshot SHA-256 lifecycle state cache (v0.3).

Stores `<desktop>/.screenshot-trash/state.json` keyed by file SHA-256:
- Prevents re-sending already-confirmed `keep` screenshots to the vision model
  on every scheduled run (saving tokens and preventing model drift).
- Supports time-bounded `keep_until` entries (e.g., refund proofs, delivery
  tracking, temporary troubleshooting) that stay quiet until `expires_at`,
  then automatically surface as `expired_review` for re-evaluation.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Set

from .trash import TRASH_DIR_NAME

STATE_FILENAME = "state.json"
VALID_STATE_ACTIONS = {"keep", "keep_until"}


def state_path(desktop_dir: Path) -> Path:
    return desktop_dir / TRASH_DIR_NAME / STATE_FILENAME


def load_state(desktop_dir: Path) -> Dict[str, Dict]:
    path = state_path(desktop_dir)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def save_state(desktop_dir: Path, state: Dict[str, Dict]) -> None:
    path = state_path(desktop_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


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

    state = load_state(desktop_dir)
    entry = {
        "sha256": sha256,
        "filename": filename,
        "action": action,
        "reason": reason,
        "decided_at": ref_now.isoformat(timespec="seconds"),
        "expires_at": resolved_expiry if action == "keep_until" else None,
    }
    state[sha256] = entry
    save_state(desktop_dir, state)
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
    state = load_state(desktop_dir)
    if not state:
        return 0

    before = len(state)
    if clear_all:
        state = {}
    elif sha256:
        state.pop(sha256, None)
    elif filename:
        target = Path(filename).name
        state = {k: v for k, v in state.items() if v.get("filename") != target}
    elif active_shas is not None:
        state = {k: v for k, v in state.items() if k in active_shas}
    else:
        return 0

    removed = before - len(state)
    if removed > 0:
        save_state(desktop_dir, state)
    return removed
