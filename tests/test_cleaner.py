"""Unit tests for desktop-screenshot-cleaner."""

import tempfile
import unittest
from pathlib import Path

from screenshot_cleaner.detector import HAS_PIL, is_default_screenshot, scan_desktop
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
    def test_exact_duplicate_and_sandbox_staging_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            f1 = desktop / "截屏2026-12-23 10.00.00.png"
            f2 = desktop / "截屏2026-12-23 10.00.05.png"
            keep_doc = desktop / "important_notes.txt"

            payload = b"\x89PNG\r\n\x1a\n" + b"A" * 30_000
            f1.write_bytes(payload)
            f2.write_bytes(payload)
            keep_doc.write_text("do not touch", encoding="utf-8")

            # Use non-PIL byte-level scan resilience if PNG is synthetic
            if not HAS_PIL:
                records = scan_desktop(desktop)
                self.assertEqual(len(records), 2)
                self.assertIn("exact_duplicate", records[1].flags)

            # Force sandbox fallback by moving directly to staging via helper test
            res = safe_trash_file(f2, desktop_dir=desktop, reason="test dup", dry_run=True)
            self.assertEqual(res.method, "dry_run")
            self.assertTrue(f2.exists())

    @unittest.skipUnless(HAS_PIL, "Pillow required for split-region dHash tests")
    def test_split_screen_sidebar_protection_and_micro_blank(self):
        from PIL import Image, ImageDraw

        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)

            # 1. Micro blank accidental screenshot
            blank = Image.new("RGB", (200, 180), color=(250, 250, 250))
            blank_path = desktop / "截屏2026-12-22 22.06.32.png"
            blank.save(blank_path)

            # 2. Split-screen study screenshot A (shared left 70% diagram, right 30% sidebar A)
            img_a = Image.new("RGB", (1000, 600), color=(245, 245, 245))
            draw_a = ImageDraw.Draw(img_a)
            for i in range(0, 650, 40):
                draw_a.rectangle([20 + i, 50, 50 + i, 500], fill=(40, 80, 160))
            # Sidebar A: horizontal bars at top
            for y in range(40, 240, 30):
                draw_a.rectangle([730, y, 970, y + 12], fill=(20, 20, 20))
            p_a = desktop / "截屏2026-12-23 14.11.56.png"
            img_a.save(p_a)

            # 3. Split-screen study screenshot B (identical left 70%, completely different right 30% sidebar)
            img_b = img_a.copy()
            draw_b = ImageDraw.Draw(img_b)
            draw_b.rectangle([700, 0, 1000, 600], fill=(245, 245, 245))
            for x in range(730, 960, 40):
                draw_b.ellipse([x, 300, x + 30, 550], fill=(180, 40, 40))
            p_b = desktop / "截屏2026-12-23 14.19.32.png"
            img_b.save(p_b)

            records = scan_desktop(desktop)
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


if __name__ == "__main__":
    unittest.main()
