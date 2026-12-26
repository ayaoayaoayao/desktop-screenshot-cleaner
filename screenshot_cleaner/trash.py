"""Zero-rm safe Trash engine with macOS native Trash and pure-PNG staging bin (v0.4.0).

Deletion safety hierarchy:
1. macOS native `/usr/bin/trash` (moves directly to system Trash / 废纸篓).
2. Finder AppleScript fallback (`tell application "Finder" to delete ...`).
3. Sandbox-safe local staging bin (`<desktop>/.screenshot-trash/`) storing ONLY
   image files, while full audit records live safely in
   `<desktop>/.screenshot-cleaner/cleaner.db` (`trash_manifest` table).

Never calls `os.remove`, `Path.unlink`, or `rm -rf`.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from .store import get_connection

TRASH_DIR_NAME = ".screenshot-trash"
LEGACY_METADATA_NAMES = {"manifest.json", "archive-manifest.json", "state.json", "metrics.jsonl"}


@dataclass
class TrashResult:
    filename: str
    original_path: str
    method: str  # macos_trash | finder_applescript | sandbox_staging | skipped | error | dry_run
    destination: Optional[str] = None
    reason: str = ""
    size_bytes: int = 0
    timestamp: str = ""
    error: Optional[str] = None

    def to_dict(self) -> Dict:
        return asdict(self)


def _try_macos_trash(file_path: Path) -> Optional[str]:
    """Attempt native `/usr/bin/trash`. Return None on success, else error text."""
    trash_bin = shutil.which("trash")
    if not trash_bin:
        return "trash binary not found"
    res = subprocess.run([trash_bin, str(file_path)], capture_output=True, text=True)
    if res.returncode == 0 and not file_path.exists():
        return None
    return (res.stderr or res.stdout or f"exit={res.returncode}").strip()


def _try_finder_trash(file_path: Path) -> Optional[str]:
    """Attempt Finder AppleScript Trash. Return None on success, else error text."""
    escaped = str(file_path).replace("\\", "\\\\").replace('"', '\\"')
    script = f'tell application "Finder" to delete POSIX file "{escaped}"'
    res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if res.returncode == 0 and not file_path.exists():
        return None
    return (res.stderr or res.stdout or f"exit={res.returncode}").strip()


def _move_to_staging_bin(file_path: Path, desktop_dir: Path) -> Path:
    """Move file safely into hidden `.screenshot-trash/` inside desktop_dir."""
    staging_dir = desktop_dir / TRASH_DIR_NAME
    staging_dir.mkdir(parents=True, exist_ok=True)
    dest = staging_dir / file_path.name
    if dest.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = staging_dir / f"{file_path.stem}_{stamp}{file_path.suffix}"
    shutil.move(str(file_path), str(dest))
    return dest


def _record_trash_manifest(desktop_dir: Path, entry: TrashResult) -> None:
    conn = get_connection(desktop_dir)
    try:
        conn.execute(
            """
            INSERT OR IGNORE INTO trash_manifest
            (filename, original_path, method, destination, reason, size_bytes, timestamp, error, restored_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            (
                entry.filename,
                entry.original_path,
                entry.method,
                entry.destination or "",
                entry.reason,
                int(entry.size_bytes),
                entry.timestamp,
                entry.error,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def safe_trash_file(
    file_path: Path,
    desktop_dir: Path,
    reason: str = "",
    allow_sandbox_fallback: bool = True,
    dry_run: bool = False,
) -> TrashResult:
    """Move a single screenshot to Trash safely with zero permanent deletion."""
    now_iso = datetime.now().isoformat(timespec="seconds")
    if not file_path.exists():
        return TrashResult(
            filename=file_path.name,
            original_path=str(file_path),
            method="skipped",
            reason=reason,
            timestamp=now_iso,
            error="File does not exist",
        )

    size_bytes = file_path.stat().st_size
    if dry_run:
        return TrashResult(
            filename=file_path.name,
            original_path=str(file_path),
            method="dry_run",
            reason=reason,
            size_bytes=size_bytes,
            timestamp=now_iso,
        )

    err_trash = _try_macos_trash(file_path)
    if err_trash is None:
        result = TrashResult(
            filename=file_path.name,
            original_path=str(file_path),
            method="macos_trash",
            destination="~/.Trash",
            reason=reason,
            size_bytes=size_bytes,
            timestamp=now_iso,
        )
        _record_trash_manifest(desktop_dir, result)
        return result

    err_finder = _try_finder_trash(file_path)
    if err_finder is None:
        result = TrashResult(
            filename=file_path.name,
            original_path=str(file_path),
            method="finder_applescript",
            destination="~/.Trash",
            reason=reason,
            size_bytes=size_bytes,
            timestamp=now_iso,
        )
        _record_trash_manifest(desktop_dir, result)
        return result

    if allow_sandbox_fallback:
        dest = _move_to_staging_bin(file_path, desktop_dir)
        result = TrashResult(
            filename=file_path.name,
            original_path=str(file_path),
            method="sandbox_staging",
            destination=str(dest),
            reason=reason,
            size_bytes=size_bytes,
            timestamp=now_iso,
        )
        _record_trash_manifest(desktop_dir, result)
        return result

    return TrashResult(
        filename=file_path.name,
        original_path=str(file_path),
        method="error",
        reason=reason,
        size_bytes=size_bytes,
        timestamp=now_iso,
        error=f"trash: {err_trash}; finder: {err_finder}",
    )


def list_staged_files(desktop_dir: Path) -> List[Path]:
    """Return image/screenshot files currently staged in `.screenshot-trash/`."""
    staging_dir = desktop_dir / TRASH_DIR_NAME
    if not staging_dir.is_dir():
        return []
    return [
        item
        for item in sorted(staging_dir.iterdir())
        if item.is_file() and item.name not in LEGACY_METADATA_NAMES and not item.name.startswith(".")
    ]


def restore_from_staging(desktop_dir: Path, filename: Optional[str] = None) -> List[Dict]:
    """Restore one or all screenshots from `.screenshot-trash/` back to Desktop."""
    staged_files = list_staged_files(desktop_dir)
    if not staged_files:
        return []

    target_name = Path(filename).name if filename else None
    restored: List[Dict] = []
    now_iso = datetime.now().isoformat(timespec="seconds")

    for item in staged_files:
        if target_name and item.name != target_name:
            continue
        target = desktop_dir / item.name
        if target.exists():
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            target = desktop_dir / f"{item.stem}_restored_{stamp}{item.suffix}"
        shutil.move(str(item), str(target))
        restored.append({"filename": item.name, "restored_to": str(target)})

    if restored:
        conn = get_connection(desktop_dir)
        try:
            for rec in restored:
                conn.execute(
                    "UPDATE trash_manifest SET restored_at = ? WHERE filename = ? AND restored_at IS NULL",
                    (now_iso, rec["filename"]),
                )
            conn.commit()
        finally:
            conn.close()

    return restored


def flush_staging_to_system_trash(desktop_dir: Path) -> List[TrashResult]:
    """Move all staged files in `.screenshot-trash/` into macOS system Trash."""
    staged_files = list_staged_files(desktop_dir)
    if not staged_files:
        return []

    results: List[TrashResult] = []
    for item in staged_files:
        res = safe_trash_file(
            item,
            desktop_dir=desktop_dir,
            reason="Flushed from sandbox staging bin",
            allow_sandbox_fallback=False,
        )
        results.append(res)
    return results
