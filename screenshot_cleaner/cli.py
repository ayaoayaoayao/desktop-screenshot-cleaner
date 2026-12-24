"""Command-line interface for desktop-screenshot-cleaner."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from .detector import HAS_PIL, scan_desktop
from .trash import flush_staging_to_system_trash, restore_from_staging, safe_trash_file


def _format_mb(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def cmd_scan(args: argparse.Namespace) -> int:
    desktop = Path(args.desktop).expanduser().resolve()
    records = scan_desktop(desktop)
    payload = {
        "desktop": str(desktop),
        "pil_enabled": HAS_PIL,
        "total_screenshots": len(records),
        "total_bytes": sum(r.size_bytes for r in records),
        "records": [r.to_dict() for r in records],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"Scanned {len(records)} screenshots in {desktop} ({_format_mb(payload['total_bytes'])}, PIL={HAS_PIL})")
    for r in records:
        flags = ",".join(r.flags) if r.flags else "-"
        print(f"- {r.filename} | {_format_mb(r.size_bytes):>8} | {r.recommendation:<21} | flags={flags}")
        if r.reason:
            print(f"    -> {r.reason}")
    return 0


def cmd_trash(args: argparse.Namespace) -> int:
    desktop = Path(args.desktop).expanduser().resolve()
    targets: List[tuple[Path, str]] = []

    if args.decisions_json:
        data = json.loads(Path(args.decisions_json).read_text(encoding="utf-8"))
        for item in data:
            if item.get("action") == "trash":
                targets.append((desktop / item["filename"], item.get("reason", "")))
    elif args.auto_candidates:
        records = scan_desktop(desktop)
        for r in records:
            if r.recommendation == "auto_trash_candidate":
                targets.append((Path(r.path), r.reason))
    else:
        for name in args.files:
            p = Path(name)
            if not p.is_absolute():
                p = desktop / name
            targets.append((p, args.reason or "Manual cleanup"))

    results = [
        safe_trash_file(
            path,
            desktop_dir=desktop,
            reason=reason,
            allow_sandbox_fallback=not args.no_sandbox_fallback,
            dry_run=args.dry_run,
        )
        for path, reason in targets
    ]
    freed = sum(r.size_bytes for r in results if r.method in {"macos_trash", "finder_applescript", "sandbox_staging"})
    summary = {
        "count": len(results),
        "freed_bytes": freed,
        "freed_human": _format_mb(freed),
        "results": [r.to_dict() for r in results],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    desktop = Path(args.desktop).expanduser().resolve()
    restored = restore_from_staging(desktop, filename=args.filename)
    print(json.dumps({"restored_count": len(restored), "restored": restored}, ensure_ascii=False, indent=2))
    return 0


def cmd_flush(args: argparse.Namespace) -> int:
    desktop = Path(args.desktop).expanduser().resolve()
    results = flush_staging_to_system_trash(desktop)
    print(json.dumps({"flushed_count": len(results), "results": [r.to_dict() for r in results]}, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="desktop-screenshot-cleaner",
        description="Safe, two-stage macOS desktop screenshot cleaner.",
    )
    parser.add_argument(
        "--desktop",
        default=str(Path.home() / "Desktop"),
        help="Target desktop directory (default: ~/Desktop)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="Scan desktop screenshots and output heuristic signals.")
    p_scan.add_argument("--json", action="store_true", help="Output machine-readable JSON.")
    p_scan.set_defaults(func=cmd_scan)

    p_trash = sub.add_parser("trash", help="Safely move selected screenshots to Trash.")
    p_trash.add_argument("files", nargs="*", help="Screenshot filenames or paths to trash.")
    p_trash.add_argument("--decisions-json", help="Path to JSON array of {filename, action, reason}.")
    p_trash.add_argument("--auto-candidates", action="store_true", help="Trash only high-confidence local candidates.")
    p_trash.add_argument("--reason", default="", help="Reason recorded in audit log.")
    p_trash.add_argument("--dry-run", action="store_true", help="Preview without moving files.")
    p_trash.add_argument("--no-sandbox-fallback", action="store_true", help="Fail instead of using .screenshot-trash.")
    p_trash.set_defaults(func=cmd_trash)

    p_restore = sub.add_parser("restore", help="Restore files from .screenshot-trash back to Desktop.")
    p_restore.add_argument("--filename", default=None, help="Specific filename to restore (default: all).")
    p_restore.set_defaults(func=cmd_restore)

    p_flush = sub.add_parser("flush-trash", help="Flush .screenshot-trash into macOS system Trash.")
    p_flush.set_defaults(func=cmd_flush)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
