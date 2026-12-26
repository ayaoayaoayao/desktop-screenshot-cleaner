"""Command-line interface for desktop-screenshot-cleaner (v0.3.1)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional

from .archive import archive_eligible_screenshots, restore_from_archive
from .detector import HAS_PIL, compute_sha256, scan_desktop
from .feedback import add_rule, load_rules, record_metrics, summarize_metrics
from .state import clear_state, list_state_entries, record_state
from .trash import flush_staging_to_system_trash, restore_from_staging, safe_trash_file


def _format_mb(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def cmd_scan(args: argparse.Namespace) -> int:
    desktop = Path(args.desktop).expanduser().resolve()
    records = scan_desktop(
        desktop,
        cooldown_hours=args.cooldown_hours,
        check_last_used=not args.no_last_used,
        use_state_cache=not args.no_state_cache,
    )
    rules = load_rules(desktop)
    needs_ai = [r for r in records if r.needs_ai_review]
    cached_skips = [r for r in records if r.recommendation in {"cached_keep", "cached_keep_until"}]
    expired = [r for r in records if r.recommendation == "expired_review"]

    payload = {
        "desktop": str(desktop),
        "pil_enabled": HAS_PIL,
        "cooldown_hours": args.cooldown_hours,
        "state_cache_enabled": not args.no_state_cache,
        "total_screenshots": len(records),
        "needs_ai_review_count": len(needs_ai),
        "cached_skip_count": len(cached_skips),
        "expired_review_count": len(expired),
        "total_bytes": sum(r.size_bytes for r in records),
        "feedback_rules": rules,
        "records": [r.to_dict() for r in records],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(
        f"Scanned {len(records)} screenshots in {desktop} "
        f"({_format_mb(payload['total_bytes'])}, needs_ai={len(needs_ai)}, "
        f"cached_skip={len(cached_skips)}, expired={len(expired)}, "
        f"PIL={HAS_PIL}, cooldown={args.cooldown_hours}h, rules={len(rules)})"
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
    decisions: List[Dict] = []

    if args.decisions_json:
        decisions = json.loads(Path(args.decisions_json).read_text(encoding="utf-8"))
    elif args.auto_candidates:
        records = scan_desktop(desktop, cooldown_hours=args.cooldown_hours)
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
        archive_dir = Path(args.archive_dir).expanduser().resolve() if args.archive_dir else (desktop / "ClipArchive") if args.archive_dir else (desktop / "ClipArchive")
        archive_results = archive_eligible_screenshots(
            desktop_dir=desktop,
            archive_dir=archive_dir,
            after_days=args.archive_after_days,
            granularity=args.archive_granularity,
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
    if args.restore:
        restored = restore_from_archive(desktop, filename=args.filename)
        print(json.dumps({"restored_count": len(restored), "restored": restored}, ensure_ascii=False, indent=2))
        return 0
    archive_dir = Path(args.archive_dir).expanduser().resolve() if args.archive_dir else (desktop / "ClipArchive")
    is_dry = (args.mode == "shadow") or args.dry_run
    results = archive_eligible_screenshots(
        desktop_dir=desktop,
        archive_dir=archive_dir,
        after_days=args.after_days,
        granularity=args.granularity,
        dry_run=is_dry,
    )
    print(
        json.dumps(
            {
                "mode": "shadow" if is_dry else "auto",
                "archive_dir": str(archive_dir),
                "after_days": args.after_days,
                "granularity": args.granularity,
                "archived_count": len(results),
                "results": [r.to_dict() for r in results],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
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


def cmd_feedback(args: argparse.Namespace) -> int:
    desktop = Path(args.desktop).expanduser().resolve()
    if args.fb_cmd == "add":
        entry = add_rule(desktop, rule=args.rule, action=args.action, source_file=args.source_file)
        print(json.dumps(entry, ensure_ascii=False, indent=2))
        return 0
    rules = load_rules(desktop)
    print(json.dumps({"count": len(rules), "rules": rules}, ensure_ascii=False, indent=2))
    return 0


def cmd_metrics(args: argparse.Namespace) -> int:
    desktop = Path(args.desktop).expanduser().resolve()
    if args.m_cmd == "record-fp":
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
    summary = summarize_metrics(desktop, window_days=args.days)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="desktop-screenshot-cleaner",
        description="Safe, two-stage macOS desktop screenshot cleaner (v0.3.1).",
    )
    parser.add_argument(
        "--desktop",
        default=str(Path.home() / "Desktop"),
        help="Target desktop directory (default: ~/Desktop)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="Scan desktop screenshots and output heuristic + lifecycle signals.")
    p_scan.add_argument("--json", action="store_true", help="Output machine-readable JSON.")
    p_scan.add_argument("--cooldown-hours", type=float, default=72.0, help="Cooldown window in hours (default: 72).")
    p_scan.add_argument("--no-last-used", action="store_true", help="Skip macOS mdls kMDItemLastUsedDate lookup.")
    p_scan.add_argument("--no-state-cache", action="store_true", help="Ignore .screenshot-trash/state.json cache.")
    p_scan.set_defaults(func=cmd_scan)

    for cmd_name, help_text in [
        ("apply", "Apply 4-tier decisions (trash/keep/keep_until/ask) in shadow or auto mode."),
        ("trash", "Alias for apply (defaults to auto mode for backward compatibility)."),
    ]:
        p = sub.add_parser(cmd_name, help=help_text)
        p.add_argument("files", nargs="*", help="Screenshot filenames or paths to trash.")
        p.add_argument("--decisions-json", help="Path to JSON array of {filename, action, reason, expires_at?, ttl_days?}.")
        p.add_argument("--auto-candidates", action="store_true", help="Target high-confidence local candidates.")
        p.add_argument("--cooldown-hours", type=float, default=72.0, help="Cooldown window in hours (default: 72).")
        p.add_argument(
            "--mode",
            choices=["shadow", "auto"],
            default="shadow" if cmd_name == "apply" else "auto",
            help="Rollout mode: shadow (suggest only, no file moves) or auto (move trash items safely).",
        )
        p.add_argument("--reason", default="", help="Reason recorded in audit log.")
        p.add_argument("--notes", default="", help="Optional notes recorded in metrics.jsonl.")
        p.add_argument("--dry-run", action="store_true", help="Preview without moving files.")
        p.add_argument("--no-metrics", action="store_true", help="Skip appending to metrics.jsonl.")
        p.add_argument("--update-state", action="store_true", help="Persist keep/keep_until decisions to state.json even in shadow mode.")
        p.add_argument("--no-state-update", action="store_true", help="Skip updating state.json in auto mode.")
        p.add_argument("--archive-dir", default=None, help="Optional opt-in archive root for aged permanent keep screenshots (default: disabled).")
        p.add_argument("--archive-after-days", type=float, default=7.0, help="Minimum age in days before archiving permanent keep screenshots (default: 7).")
        p.add_argument("--archive-granularity", choices=["day", "month"], default="day", help="Archive subfolder granularity: day (YYYY-MM-DD, default) or month (YYYY-MM).")
        p.add_argument("--no-sandbox-fallback", action="store_true", help="Fail instead of using .screenshot-trash.")
        p.set_defaults(func=cmd_apply)

    p_arch = sub.add_parser("archive", help="Opt-in daily/monthly archiver for aged permanent keep screenshots (never touches keep_until).")
    p_arch.add_argument("--archive-dir", default=None, help="Archive root directory (default: <desktop>/ClipArchive).")
    p_arch.add_argument("--after-days", type=float, default=7.0, help="Minimum age in days before archiving (default: 7).")
    p_arch.add_argument("--granularity", choices=["day", "month"], default="day", help="Folder granularity: day (YYYY-MM-DD, default) or month (YYYY-MM).")
    p_arch.add_argument("--mode", choices=["shadow", "auto"], default="shadow", help="shadow (preview only) or auto (move eligible keep screenshots).")
    p_arch.add_argument("--dry-run", action="store_true", help="Preview without moving files.")
    p_arch.add_argument("--restore", action="store_true", help="Restore archived screenshots back to Desktop.")
    p_arch.add_argument("--filename", default=None, help="Specific filename to restore when using --restore.")
    p_arch.set_defaults(func=cmd_archive)

    p_state = sub.add_parser("state", help="Manage per-screenshot SHA-256 lifecycle state cache (keep / keep_until).")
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

    p_restore = sub.add_parser("restore", help="Restore files from .screenshot-trash back to Desktop.")
    p_restore.add_argument("--filename", default=None, help="Specific filename to restore (default: all).")
    p_restore.set_defaults(func=cmd_restore)

    p_flush = sub.add_parser("flush-trash", help="Flush .screenshot-trash into macOS system Trash.")
    p_flush.set_defaults(func=cmd_flush)

    p_fb = sub.add_parser("feedback", help="Manage persistent user correction rules.")
    fb_sub = p_fb.add_subparsers(dest="fb_cmd", required=True)
    p_fb_add = fb_sub.add_parser("add", help="Add a correction rule.")
    p_fb_add.add_argument("--rule", required=True, help="Natural-language preference or correction.")
    p_fb_add.add_argument("--action", choices=["trash", "keep", "keep_until", "ask"], required=True)
    p_fb_add.add_argument("--source-file", default=None, help="Optional screenshot filename that triggered this rule.")
    fb_sub.add_parser("list", help="List saved correction rules.")
    p_fb.set_defaults(func=cmd_feedback)

    p_met = sub.add_parser("metrics", help="Track and summarize rollout metrics.")
    met_sub = p_met.add_subparsers(dest="m_cmd", required=True)
    p_met_sum = met_sub.add_parser("summary", help="Show 7-day rollout readiness summary.")
    p_met_sum.add_argument("--days", type=int, default=7, help="Lookback window in days (default: 7).")
    p_met_fp = met_sub.add_parser("record-fp", help="Record user-reported false positive(s).")
    p_met_fp.add_argument("--count", type=int, default=1, help="Number of false positives.")
    p_met_fp.add_argument("--notes", default="", help="What was misclassified.")
    p_met.set_defaults(func=cmd_metrics)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
