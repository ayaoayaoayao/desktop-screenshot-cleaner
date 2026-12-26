"""Unit tests for desktop-screenshot-cleaner (v0.4.0)."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from screenshot_cleaner.archive import archive_eligible_screenshots, restore_from_archive
from screenshot_cleaner.cli import main as cli_main
from screenshot_cleaner.detector import (
    HAS_PIL,
    compute_sha256,
    is_default_screenshot,
    scan_desktop,
    scan_desktop_with_stats,
)
from screenshot_cleaner.feedback import add_rule, load_rules, record_metrics, summarize_metrics
from screenshot_cleaner.state import clear_state, list_state_entries, record_state
from screenshot_cleaner.store import (
    CLEANER_DIR_NAME,
    LEGACY_BACKUP_DIR_NAME,
    LEGACY_RULES_FILENAME,
    db_path,
    has_legacy_files,
    migrate_legacy_files,
)
from screenshot_cleaner.trash import TRASH_DIR_NAME, list_staged_files, restore_from_staging
from screenshot_cleaner.triage_pack import build_triage_sheets


class TestFilenameMatcher(unittest.TestCase):
    def test_matches_default_macos_names(self):
        self.assertTrue(is_default_screenshot("截屏2026-12-23 14.11.56.png"))
        self.assertTrue(is_default_screenshot("截屏2026-12-23 14.11.56 (2).png"))
        self.assertTrue(is_default_screenshot("Screenshot 2026-12-23 at 14.11.56.png"))
        self.assertTrue(is_default_screenshot("Screen Shot 2026-12-23 at 2.11.56 PM.png"))

    def test_ignores_renamed_and_non_screenshots(self):
        self.assertFalse(is_default_screenshot("receipt_2026.png"))
        self.assertFalse(is_default_screenshot("notes.pdf"))
        self.assertFalse(is_default_screenshot(".DS_Store"))


class TestScannerStatCacheAndSafeTrash(unittest.TestCase):
    def test_stat_cache_fast_path_skips_rehash_and_decode(self):
        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            p1 = desktop / "截屏2026-12-24 10.00.00.png"
            p2 = desktop / "截屏2026-12-24 10.05.00.png"
            if HAS_PIL:
                from PIL import Image, ImageDraw

                for idx, p in enumerate((p1, p2)):
                    img = Image.new("RGB", (600, 400), color=(235, 235, 235))
                    ImageDraw.Draw(img).rectangle([40 + idx * 60, 40, 300, 300], fill=(30, 90, 180))
                    img.save(p)
            else:
                p1.write_bytes(b"\x89PNG\r\n\x1a\n" + b"A" * 30_000)
                p2.write_bytes(b"\x89PNG\r\n\x1a\n" + b"B" * 30_000)

            recs_cold, perf_cold = scan_desktop_with_stats(desktop, check_last_used=False)
            self.assertEqual(len(recs_cold), 2)
            self.assertEqual(perf_cold["stat_cache_hits"], 0)
            self.assertEqual(perf_cold["stat_cache_misses"], 2)
            self.assertGreater(perf_cold["bytes_hashed"], 0)

            recs_warm, perf_warm = scan_desktop_with_stats(desktop, check_last_used=False)
            self.assertEqual(len(recs_warm), 2)
            self.assertEqual(perf_warm["stat_cache_hits"], 2)
            self.assertEqual(perf_warm["stat_cache_misses"], 0)
            self.assertEqual(perf_warm["bytes_hashed"], 0)
            self.assertEqual(perf_warm["pil_decodes"], 0)

    def test_cooldown_protection_and_hard_junk_bypass(self):
        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            ref_now = datetime(2026, 12, 24, 22, 0, 0)

            recent = desktop / "截屏2026-12-24 10.00.00.png"
            old = desktop / "截屏2026-12-20 10.00.00.png"
            recent.write_bytes(b"\x89PNG\r\n\x1a\n" + b"A" * 30_000)
            old.write_bytes(b"\x89PNG\r\n\x1a\n" + b"B" * 30_000)

            records = scan_desktop(desktop, cooldown_hours=72.0, now=ref_now, check_last_used=False)
            by_name = {r.filename: r for r in records}
            self.assertTrue(by_name[recent.name].in_cooldown)
            self.assertIn("cooldown_protected", by_name[recent.name].flags)
            self.assertFalse(by_name[old.name].in_cooldown)

    @unittest.skipUnless(HAS_PIL, "Pillow required for split-region dHash tests")
    def test_split_screen_sidebar_protection_and_micro_blank(self):
        from PIL import Image, ImageDraw

        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            blank = Image.new("RGB", (200, 180), color=(250, 250, 250))
            blank_path = desktop / "截屏2026-12-22 22.06.32.png"
            blank.save(blank_path)

            img_a = Image.new("RGB", (1000, 600), color=(245, 245, 245))
            draw_a = ImageDraw.Draw(img_a)
            for i in range(0, 650, 40):
                draw_a.rectangle([20 + i, 50, 50 + i, 500], fill=(40, 80, 160))
            for y in range(40, 240, 30):
                draw_a.rectangle([730, y, 970, y + 12], fill=(20, 20, 20))
            p_a = desktop / "截屏2026-12-23 14.11.56.png"
            img_a.save(p_a)

            img_b = img_a.copy()
            draw_b = ImageDraw.Draw(img_b)
            draw_b.rectangle([700, 0, 1000, 600], fill=(245, 245, 245))
            for x in range(730, 960, 40):
                draw_b.ellipse([x, 300, x + 30, 550], fill=(180, 40, 40))
            p_b = desktop / "截屏2026-12-23 14.19.32.png"
            img_b.save(p_b)

            records = scan_desktop(desktop, check_last_used=False)
            by_name = {r.filename: r for r in records}
            self.assertIn("micro_blank_accidental", by_name[blank_path.name].flags)
            self.assertEqual(by_name[blank_path.name].recommendation, "auto_trash_candidate")
            self.assertIn("sidebar_diff_protected", by_name[p_b.name].flags)
            self.assertEqual(by_name[p_b.name].recommendation, "protect_sidebar_diff")

    def test_burst_cluster_grouping_and_contact_sheet_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            timestamps = [
                "截屏2026-12-25 16.01.05.png",
                "截屏2026-12-25 16.01.09.png",
                "截屏2026-12-25 16.01.14.png",
                "截屏2026-12-25 16.01.21.png",
                "截屏2026-12-25 16.01.25.png",
            ]
            for idx, name in enumerate(timestamps):
                p = desktop / name
                if HAS_PIL:
                    from PIL import Image, ImageDraw

                    img = Image.new("RGB", (600, 400), color=(230, 230, 230))
                    ImageDraw.Draw(img).rectangle([20 + idx * 80, 40, 140 + idx * 80, 340], fill=(40 + idx * 30, 90, 170))
                    img.save(p)
                else:
                    p.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes([65 + idx]) * 35_000)

            records = scan_desktop(desktop, check_last_used=False)
            self.assertEqual(len(records), 5)
            for r in records:
                self.assertEqual(r.burst_cluster_id, "cluster-01")

            packed = build_triage_sheets(desktop, records=records)
            self.assertEqual(packed["total_pending"], 5)
            self.assertEqual(packed["burst_frames_collapsed"], 2)  # 5 -> 3 reps
            if HAS_PIL:
                self.assertEqual(packed["sheets_generated"], 1)
                self.assertTrue(Path(packed["sheets"][0]).exists())

    def test_staging_pure_png_and_undo_roundtrip(self):
        from screenshot_cleaner.trash import _move_to_staging_bin

        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            sample = desktop / "截屏2026-12-24 14.17.27.png"
            sample.write_bytes(b"fake-image-bytes")

            staged = _move_to_staging_bin(sample, desktop)
            self.assertFalse(sample.exists())
            self.assertTrue(staged.exists())
            self.assertEqual(len(list_staged_files(desktop)), 1)

            rc = cli_main(["--desktop", str(desktop), "undo", "--from", "trash"])
            self.assertEqual(rc, 0)
            self.assertTrue(sample.exists())


class TestSQLiteMigrationAndPhysicalSeparation(unittest.TestCase):
    def test_legacy_v03_migration_is_lossless_and_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            trash_dir = desktop / TRASH_DIR_NAME
            trash_dir.mkdir(parents=True)

            # Seed legacy v0.3 files
            (desktop / LEGACY_RULES_FILENAME).write_text(
                json.dumps([{"id": "rule-001", "created_at": "2026-12-26T10:00:00", "action": "keep", "rule": "Keep study slides"}]),
                encoding="utf-8",
            )
            (trash_dir / "state.json").write_text(
                json.dumps({"abc123": {"sha256": "abc123", "filename": "截屏2026-12-25 10.00.00.png", "action": "keep", "reason": "Note", "decided_at": "2026-12-26T10:00:00", "expires_at": None}}),
                encoding="utf-8",
            )
            (trash_dir / "metrics.jsonl").write_text(
                json.dumps({"timestamp": "2026-12-25T13:00:00", "mode": "shadow", "total_scanned": 10, "trash_count": 2, "keep_count": 7, "ask_count": 1, "false_positives": 0, "notes": ""}) + "\n",
                encoding="utf-8",
            )
            (trash_dir / "manifest.json").write_text(
                json.dumps([{"filename": "截屏2026-12-24 10.00.00.png", "original_path": "/tmp/a.png", "method": "sandbox_staging", "destination": "/tmp/.screenshot-trash/a.png", "reason": "dup", "size_bytes": 100, "timestamp": "2026-12-25T13:00:00"}]),
                encoding="utf-8",
            )
            (trash_dir / "archive-manifest.json").write_text(
                json.dumps([{"filename": "截屏2026-12-22 10.00.00.png", "original_path": "/tmp/b.png", "destination": "/tmp/ClipArchive/2026-12-22/b.png", "bucket": "2026-12-22", "size_bytes": 200, "status": "archived", "timestamp": "2026-12-26T10:00:00", "summary": "Course"}]),
                encoding="utf-8",
            )
            (trash_dir / "截屏2026-12-24 10.00.00.png").write_bytes(b"png-bytes")

            self.assertTrue(has_legacy_files(desktop))
            res1 = migrate_legacy_files(desktop, move_legacy=True)
            self.assertEqual(res1["db_totals"], {"states": 1, "rules": 1, "metrics": 1, "trash_manifest": 1, "archive_manifest": 1})
            self.assertTrue(db_path(desktop).exists())
            self.assertFalse(has_legacy_files(desktop))

            # Verify .screenshot-trash/ now contains ONLY the PNG
            remaining_in_trash = [p.name for p in trash_dir.iterdir()]
            self.assertEqual(remaining_in_trash, ["截屏2026-12-24 10.00.00.png"])

            # Verify backups exist in .screenshot-cleaner/legacy-backup/
            backup_dir = desktop / CLEANER_DIR_NAME / LEGACY_BACKUP_DIR_NAME
            self.assertEqual(len(list(backup_dir.iterdir())), 5)

            # Second migration is a clean idempotent no-op
            res2 = migrate_legacy_files(desktop, move_legacy=True)
            self.assertEqual(res2["db_totals"], res1["db_totals"])
            self.assertEqual(res2["moved_legacy_files"], [])


class TestLifecycleStateCache(unittest.TestCase):
    def test_cached_keep_and_keep_until_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            f_keep = desktop / "截屏2026-12-23 14.11.56.png"
            f_temp = desktop / "截屏2026-12-25 22.18.40.png"
            f_keep.write_bytes(b"study-note-bytes" * 3000)
            f_temp.write_bytes(b"refund-proof-bytes" * 3000)

            t0 = datetime(2026, 12, 26, 18, 0, 0)
            record_state(desktop, compute_sha256(f_keep), f_keep.name, action="keep", reason="Course note", now=t0)
            record_state(
                desktop,
                compute_sha256(f_temp),
                f_temp.name,
                action="keep_until",
                reason="Refund pending",
                ttl_days=7,
                now=t0,
            )

            recs_d3 = scan_desktop(desktop, now=t0 + timedelta(days=3), check_last_used=False)
            by_d3 = {r.filename: r for r in recs_d3}
            self.assertEqual(by_d3[f_keep.name].recommendation, "cached_keep")
            self.assertEqual(by_d3[f_temp.name].recommendation, "cached_keep_until")

            recs_d8 = scan_desktop(desktop, now=t0 + timedelta(days=8), check_last_used=False)
            by_d8 = {r.filename: r for r in recs_d8}
            self.assertEqual(by_d8[f_temp.name].recommendation, "expired_review")
            self.assertTrue(by_d8[f_temp.name].needs_ai_review)

            removed = clear_state(desktop, active_shas={compute_sha256(f_keep)})
            self.assertEqual(removed, 1)
            self.assertEqual(len(list_state_entries(desktop)), 1)


class TestFeedbackAndCumulativeGraduation(unittest.TestCase):
    def test_feedback_rules_deduplication(self):
        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            r1 = add_rule(desktop, "Pricing pages under 72h should ask first", action="ask")
            r2 = add_rule(desktop, "Pricing pages under 72h should ask first", action="ask")
            self.assertEqual(r1["id"], r2["id"])
            self.assertEqual(len(load_rules(desktop)), 1)

    def test_five_cumulative_runs_graduate_across_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            base = datetime(2026, 12, 26, 22, 0, 0)
            # Spread 5 runs across 15 calendar days (gaps shouldn't expire progress)
            for offset_days in (0, 3, 7, 11, 15):
                record_metrics(
                    desktop,
                    mode="shadow",
                    total_scanned=6,
                    trash_count=2,
                    keep_count=3,
                    ask_count=1,
                    false_positives=0,
                    timestamp=base - timedelta(days=offset_days),
                )

            summary = summarize_metrics(desktop)
            self.assertEqual(summary["evaluation_mode"], "cumulative")
            self.assertEqual(summary["total_runs"], 5)
            self.assertTrue(summary["ready_for_auto"])

            # Recording 1 false positive immediately blocks graduation
            record_metrics(desktop, mode="feedback", total_scanned=0, trash_count=0, keep_count=0, ask_count=0, false_positives=1, timestamp=base)
            self.assertFalse(summarize_metrics(desktop)["ready_for_auto"])


class TestOptInDailyArchiver(unittest.TestCase):
    def test_archives_only_aged_permanent_keep_by_day_and_restores(self):
        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            archive_root = desktop / "ClipArchive"
            now = datetime(2026, 12, 30, 22, 0, 0)

            old_keep = desktop / "截屏2026-12-20 14.11.56.png"
            recent_keep = desktop / "截屏2026-12-28 10.00.00.png"
            old_temp = desktop / "截屏2026-12-19 22.18.40.png"
            for f, tag in [(old_keep, b"old-keep"), (recent_keep, b"recent-keep"), (old_temp, b"old-temp")]:
                f.write_bytes(tag * 4000)

            record_state(desktop, compute_sha256(old_keep), old_keep.name, action="keep", reason="Course note", now=now)
            record_state(desktop, compute_sha256(recent_keep), recent_keep.name, action="keep", reason="Recent note", now=now)
            record_state(desktop, compute_sha256(old_temp), old_temp.name, action="keep_until", expires_at="2027-01-05", reason="Refund pending", now=now)

            moved = archive_eligible_screenshots(
                desktop, archive_root, after_days=7.0, granularity="day", dry_run=False, now=now, check_last_used=False
            )
            self.assertEqual(len(moved), 1)
            self.assertFalse(old_keep.exists())
            self.assertTrue((archive_root / "2026-12-20" / old_keep.name).exists())
            self.assertTrue(recent_keep.exists())
            self.assertTrue(old_temp.exists())

            restored = restore_from_archive(desktop, filename=old_keep.name)
            self.assertEqual(len(restored), 1)
            self.assertTrue(old_keep.exists())


if __name__ == "__main__":
    unittest.main()
