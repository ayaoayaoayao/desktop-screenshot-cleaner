"""Zero-rm safe Trash engine with macOS native Trash and sandbox fallback.

Deletion safety hierarchy:
1. macOS native `/usr/bin/trash` (moves directly to system Trash / 废纸篓).
2. Finder AppleScript fallback (`tell application "Finder" to delete ...`).
3. Sandbox-safe local staging bin (`<desktop>/.screenshot-trash/`) with a full
   JSON manifest so files remain 100% recoverable when running inside a
   sandboxed AI agent that cannot access `~/.Trash` or Finder XPC.

Never calls `os.remove`, `Path.unlink`, or `rm -rf`.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional


TRASH_DIR_NAME = ".screenshot-trash"
MANIFEST_NAME = "manifest.json"


@dataclass
class TrashResult:
    filename: str
    original_path: str
    method: str  # macos_trash | finder_applescript | sandbox_staging | skipped | error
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


def _append_manifest(desktop_dir: Path, entry: TrashResult) -> None:
    staging_dir = desktop_dir / TRASH_DIR_NAME
    staging_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = staging_dir / MANIFEST_NAME
    records: List[Dict] = []
    if manifest_path.exists():
        try:
            records = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            records = []
    records.append(entry.to_dict())
    manifest_path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")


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
        return TrashResult(
            filename=file_path.name,
            original_path=str(file_path),
            method="macos_trash",
            destination="~/.Trash",
            reason=reason,
            size_bytes=size_bytes,
            timestamp=now_iso,
        )

    err_finder = _try_finder_trash(file_path)
    if err_finder is None:
        return TrashResult(
            filename=file_path.name,
            original_path=str(file_path),
            method="finder_applescript",
            destination="~/.Trash",
            reason=reason,
            size_bytes=size_bytes,
            timestamp=now_iso,
        )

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
        _append_manifest(desktop_dir, result)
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


def restore_from_staging(desktop_dir: Path, filename: Optional[str] = None) -> List[Dict]:
    """Restore one or all screenshots from `.screenshot-trash/` back to Desktop."""
    staging_dir = desktop_dir / TRASH_DIR_NAME
    if not staging_dir.is_dir():
        return []

    restored: List[Dict] = []
    for item in sorted(staging_dir.iterdir()):
        if not item.is_file() or item.name == MANIFEST_NAME:
            continue
        if filename and item.name != filename:
            continue
        target = desktop_dir / item.name
        if target.exists():
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            target = desktop_dir / f"{item.stem}_restored_{stamp}{item.suffix}"
        shutil.move(str(item), str(target))
        restored.append({"filename": item.name, "restored_to": str(target)})
    return restored


def flush_staging_to_system_trash(desktop_dir: Path) -> List[TrashResult]:
    """Move all staged files in `.screenshot-trash/` into macOS system Trash.

    Run this from a normal macOS Terminal (outside sandbox restrictions) to
    transfer staged files into `~/.Trash`.
    """
    staging_dir = desktop_dir / TRASH_DIR_NAME
    if not staging_dir.is_dir():
        return []

    results: List[TrashResult] = []
    for item in sorted(staging_dir.iterdir()):
        if not item.is_file() or item.name == MANIFEST_NAME:
            continue
        res = safe_trash_file(
            item,
            desktop_dir=desktop_dir,
            reason="Flushed from sandbox staging bin",
            allow_sandbox_fallback=False,
        )
        results.append(res)
    return results
