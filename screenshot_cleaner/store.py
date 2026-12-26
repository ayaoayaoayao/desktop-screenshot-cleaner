"""Unified SQLite state store, config loader, and legacy v0.3 migrator (v0.4.0).

Physically separates all cleaner metadata from `<desktop>/.screenshot-trash/`:
- `<desktop>/.screenshot-cleaner/cleaner.db` — single zero-dependency SQLite DB
  storing lifecycle states, feedback rules, rollout metrics, trash manifest,
  and archive manifest.
- `<desktop>/.screenshot-cleaner/config.json` — optional declarative defaults.
- `<desktop>/.screenshot-trash/` — strictly PNG/image staging files only.

Never calls `rm`, `os.remove`, or `Path.unlink`. Legacy v0.3 JSON/JSONL files
are moved intact into `<desktop>/.screenshot-cleaner/legacy-backup/`.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any, Dict, List

CLEANER_DIR_NAME = ".screenshot-cleaner"
DB_FILENAME = "cleaner.db"
CONFIG_FILENAME = "config.json"
LEGACY_BACKUP_DIR_NAME = "legacy-backup"
LEGACY_TRASH_DIR_NAME = ".screenshot-trash"
LEGACY_RULES_FILENAME = ".screenshot-cleaner-rules.json"

DEFAULT_CONFIG: Dict[str, Any] = {
    "cooldown_hours": 72.0,
    "archive_dir": "ClipArchive",
    "archive_after_days": 7.0,
    "archive_granularity": "day",
    "shadow_min_runs": 5,
    "shadow_max_avg_ask": 2.0,
    "enable_ocr": False,
}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS states (
    sha256 TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    action TEXT NOT NULL,
    reason TEXT DEFAULT '',
    decided_at TEXT NOT NULL,
    expires_at TEXT
);

CREATE TABLE IF NOT EXISTS rules (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    action TEXT NOT NULL,
    rule TEXT NOT NULL,
    source_file TEXT,
    UNIQUE(action, rule)
);

CREATE TABLE IF NOT EXISTS metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    mode TEXT NOT NULL,
    total_scanned INTEGER NOT NULL DEFAULT 0,
    trash_count INTEGER NOT NULL DEFAULT 0,
    keep_count INTEGER NOT NULL DEFAULT 0,
    ask_count INTEGER NOT NULL DEFAULT 0,
    false_positives INTEGER NOT NULL DEFAULT 0,
    notes TEXT DEFAULT '',
    UNIQUE(timestamp, mode, total_scanned, trash_count, keep_count, ask_count, false_positives, notes)
);

CREATE TABLE IF NOT EXISTS trash_manifest (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    original_path TEXT NOT NULL,
    method TEXT NOT NULL,
    destination TEXT,
    reason TEXT DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    timestamp TEXT NOT NULL,
    error TEXT,
    restored_at TEXT,
    UNIQUE(filename, timestamp, destination)
);

CREATE TABLE IF NOT EXISTS archive_manifest (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    original_path TEXT NOT NULL,
    destination TEXT NOT NULL,
    bucket TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    summary TEXT DEFAULT '',
    error TEXT,
    restored_at TEXT,
    UNIQUE(filename, destination, timestamp)
);

CREATE TABLE IF NOT EXISTS file_index (
    filename TEXT PRIMARY KEY,
    size_bytes INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    width INTEGER,
    height INTEGER,
    stddev_luma REAL,
    full_dhash TEXT,
    main_dhash TEXT,
    sidebar_dhash TEXT,
    updated_at TEXT NOT NULL
);
"""


def load_file_index(desktop_dir: Path) -> Dict[str, Dict[str, Any]]:
    """Load stat-keyed file hash/image metadata cache from SQLite."""
    conn = get_connection(desktop_dir)
    try:
        rows = conn.execute(
            "SELECT filename, size_bytes, mtime_ns, sha256, width, height, "
            "stddev_luma, full_dhash, main_dhash, sidebar_dhash FROM file_index"
        ).fetchall()
        return {row["filename"]: dict(row) for row in rows}
    finally:
        conn.close()


def upsert_file_index(desktop_dir: Path, entries: List[Dict[str, Any]]) -> None:
    """Batch-upsert file stat/hash/dHash cache entries in a single transaction."""
    if not entries:
        return
    conn = get_connection(desktop_dir)
    try:
        conn.executemany(
            """
            INSERT INTO file_index
            (filename, size_bytes, mtime_ns, sha256, width, height, stddev_luma, full_dhash, main_dhash, sidebar_dhash, updated_at)
            VALUES (:filename, :size_bytes, :mtime_ns, :sha256, :width, :height, :stddev_luma, :full_dhash, :main_dhash, :sidebar_dhash, :updated_at)
            ON CONFLICT(filename) DO UPDATE SET
                size_bytes=excluded.size_bytes,
                mtime_ns=excluded.mtime_ns,
                sha256=excluded.sha256,
                width=excluded.width,
                height=excluded.height,
                stddev_luma=excluded.stddev_luma,
                full_dhash=excluded.full_dhash,
                main_dhash=excluded.main_dhash,
                sidebar_dhash=excluded.sidebar_dhash,
                updated_at=excluded.updated_at
            """,
            entries,
        )
        conn.commit()
    finally:
        conn.close()


def cleaner_dir(desktop_dir: Path) -> Path:
    return desktop_dir / CLEANER_DIR_NAME


def db_path(desktop_dir: Path) -> Path:
    return cleaner_dir(desktop_dir) / DB_FILENAME


def config_path(desktop_dir: Path) -> Path:
    return cleaner_dir(desktop_dir) / CONFIG_FILENAME


def load_config(desktop_dir: Path) -> Dict[str, Any]:
    """Load `<desktop>/.screenshot-cleaner/config.json` merged with defaults."""
    cfg = dict(DEFAULT_CONFIG)
    path = config_path(desktop_dir)
    if path.exists():
        try:
            user_cfg = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(user_cfg, dict):
                cfg.update(user_cfg)
        except json.JSONDecodeError:
            pass
    return cfg


def save_config(desktop_dir: Path, updates: Dict[str, Any]) -> Dict[str, Any]:
    cfg = load_config(desktop_dir)
    cfg.update(updates)
    path = config_path(desktop_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return cfg


def resolve_archive_dir(desktop_dir: Path, override: str | None = None) -> Path:
    raw = override or str(load_config(desktop_dir).get("archive_dir") or "ClipArchive")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = desktop_dir / p
    return p.resolve()


def _legacy_file_map(desktop_dir: Path) -> Dict[str, Path]:
    trash_dir = desktop_dir / LEGACY_TRASH_DIR_NAME
    return {
        "rules": desktop_dir / LEGACY_RULES_FILENAME,
        "state": trash_dir / "state.json",
        "metrics": trash_dir / "metrics.jsonl",
        "trash_manifest": trash_dir / "manifest.json",
        "archive_manifest": trash_dir / "archive-manifest.json",
    }


def has_legacy_files(desktop_dir: Path) -> bool:
    return any(p.exists() for p in _legacy_file_map(desktop_dir).values())


def get_connection(desktop_dir: Path, auto_import_legacy: bool = True) -> sqlite3.Connection:
    """Open (and initialize) `<desktop>/.screenshot-cleaner/cleaner.db`."""
    path = db_path(desktop_dir)
    is_new = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    if is_new and auto_import_legacy and has_legacy_files(desktop_dir):
        _import_legacy_into_conn(conn, desktop_dir)
    return conn


def _import_legacy_into_conn(conn: sqlite3.Connection, desktop_dir: Path) -> Dict[str, int]:
    """Idempotently import all existing v0.3 JSON/JSONL records into SQLite."""
    files = _legacy_file_map(desktop_dir)
    counts = {
        "states": 0,
        "rules": 0,
        "metrics": 0,
        "trash_manifest": 0,
        "archive_manifest": 0,
    }

    # 1. state.json
    if files["state"].exists():
        try:
            data = json.loads(files["state"].read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for sha, entry in data.items():
                    if not isinstance(entry, dict):
                        continue
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO states (sha256, filename, action, reason, decided_at, expires_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            entry.get("sha256") or sha,
                            entry.get("filename") or "",
                            entry.get("action") or "keep",
                            entry.get("reason") or "",
                            entry.get("decided_at") or "",
                            entry.get("expires_at"),
                        ),
                    )
                    counts["states"] += cur.rowcount
        except json.JSONDecodeError:
            pass

    # 2. .screenshot-cleaner-rules.json
    if files["rules"].exists():
        try:
            data = json.loads(files["rules"].read_text(encoding="utf-8"))
            if isinstance(data, list):
                for idx, entry in enumerate(data, start=1):
                    if not isinstance(entry, dict):
                        continue
                    rule_text = str(entry.get("rule") or "").strip()
                    action = str(entry.get("action") or "").strip()
                    if not rule_text or not action:
                        continue
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO rules (id, created_at, action, rule, source_file)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            entry.get("id") or f"rule-{idx:03d}",
                            entry.get("created_at") or "",
                            action,
                            rule_text,
                            entry.get("source_file"),
                        ),
                    )
                    counts["rules"] += cur.rowcount
        except json.JSONDecodeError:
            pass

    # 3. metrics.jsonl
    if files["metrics"].exists():
        for line in files["metrics"].read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO metrics
                    (timestamp, mode, total_scanned, trash_count, keep_count, ask_count, false_positives, notes)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.get("timestamp") or "",
                        item.get("mode") or "shadow",
                        int(item.get("total_scanned", 0)),
                        int(item.get("trash_count", 0)),
                        int(item.get("keep_count", 0)),
                        int(item.get("ask_count", 0)),
                        int(item.get("false_positives", 0)),
                        item.get("notes") or "",
                    ),
                )
                counts["metrics"] += cur.rowcount
            except (json.JSONDecodeError, ValueError, TypeError):
                continue

    # 4. manifest.json
    if files["trash_manifest"].exists():
        try:
            data = json.loads(files["trash_manifest"].read_text(encoding="utf-8"))
            if isinstance(data, list):
                for item in data:
                    if not isinstance(item, dict):
                        continue
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO trash_manifest
                        (filename, original_path, method, destination, reason, size_bytes, timestamp, error, restored_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)
                        """,
                        (
                            item.get("filename") or "",
                            item.get("original_path") or "",
                            item.get("method") or "sandbox_staging",
                            item.get("destination") or "",
                            item.get("reason") or "",
                            int(item.get("size_bytes", 0)),
                            item.get("timestamp") or "",
                            item.get("error"),
                        ),
                    )
                    counts["trash_manifest"] += cur.rowcount
        except json.JSONDecodeError:
            pass

    # 5. archive-manifest.json
    if files["archive_manifest"].exists():
        try:
            data = json.loads(files["archive_manifest"].read_text(encoding="utf-8"))
            if isinstance(data, list):
                for item in data:
                    if not isinstance(item, dict):
                        continue
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO archive_manifest
                        (filename, original_path, destination, bucket, size_bytes, status, timestamp, summary, error, restored_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                        """,
                        (
                            item.get("filename") or "",
                            item.get("original_path") or "",
                            item.get("destination") or "",
                            item.get("bucket") or "",
                            int(item.get("size_bytes", 0)),
                            item.get("status") or "archived",
                            item.get("timestamp") or "",
                            item.get("summary") or "",
                            item.get("error"),
                        ),
                    )
                    counts["archive_manifest"] += cur.rowcount
        except json.JSONDecodeError:
            pass

    conn.commit()
    return counts


def migrate_legacy_files(desktop_dir: Path, move_legacy: bool = True) -> Dict[str, Any]:
    """Import legacy v0.3 JSON/JSONL files into SQLite and optionally relocate them to legacy-backup/.

    Never deletes any file; uses `shutil.move` into `<desktop>/.screenshot-cleaner/legacy-backup/`.
    """
    conn = get_connection(desktop_dir, auto_import_legacy=False)
    try:
        imported = _import_legacy_into_conn(conn, desktop_dir)
        totals = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("states", "rules", "metrics", "trash_manifest", "archive_manifest")
        }
    finally:
        conn.close()

    # Ensure config.json exists with defaults
    if not config_path(desktop_dir).exists():
        save_config(desktop_dir, {})

    moved_files: List[Dict[str, str]] = []
    if move_legacy:
        backup_dir = cleaner_dir(desktop_dir) / LEGACY_BACKUP_DIR_NAME
        for key, src in _legacy_file_map(desktop_dir).items():
            if not src.exists():
                continue
            backup_dir.mkdir(parents=True, exist_ok=True)
            dest = backup_dir / src.name
            if dest.exists():
                stem, suffix = src.stem, src.suffix
                idx = 2
                while (backup_dir / f"{stem}_{idx}{suffix}").exists():
                    idx += 1
                dest = backup_dir / f"{stem}_{idx}{suffix}"
            shutil.move(str(src), str(dest))
            moved_files.append({"type": key, "from": str(src), "to": str(dest)})

    return {
        "db_path": str(db_path(desktop_dir)),
        "config_path": str(config_path(desktop_dir)),
        "newly_imported": imported,
        "db_totals": totals,
        "moved_legacy_files": moved_files,
    }
