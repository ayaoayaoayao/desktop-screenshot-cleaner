"""Unit tests for desktop-screenshot-cleaner (v0.2)."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from screenshot_cleaner.cli import main as cli_main
from screenshot_cleaner.detector import HAS_PIL, is_default_screenshot, scan_desktop
from screenshot_cleaner.feedback import add_rule, load_rules, record_metrics, summarize_metrics
from screenshot_cleaner.trash import TRASH_DIR_NAME, restore_from_staging, safe_trash_file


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
                # Slightly different image so not exact duplicate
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

            self.assertIn("sidebar_diff_protected", by_name[p_b.name].flags)
            self.assertEqual(by_name[p_b.name].recommendation, "protect_sidebar_diff")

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

            # Simulate 6 more clean runs -> total 7 runs, 0 FP, avg_ask <= 2.0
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

            # Recording a false positive blocks auto graduation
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


if __name__ == "__main__":
    unittest.main()
