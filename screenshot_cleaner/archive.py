"""Opt-in daily/monthly archiver for confirmed long-term `keep` screenshots (v0.4.0).

Design guardrails:
- Default OFF (only runs when explicitly invoked).
- Only archives screenshots already confirmed as permanent `keep` (`cached_keep`)
  whose capture age >= `after_days` (default: 7 days) and not recently opened.
- NEVER touches `keep_until` (time-bounded proofs), `ask`, `expired_review`,
  unreviewed screenshots, subdirectories, or user-renamed files.
- Organizes by capture date (`YYYY-MM-DD` by default, or `YYYY-MM`).
- Automatically maintains a searchable `<archive_dir>/INDEX.md` table
  (`Date | File | Summary`) using the saved SQLite state reason.
- Reversible: logs every move to `<desktop>/.screenshot-cleaner/cleaner.db`
  (`archive_manifest` table) and never calls `rm`.
"""

from __future__ import annotations

import shutil
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote

from .detector import scan_desktop
from .store import db_path, get_connection

INDEX_FILENAME = "INDEX.md"
INDEX_HEADER = "# Screenshot Archive Index\n\n| Date | File | Summary |\n| --- | --- | --- |\n"


@dataclass
class ArchiveResult:
    filename: str
    original_path: str
    destination: str
    bucket: str
    size_bytes: int
    status: str  # archived | dry_run | error
    timestamp: str
    summary: str = ""
    error: Optional[str] = None

    def to_dict(self) -> Dict:
        return asdict(self)


def archive_manifest_path(desktop_dir: Path) -> Path:
    return db_path(desktop_dir)


def _record_archive_manifest(desktop_dir: Path, entry: ArchiveResult) -> None:
    conn = get_connection(desktop_dir)
    try:
        conn.execute(
            """
            INSERT OR IGNORE INTO archive_manifest
            (filename, original_path, destination, bucket, size_bytes, status, timestamp, summary, error, restored_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            (
                entry.filename,
                entry.original_path,
                entry.destination,
                entry.bucket,
                int(entry.size_bytes),
                entry.status,
                entry.timestamp,
                entry.summary,
                entry.error,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _append_index_entry(archive_dir: Path, bucket: str, dest: Path, summary: str) -> None:
    """Append a clickable Markdown row to `<archive_dir>/INDEX.md`."""
    index_path = archive_dir / INDEX_FILENAME
    rel_path = f"{bucket}/{dest.name}"
    encoded_rel = f"{quote(bucket)}/{quote(dest.name)}"
    clean_summary = (summary or "Confirmed keep").replace("|", "\\|").replace("\n", " ").strip()
    row = f"| {bucket} | [{dest.name}]({encoded_rel}) | {clean_summary} |\n"

    if not index_path.exists():
        index_path.write_text(INDEX_HEADER + row, encoding="utf-8")
        return

    existing = index_path.read_text(encoding="utf-8")
    if f"({encoded_rel})" in existing or (f"[{dest.name}]" in existing and rel_path in existing):
        return
    if not existing.endswith("\n"):
        existing += "\n"
    index_path.write_text(existing + row, encoding="utf-8")


def _remove_index_entry(archive_dir: Path, bucket: str, filename: str) -> None:
    index_path = archive_dir / INDEX_FILENAME
    if not index_path.exists():
        return
    encoded_rel = f"{quote(bucket)}/{quote(filename)}"
    lines = index_path.read_text(encoding="utf-8").splitlines(keepends=True)
    kept = [line for line in lines if f"({encoded_rel})" not in line]
    if len(kept) != len(lines):
        index_path.write_text("".join(kept), encoding="utf-8")


def _parse_spotlight_dt(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    cleaned = raw.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(cleaned, fmt)
            return dt.replace(tzinfo=None)
        except ValueError:
            continue
    return None


def _unique_dest(dest_dir: Path, filename: str) -> Path:
    dest = dest_dir / filename
    if not dest.exists():
        return dest
    stem, suffix = Path(filename).stem, Path(filename).suffix
    idx = 2
    while (dest_dir / f"{stem} ({idx}){suffix}").exists():
        idx += 1
    return dest_dir / f"{stem} ({idx}){suffix}"


def archive_eligible_screenshots(
    desktop_dir: Path,
    archive_dir: Path,
    after_days: float = 7.0,
    granularity: str = "day",
    dry_run: bool = False,
    now: Optional[datetime] = None,
    check_last_used: bool = True,
    write_index: bool = True,
) -> List[ArchiveResult]:
    """Move eligible aged `cached_keep` screenshots into dated archive subfolders."""
    if granularity not in {"day", "month"}:
        raise ValueError(f"Invalid granularity: {granularity}. Expected 'day' or 'month'.")

    ref_now = now or datetime.now()
    min_age_hours = max(0.0, float(after_days) * 24.0)
    records = scan_desktop(
        desktop_dir,
        now=ref_now,
        check_last_used=check_last_used,
        use_state_cache=True,
    )

    results: List[ArchiveResult] = []
    for rec in records:
        if rec.recommendation != "cached_keep":
            continue
        if rec.age_hours < min_age_hours:
            continue

        last_used_dt = _parse_spotlight_dt(rec.last_used_at)
        if last_used_dt is not None:
            hours_since_use = (ref_now - last_used_dt).total_seconds() / 3600.0
            if hours_since_use < min_age_hours:
                continue

        cap_iso = rec.captured_at or rec.mtime_iso
        bucket = cap_iso[:10] if granularity == "day" else cap_iso[:7]
        target_dir = archive_dir / bucket
        src = Path(rec.path)
        ts = ref_now.isoformat(timespec="seconds")
        summary = rec.cached_reason or ""

        if dry_run:
            results.append(
                ArchiveResult(
                    filename=rec.filename,
                    original_path=str(src),
                    destination=str(target_dir / rec.filename),
                    bucket=bucket,
                    size_bytes=rec.size_bytes,
                    status="dry_run",
                    timestamp=ts,
                    summary=summary,
                )
            )
            continue

        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            dest = _unique_dest(target_dir, rec.filename)
            shutil.move(str(src), str(dest))
            if write_index:
                _append_index_entry(archive_dir, bucket, dest, summary)
            res = ArchiveResult(
                filename=rec.filename,
                original_path=str(src),
                destination=str(dest),
                bucket=bucket,
                size_bytes=rec.size_bytes,
                status="archived",
                timestamp=ts,
                summary=summary,
            )
            _record_archive_manifest(desktop_dir, res)
            results.append(res)
        except OSError as exc:
            results.append(
                ArchiveResult(
                    filename=rec.filename,
                    original_path=str(src),
                    destination=str(target_dir / rec.filename),
                    bucket=bucket,
                    size_bytes=rec.size_bytes,
                    status="error",
                    timestamp=ts,
                    summary=summary,
                    error=str(exc),
                )
            )

    return results


def list_archived_entries(desktop_dir: Path) -> List[Dict]:
    """Return active (non-restored) archived entries from SQLite."""
    conn = get_connection(desktop_dir)
    try:
        rows = conn.execute(
            "SELECT id, filename, original_path, destination, bucket, size_bytes, status, timestamp, summary "
            "FROM archive_manifest WHERE status = 'archived' AND restored_at IS NULL ORDER BY timestamp ASC"
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def restore_from_archive(desktop_dir: Path, filename: Optional[str] = None) -> List[str]:
    """Restore archived screenshots back to Desktop and clean INDEX.md entries."""
    conn = get_connection(desktop_dir)
    target_name = Path(filename).name if filename else None
    now_iso = datetime.now().isoformat(timespec="seconds")
    restored: List[str] = []

    try:
        rows = conn.execute(
            "SELECT id, filename, destination, bucket FROM archive_manifest "
            "WHERE status = 'archived' AND restored_at IS NULL ORDER BY id ASC"
        ).fetchall()

        for row in rows:
            if target_name and row["filename"] != target_name:
                continue
            src = Path(row["destination"])
            if not src.exists():
                continue
            dest = _unique_dest(desktop_dir, row["filename"])
            shutil.move(str(src), str(dest))
            bucket = row["bucket"] or src.parent.name
            _remove_index_entry(src.parent.parent, bucket, src.name)
            conn.execute(
                "UPDATE archive_manifest SET restored_at = ?, status = 'restored' WHERE id = ?",
                (now_iso, row["id"]),
            )
            restored.append(str(dest))

        conn.commit()
    finally:
        conn.close()

    return restored
