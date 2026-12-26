"""Streamlined command-line interface for desktop-screenshot-cleaner (v0.4.0)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional

from .archive import archive_eligible_screenshots, list_archived_entries, restore_from_archive
from .detector import HAS_PIL, compute_sha256, scan_desktop, scan_desktop_with_stats
from .feedback import add_rule, load_rules, record_metrics, summarize_metrics
from .ocr import HAS_VISION
from .state import clear_state, list_state_entries, record_state
from .store import (
    config_path,
    db_path,
    has_legacy_files,
    load_config,
    migrate_legacy_files,
    resolve_archive_dir,
)
from .trash import (
    flush_staging_to_system_trash,
    list_staged_files,
    restore_from_staging,
    safe_trash_file,
)
from .triage_pack import build_triage_sheets


def _format_mb(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def cmd_scan(args: argparse.Namespace) -> int:
    desktop = Path(args.desktop).expanduser().resolve()
    cfg = load_config(desktop)
    cooldown = args.cooldown_hours if args.cooldown_hours is not None else float(cfg["cooldown_hours"])
    use_ocr = bool(args.ocr or cfg.get("enable_ocr", False))

    records, perf = scan_desktop_with_stats(
        desktop,
        cooldown_hours=cooldown,
        check_last_used=not args.no_last_used,
        use_state_cache=not args.no_state_cache,
        enable_ocr=use_ocr,
    )
    rules = load_rules(desktop)
    needs_ai = [r for r in records if r.needs_ai_review]
    cached_skips = [r for r in records if r.recommendation in {"cached_keep", "cached_keep_until"}]
    expired = [r for r in records if r.recommendation == "expired_review"]

    payload = {
        "desktop": str(desktop),
        "pil_enabled": HAS_PIL,
        "ocr_available": HAS_VISION,
        "ocr_enabled": use_ocr and HAS_VISION,
        "cooldown_hours": cooldown,
        "state_cache_enabled": not args.no_state_cache,
        "total_screenshots": len(records),
        "needs_ai_review_count": len(needs_ai),
        "cached_skip_count": len(cached_skips),
        "expired_review_count": len(expired),
        "total_bytes": sum(r.size_bytes for r in records),
        "perf": perf,
        "feedback_rules": rules,
        "records": [r.to_dict() for r in records],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(
        f"Scanned {len(records)} screenshots in {desktop} "
        f"({_format_mb(payload['total_bytes'])}, {perf['elapsed_ms']}ms, "
        f"stat_hits={perf['stat_cache_hits']}/{len(records)}, "
        f"needs_ai={len(needs_ai)}, cached_skip={len(cached_skips)}, expired={len(expired)}, "
        f"PIL={HAS_PIL}, OCR={use_ocr and HAS_VISION}, cooldown={cooldown}h, rules={len(rules)})"
    )
    for r in records:
        flags = ",".join(r.flags) if r.flags else "-"
        cluster_tag = f" [{r.burst_cluster_id}:{r.burst_cluster_size}]" if r.burst_cluster_id else ""
        print(
            f"- {r.filename} | {_format_mb(r.size_bytes):>8} | age={r.age_hours:>5.1f}h "
            f"| {r.recommendation:<21} | flags={flags}{cluster_tag}"
        )
        if r.reason:
            print(f"    -> {r.reason}")
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    """Apply 4-tier (trash / keep / keep_until / ask) decisions in `shadow` or `auto` mode."""
    desktop = Path(args.desktop).expanduser().resolve()
    cfg = load_config(desktop)
    cooldown = args.cooldown_hours if args.cooldown_hours is not None else float(cfg["cooldown_hours"])
    decisions: List[Dict] = []

    if args.decisions_json:
        decisions = json.loads(Path(args.decisions_json).read_text(encoding="utf-8"))
    elif args.auto_candidates:
        records = scan_desktop(desktop, cooldown_hours=cooldown)
        for r in records:
            if r.recommendation == "auto_trash_candidate":
                decisions.append({"filename": r.filename, "action": "trash", "reason": r.reason})
            else:
                decisions.append({"filename": r.filename, "action": "keep", "reason": r.reason or "Needs review"})
    else:
        for name in args.files:
            decisions.append({"filename": Path(name).name, "action": "trash", "reason": args.reason or "Manual cleanup"})

    is_shadow = (args.mode == "shadow") or args.dry_run
    trash_items = [d for d in decisions if d.get("action") == "trash"]
    keep_items = [d for d in decisions if d.get("action") == "keep"]
    keep_until_items = [d for d in decisions if d.get("action") == "keep_until"]
    ask_items = [d for d in decisions if d.get("action") == "ask"]

    results = []
    for item in trash_items:
        p = Path(item["filename"])
        if not p.is_absolute():
            p = desktop / p.name
        results.append(
            safe_trash_file(
                p,
                desktop_dir=desktop,
                reason=item.get("reason", ""),
                allow_sandbox_fallback=not args.no_sandbox_fallback,
                dry_run=is_shadow,
            )
        )

    should_update_state = (not is_shadow and not args.no_state_update) or args.update_state
    state_updated: List[Dict] = []
    if should_update_state:
        for item in keep_items + keep_until_items:
            p = Path(item["filename"])
            if not p.is_absolute():
                p = desktop / p.name
            if not p.exists():
                continue
            sha = compute_sha256(p)
            entry = record_state(
                desktop_dir=desktop,
                sha256=sha,
                filename=p.name,
                action=item["action"],
                reason=item.get("reason", ""),
                expires_at=item.get("expires_at"),
                ttl_days=item.get("ttl_days"),
            )
            state_updated.append(entry)

    archive_results = []
    if args.archive_dir:
        archive_dir = resolve_archive_dir(desktop, args.archive_dir)
        after_days = (
            args.archive_after_days
            if args.archive_after_days is not None
            else float(cfg["archive_after_days"])
        )
        granularity = args.archive_granularity or str(cfg["archive_granularity"])
        archive_results = archive_eligible_screenshots(
            desktop_dir=desktop,
            archive_dir=archive_dir,
            after_days=after_days,
            granularity=granularity,
            dry_run=is_shadow,
        )

    freed = sum(
        r.size_bytes
        for r in results
        if r.method in {"macos_trash", "finder_applescript", "sandbox_staging"}
    )

    if not args.no_metrics:
        record_metrics(
            desktop_dir=desktop,
            mode="shadow" if is_shadow else "auto",
            total_scanned=len(decisions),
            trash_count=len(trash_items),
            keep_count=len(keep_items) + len(keep_until_items),
            ask_count=len(ask_items),
            notes=args.notes or "",
        )

    summary = {
        "mode": "shadow" if is_shadow else "auto",
        "counts": {
            "total": len(decisions),
            "trash": len(trash_items),
            "keep": len(keep_items),
            "keep_until": len(keep_until_items),
            "ask": len(ask_items),
            "archived": len(archive_results),
        },
        "freed_bytes": freed,
        "freed_human": _format_mb(freed),
        "state_updated_count": len(state_updated),
        "trash_results": [r.to_dict() for r in results],
        "archive_results": [r.to_dict() for r in archive_results],
        "ask_items": ask_items,
        "keep_items": keep_items,
        "keep_until_items": keep_until_items,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def cmd_archive(args: argparse.Namespace) -> int:
    desktop = Path(args.desktop).expanduser().resolve()
    cfg = load_config(desktop)
    archive_dir = resolve_archive_dir(desktop, args.archive_dir)
    after_days = args.after_days if args.after_days is not None else float(cfg["archive_after_days"])
    granularity = args.granularity or str(cfg["archive_granularity"])
    is_dry = (args.mode == "shadow") or args.dry_run

    results = archive_eligible_screenshots(
        desktop_dir=desktop,
        archive_dir=archive_dir,
        after_days=after_days,
        granularity=granularity,
        dry_run=is_dry,
    )
    print(
        json.dumps(
            {
                "mode": "shadow" if is_dry else "auto",
                "archive_dir": str(archive_dir),
                "after_days": after_days,
                "granularity": granularity,
                "archived_count": len(results),
                "results": [r.to_dict() for r in results],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_undo(args: argparse.Namespace) -> int:
    """Unified reversible rollback from `.screenshot-trash/` and/or archive directory."""
    desktop = Path(args.desktop).expanduser().resolve()
    restored_trash: List[Dict] = []
    restored_archive: List[str] = []

    if args.source in {"trash", "all"}:
        restored_trash = restore_from_staging(desktop, filename=args.filename)
    if args.source in {"archive", "all"}:
        restored_archive = restore_from_archive(desktop, filename=args.filename)

    print(
        json.dumps(
            {
                "source": args.source,
                "restored_trash_count": len(restored_trash),
                "restored_archive_count": len(restored_archive),
                "restored_trash": restored_trash,
                "restored_archive": restored_archive,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    """Unified health, cache, staging bin, archive, and rollout graduation dashboard."""
    desktop = Path(args.desktop).expanduser().resolve()
    cfg = load_config(desktop)
    records = scan_desktop(desktop, check_last_used=False, use_state_cache=True)
    staged = list_staged_files(desktop)
    archived = list_archived_entries(desktop)
    rules = load_rules(desktop)
    metrics = summarize_metrics(desktop, window_days=args.days)

    payload = {
        "desktop": str(desktop),
        "db_path": str(db_path(desktop)),
        "config_path": str(config_path(desktop)),
        "legacy_files_present": has_legacy_files(desktop),
        "config": cfg,
        "desktop_screenshots": {
            "total": len(records),
            "bytes": sum(r.size_bytes for r in records),
            "human": _format_mb(sum(r.size_bytes for r in records)),
            "needs_ai": sum(1 for r in records if r.needs_ai_review),
            "cached_keep": sum(1 for r in records if r.recommendation == "cached_keep"),
            "cached_keep_until": sum(1 for r in records if r.recommendation == "cached_keep_until"),
            "expired_review": sum(1 for r in records if r.recommendation == "expired_review"),
        },
        "staging_trash": {
            "files": len(staged),
            "bytes": sum(p.stat().st_size for p in staged),
            "human": _format_mb(sum(p.stat().st_size for p in staged)),
        },
        "archive": {
            "dir": str(resolve_archive_dir(desktop)),
            "active_entries": len(archived),
        },
        "rules_count": len(rules),
        "rollout": metrics,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_state(args: argparse.Namespace) -> int:
    desktop = Path(args.desktop).expanduser().resolve()
    if args.st_cmd == "list":
        entries = list_state_entries(desktop)
        print(json.dumps({"count": len(entries), "entries": entries}, ensure_ascii=False, indent=2))
        return 0
    if args.st_cmd == "set":
        p = Path(args.filename)
        if not p.is_absolute():
            p = desktop / p.name
        if not p.exists():
            print(json.dumps({"error": f"File not found: {p}"}, ensure_ascii=False), file=sys.stderr)
            return 1
        entry = record_state(
            desktop_dir=desktop,
            sha256=compute_sha256(p),
            filename=p.name,
            action=args.action,
            reason=args.reason or "",
            expires_at=args.expires_at,
            ttl_days=args.ttl_days,
        )
        print(json.dumps(entry, ensure_ascii=False, indent=2))
        return 0
    if args.st_cmd == "clear":
        active_shas = None
        if args.prune:
            records = scan_desktop(desktop, check_last_used=False, use_state_cache=False)
            active_shas = {r.sha256 for r in records}
        removed = clear_state(
            desktop_dir=desktop,
            filename=args.filename,
            active_shas=active_shas,
            clear_all=args.all,
        )
        print(json.dumps({"removed": removed}, ensure_ascii=False, indent=2))
        return 0
    return 1


def cmd_feedback(args: argparse.Namespace) -> int:
    desktop = Path(args.desktop).expanduser().resolve()
    if args.fb_cmd == "add":
        entry = add_rule(desktop, rule=args.rule, action=args.action, source_file=args.source_file)
        print(json.dumps(entry, ensure_ascii=False, indent=2))
        return 0
    if args.fb_cmd == "record-fp":
        entry = record_metrics(
            desktop_dir=desktop,
            mode="feedback",
            total_scanned=0,
            trash_count=0,
            keep_count=0,
            ask_count=0,
            false_positives=args.count,
            notes=args.notes or "User-reported false positive",
        )
        print(json.dumps(entry, ensure_ascii=False, indent=2))
        return 0
    rules = load_rules(desktop)
    print(json.dumps({"count": len(rules), "rules": rules}, ensure_ascii=False, indent=2))
    return 0


def cmd_pack(args: argparse.Namespace) -> int:
    """Pack `needs_ai_review` screenshots into compact numbered contact sheets."""
    desktop = Path(args.desktop).expanduser().resolve()
    cfg = load_config(desktop)
    cooldown = args.cooldown_hours if args.cooldown_hours is not None else float(cfg["cooldown_hours"])
    records, perf = scan_desktop_with_stats(
        desktop,
        cooldown_hours=cooldown,
        check_last_used=False,
        use_state_cache=not args.no_state_cache,
    )
    out_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else None
    result = build_triage_sheets(
        desktop_dir=desktop,
        records=records,
        output_dir=out_dir,
        cols=args.cols,
        rows=args.rows,
        tile_width=args.tile_width,
        tile_height=args.tile_height,
        cooldown_hours=cooldown,
    )
    result["scan_perf"] = perf
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_migrate(args: argparse.Namespace) -> int:
    desktop = Path(args.desktop).expanduser().resolve()
    result = migrate_legacy_files(desktop, move_legacy=not args.keep_legacy_in_place)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_flush(args: argparse.Namespace) -> int:
    desktop = Path(args.desktop).expanduser().resolve()
    results = flush_staging_to_system_trash(desktop)
    print(json.dumps({"flushed_count": len(results), "results": [r.to_dict() for r in results]}, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="desktop-screenshot-cleaner",
        description="Safe, two-stage macOS desktop screenshot cleaner (v0.4.0).",
    )
    parser.add_argument(
        "--desktop",
        default=str(Path.home() / "Desktop"),
        help="Target desktop directory (default: ~/Desktop)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="Scan desktop screenshots with heuristic + SQLite lifecycle signals.")
    p_scan.add_argument("--json", action="store_true", help="Output machine-readable JSON.")
    p_scan.add_argument("--cooldown-hours", type=float, default=None, help="Override cooldown window in hours.")
    p_scan.add_argument("--no-last-used", action="store_true", help="Skip macOS mdls kMDItemLastUsedDate lookup.")
    p_scan.add_argument("--no-state-cache", action="store_true", help="Ignore SQLite state cache.")
    p_scan.add_argument("--ocr", action="store_true", help="Enable optional local Apple Vision OCR hints.")
    p_scan.set_defaults(func=cmd_scan)

    p_pack = sub.add_parser("pack", help="Pack needs_ai_review screenshots into numbered 2x2 contact-sheet JPEGs.")
    p_pack.add_argument("--cols", type=int, default=2, help="Grid columns per sheet (default: 2).")
    p_pack.add_argument("--rows", type=int, default=2, help="Grid rows per sheet (default: 2).")
    p_pack.add_argument("--tile-width", type=int, default=760, help="Tile width in pixels (default: 760).")
    p_pack.add_argument("--tile-height", type=int, default=480, help="Tile height in pixels (default: 480).")
    p_pack.add_argument("--cooldown-hours", type=float, default=None, help="Override cooldown window in hours.")
    p_pack.add_argument("--no-state-cache", action="store_true", help="Ignore SQLite state cache.")
    p_pack.add_argument("--output-dir", default=None, help="Optional output directory for contact sheets.")
    p_pack.set_defaults(func=cmd_pack)

    p_apply = sub.add_parser("apply", help="Apply 4-tier decisions (trash/keep/keep_until/ask) in shadow or auto mode.")
    p_apply.add_argument("files", nargs="*", help="Screenshot filenames or paths to trash.")
    p_apply.add_argument("--decisions-json", help="Path to JSON array of {filename, action, reason, expires_at?, ttl_days?}.")
    p_apply.add_argument("--auto-candidates", action="store_true", help="Target high-confidence local candidates.")
    p_apply.add_argument("--cooldown-hours", type=float, default=None, help="Override cooldown window in hours.")
    p_apply.add_argument("--mode", choices=["shadow", "auto"], default="shadow", help="shadow (no moves) or auto (safe move).")
    p_apply.add_argument("--reason", default="", help="Reason recorded in audit log.")
    p_apply.add_argument("--notes", default="", help="Optional notes recorded in metrics.")
    p_apply.add_argument("--dry-run", action="store_true", help="Preview without moving files.")
    p_apply.add_argument("--no-metrics", action="store_true", help="Skip recording rollout metrics.")
    p_apply.add_argument("--update-state", action="store_true", help="Persist keep/keep_until decisions even in shadow mode.")
    p_apply.add_argument("--no-state-update", action="store_true", help="Skip updating state cache in auto mode.")
    p_apply.add_argument("--archive-dir", default=None, help="Optional opt-in archive root for aged permanent keep screenshots.")
    p_apply.add_argument("--archive-after-days", type=float, default=None, help="Minimum age in days before archiving.")
    p_apply.add_argument("--archive-granularity", choices=["day", "month"], default=None, help="Archive subfolder granularity.")
    p_apply.add_argument("--no-sandbox-fallback", action="store_true", help="Fail instead of using .screenshot-trash.")
    p_apply.set_defaults(func=cmd_apply)

    p_arch = sub.add_parser("archive", help="Opt-in daily/monthly archiver for aged permanent keep screenshots.")
    p_arch.add_argument("--archive-dir", default=None, help="Archive root directory (default from config.json: ClipArchive).")
    p_arch.add_argument("--after-days", type=float, default=None, help="Minimum age in days before archiving (default: 7).")
    p_arch.add_argument("--granularity", choices=["day", "month"], default=None, help="day (YYYY-MM-DD) or month (YYYY-MM).")
    p_arch.add_argument("--mode", choices=["shadow", "auto"], default="shadow", help="shadow (preview) or auto (move).")
    p_arch.add_argument("--dry-run", action="store_true", help="Preview without moving files.")
    p_arch.set_defaults(func=cmd_archive)

    p_undo = sub.add_parser("undo", help="Restore files from .screenshot-trash and/or ClipArchive back to Desktop.")
    p_undo.add_argument("--from", dest="source", choices=["trash", "archive", "all"], default="trash", help="Restore target (default: trash).")
    p_undo.add_argument("--filename", default=None, help="Specific filename to restore (default: all).")
    p_undo.set_defaults(func=cmd_undo)

    p_status = sub.add_parser("status", help="Show unified desktop, cache, staging bin, archive, and rollout graduation status.")
    p_status.add_argument("--days", type=int, default=None, help="Optional lookback window in days (default: cumulative).")
    p_status.set_defaults(func=cmd_status)

    p_state = sub.add_parser("state", help="Manage per-screenshot SHA-256 lifecycle state cache.")
    st_sub = p_state.add_subparsers(dest="st_cmd", required=True)
    st_sub.add_parser("list", help="List cached screenshot decisions and expiry status.")
    p_st_set = st_sub.add_parser("set", help="Set keep or keep_until state for a screenshot.")
    p_st_set.add_argument("filename", help="Screenshot filename or path.")
    p_st_set.add_argument("--action", choices=["keep", "keep_until"], required=True)
    p_st_set.add_argument("--expires-at", default=None, help="ISO date/datetime for keep_until (e.g. 2027-01-05).")
    p_st_set.add_argument("--ttl-days", type=float, default=None, help="Days until re-review for keep_until.")
    p_st_set.add_argument("--reason", default="", help="Why this screenshot is kept.")
    p_st_clr = st_sub.add_parser("clear", help="Remove entries from state cache.")
    p_st_clr.add_argument("--filename", default=None, help="Remove cache entry for a single filename.")
    p_st_clr.add_argument("--prune", action="store_true", help="Remove cache entries for files no longer on Desktop.")
    p_st_clr.add_argument("--all", action="store_true", help="Clear the entire state cache.")
    p_state.set_defaults(func=cmd_state)

    p_fb = sub.add_parser("feedback", help="Manage persistent user correction rules and false-positive logs.")
    fb_sub = p_fb.add_subparsers(dest="fb_cmd", required=True)
    p_fb_add = fb_sub.add_parser("add", help="Add a correction rule.")
    p_fb_add.add_argument("--rule", required=True, help="Natural-language preference or correction.")
    p_fb_add.add_argument("--action", choices=["trash", "keep", "keep_until", "ask"], required=True)
    p_fb_add.add_argument("--source-file", default=None, help="Optional screenshot filename that triggered this rule.")
    fb_sub.add_parser("list", help="List saved correction rules.")
    p_fb_fp = fb_sub.add_parser("record-fp", help="Record user-reported false positive(s).")
    p_fb_fp.add_argument("--count", type=int, default=1, help="Number of false positives.")
    p_fb_fp.add_argument("--notes", default="", help="What was misclassified.")
    p_fb.set_defaults(func=cmd_feedback)

    p_mig = sub.add_parser("migrate", help="Migrate legacy v0.3 JSON files into .screenshot-cleaner/cleaner.db.")
    p_mig.add_argument("--keep-legacy-in-place", action="store_true", help="Import without moving old JSON files to legacy-backup/.")
    p_mig.set_defaults(func=cmd_migrate)

    p_flush = sub.add_parser("flush-trash", help="Flush .screenshot-trash PNGs into macOS system Trash.")
    p_flush.set_defaults(func=cmd_flush)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
