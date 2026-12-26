"""Unit tests for desktop-screenshot-cleaner (v0.3)."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from screenshot_cleaner.cli import main as cli_main
from screenshot_cleaner.detector import HAS_PIL, compute_sha256, is_default_screenshot, scan_desktop
from screenshot_cleaner.feedback import add_rule, load_rules, record_metrics, summarize_metrics
from screenshot_cleaner.state import clear_state, list_state_entries, record_state
from screenshot_cleaner.trash import TRASH_DIR_NAME, restore_from_staging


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


class TestScannerAndSafeTrash(unittest.TestCase):
    def test_cooldown_protection_and_hard_junk_bypass(self):
        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            ref_now = datetime(2026, 12, 24, 22, 0, 0)

            recent = desktop / "截屏2026-12-24 10.00.00.png"  # 12h old -> in cooldown
            old = desktop / "截屏2026-12-20 10.00.00.png"  # 108h old -> past cooldown

            if HAS_PIL:
                from PIL import Image, ImageDraw

                img = Image.new("RGB", (800, 600), color=(240, 240, 240))
                draw = ImageDraw.Draw(img)
                draw.rectangle([50, 50, 700, 500], fill=(30, 90, 180))
                img.save(recent)
                draw.rectangle([100, 100, 300, 300], fill=(200, 40, 40))
                img.save(old)
            else:
                recent.write_bytes(b"\x89PNG\r\n\x1a\n" + b"A" * 30_000)
                old.write_bytes(b"\x89PNG\r\n\x1a\n" + b"B" * 30_000)

            records = scan_desktop(desktop, cooldown_hours=72.0, now=ref_now, check_last_used=False)
            by_name = {r.filename: r for r in records}

            self.assertTrue(by_name[recent.name].in_cooldown)
            self.assertIn("cooldown_protected", by_name[recent.name].flags)
            self.assertFalse(by_name[old.name].in_cooldown)
            self.assertNotIn("cooldown_protected", by_name[old.name].flags)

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
            self.assertFalse(by_name[blank_path.name].needs_ai_review)

            self.assertIn("sidebar_diff_protected", by_name[p_b.name].flags)
            self.assertEqual(by_name[p_b.name].recommendation, "protect_sidebar_diff")

    def test_burst_cluster_grouping(self):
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
                    draw = ImageDraw.Draw(img)
                    draw.rectangle([20 + idx * 80, 40, 140 + idx * 80, 340], fill=(40 + idx * 30, 90, 170))
                    img.save(p)
                else:
                    p.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes([65 + idx]) * 35_000)

            records = scan_desktop(desktop, check_last_used=False)
            self.assertEqual(len(records), 5)
            for r in records:
                self.assertEqual(r.burst_cluster_id, "cluster-01")
                self.assertEqual(r.burst_cluster_size, 5)
                self.assertIn("burst_cluster", r.flags)

    def test_staging_restore_roundtrip(self):
        from screenshot_cleaner.trash import _move_to_staging_bin

        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            sample = desktop / "截屏2026-12-24 14.17.27.png"
            sample.write_bytes(b"fake-image-bytes")

            staged = _move_to_staging_bin(sample, desktop)
            self.assertFalse(sample.exists())
            self.assertTrue(staged.exists())
            self.assertEqual(staged.parent.name, TRASH_DIR_NAME)

            restored = restore_from_staging(desktop)
            self.assertEqual(len(restored), 1)
            self.assertTrue(sample.exists())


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
                reason="Refund pending 3 business days",
                ttl_days=7,
                now=t0,
            )

            # Before expiry (day 3): both skip AI review
            recs_day3 = scan_desktop(desktop, now=t0 + timedelta(days=3), check_last_used=False)
            by_name_d3 = {r.filename: r for r in recs_day3}
            self.assertEqual(by_name_d3[f_keep.name].recommendation, "cached_keep")
            self.assertFalse(by_name_d3[f_keep.name].needs_ai_review)
            self.assertEqual(by_name_d3[f_temp.name].recommendation, "cached_keep_until")
            self.assertFalse(by_name_d3[f_temp.name].needs_ai_review)

            # After expiry (day 8): f_keep stays cached, f_temp surfaces as expired_review
            recs_day8 = scan_desktop(desktop, now=t0 + timedelta(days=8), check_last_used=False)
            by_name_d8 = {r.filename: r for r in recs_day8}
            self.assertEqual(by_name_d8[f_keep.name].recommendation, "cached_keep")
            self.assertFalse(by_name_d8[f_keep.name].needs_ai_review)
            self.assertEqual(by_name_d8[f_temp.name].recommendation, "expired_review")
            self.assertTrue(by_name_d8[f_temp.name].needs_ai_review)
            self.assertIn("expired_review", by_name_d8[f_temp.name].flags)

            # Prune removes deleted files from state.json
            removed = clear_state(desktop, active_shas={compute_sha256(f_keep)})
            self.assertEqual(removed, 1)
            self.assertEqual(len(list_state_entries(desktop)), 1)

    def test_apply_auto_persists_state_while_shadow_does_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            f_keep = desktop / "截屏2026-12-26 10.00.00.png"
            f_temp = desktop / "截屏2026-12-26 11.00.00.png"
            f_keep.write_bytes(b"keep-content" * 3000)
            f_temp.write_bytes(b"temp-content" * 3000)

            decisions = desktop / "decisions.json"
            decisions.write_text(
                json.dumps(
                    [
                        {"filename": f_keep.name, "action": "keep", "reason": "Verified note"},
                        {"filename": f_temp.name, "action": "keep_until", "ttl_days": 5, "reason": "Delivery"},
                    ]
                ),
                encoding="utf-8",
            )

            # Shadow mode leaves state.json untouched by default
            rc_shadow = cli_main(["--desktop", str(desktop), "apply", "--mode", "shadow", "--decisions-json", str(decisions)])
            self.assertEqual(rc_shadow, 0)
            self.assertEqual(len(list_state_entries(desktop)), 0)

            # Auto mode persists both keep and keep_until
            rc_auto = cli_main(["--desktop", str(desktop), "apply", "--mode", "auto", "--decisions-json", str(decisions)])
            self.assertEqual(rc_auto, 0)
            entries = list_state_entries(desktop)
            self.assertEqual(len(entries), 2)
            actions = {e["filename"]: e["action"] for e in entries}
            self.assertEqual(actions[f_keep.name], "keep")
            self.assertEqual(actions[f_temp.name], "keep_until")


class TestFeedbackAndRolloutMetrics(unittest.TestCase):
    def test_feedback_rules_deduplication(self):
        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            r1 = add_rule(desktop, "Pricing pages under 72h should ask first", action="ask")
            r2 = add_rule(desktop, "Pricing pages under 72h should ask first", action="ask")
            self.assertEqual(r1["id"], r2["id"])
            self.assertEqual(len(load_rules(desktop)), 1)

    def test_shadow_mode_does_not_move_files_and_tracks_graduation(self):
        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            f_trash = desktop / "截屏2026-12-24 10.00.00.png"
            f_ask = desktop / "截屏2026-12-24 11.00.00.png"
            f_trash.write_bytes(b"junk")
            f_ask.write_bytes(b"gray-zone")

            decisions_file = desktop / "decisions.json"
            decisions_file.write_text(
                json.dumps(
                    [
                        {"filename": f_trash.name, "action": "trash", "reason": "blank"},
                        {"filename": f_ask.name, "action": "ask", "reason": "pricing page"},
                    ]
                ),
                encoding="utf-8",
            )

            rc = cli_main(
                [
                    "--desktop",
                    str(desktop),
                    "apply",
                    "--mode",
                    "shadow",
                    "--decisions-json",
                    str(decisions_file),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(f_trash.exists())
            self.assertTrue(f_ask.exists())

            base = datetime.now()
            for day in range(1, 7):
                record_metrics(
                    desktop,
                    mode="shadow",
                    total_scanned=5,
                    trash_count=1,
                    keep_count=3,
                    ask_count=1,
                    false_positives=0,
                    timestamp=base - timedelta(days=day),
                )

            summary = summarize_metrics(desktop, window_days=7, now=base + timedelta(minutes=1))
            self.assertEqual(summary["total_runs"], 7)
            self.assertEqual(summary["total_false_positives"], 0)
            self.assertLessEqual(summary["avg_ask_per_run"], 2.0)
            self.assertTrue(summary["ready_for_auto"])

            record_metrics(
                desktop,
                mode="feedback",
                total_scanned=0,
                trash_count=0,
                keep_count=0,
                ask_count=0,
                false_positives=1,
                timestamp=base,
            )
            summary_after_fp = summarize_metrics(desktop, window_days=7, now=base + timedelta(minutes=1))
            self.assertFalse(summary_after_fp["ready_for_auto"])


class TestOptInDailyArchiver(unittest.TestCase):
    def test_archives_only_aged_permanent_keep_by_day_and_restores(self):
        from screenshot_cleaner.archive import archive_eligible_screenshots, restore_from_archive

        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            archive_root = desktop / "截图归档"
            now = datetime(2026, 12, 30, 22, 0, 0)

            old_keep = desktop / "截屏2026-12-20 14.11.56.png"      # 10 days old, permanent keep -> ARCHIVE
            recent_keep = desktop / "截屏2026-12-28 10.00.00.png"   # 2 days old, permanent keep -> STAY
            old_temp = desktop / "截屏2026-12-19 22.18.40.png"      # 11 days old, keep_until -> NEVER ARCHIVE
            for f, tag in [(old_keep, b"old-keep"), (recent_keep, b"recent-keep"), (old_temp, b"old-temp")]:
                f.write_bytes(tag * 4000)

            record_state(desktop, compute_sha256(old_keep), old_keep.name, action="keep", reason="Course note", now=now)
            record_state(desktop, compute_sha256(recent_keep), recent_keep.name, action="keep", reason="Recent note", now=now)
            record_state(
                desktop,
                compute_sha256(old_temp),
                old_temp.name,
                action="keep_until",
                expires_at="2027-01-05",
                reason="Refund pending",
                now=now,
            )

            preview = archive_eligible_screenshots(
                desktop, archive_root, after_days=7.0, granularity="day", dry_run=True, now=now, check_last_used=False
            )
            self.assertEqual(len(preview), 1)
            self.assertEqual(preview[0].filename, old_keep.name)
            self.assertEqual(preview[0].bucket, "2026-12-20")
            self.assertTrue(old_keep.exists())

            moved = archive_eligible_screenshots(
                desktop, archive_root, after_days=7.0, granularity="day", dry_run=False, now=now, check_last_used=False
            )
            self.assertEqual(len(moved), 1)
            self.assertFalse(old_keep.exists())
            self.assertTrue((archive_root / "2026-12-20" / old_keep.name).exists())
            self.assertTrue(recent_keep.exists())
            self.assertTrue(old_temp.exists())

            index_file = archive_root / "INDEX.md"
            self.assertTrue(index_file.exists())
            index_txt = index_file.read_text(encoding="utf-8")
            self.assertIn("2026-12-20", index_txt)
            self.assertIn("Course note", index_txt)
            self.assertIn(old_keep.name, index_txt)

            restored = restore_from_archive(desktop, filename=old_keep.name)
            self.assertEqual(len(restored), 1)
            self.assertTrue(old_keep.exists())
            self.assertNotIn(old_keep.name, index_file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
