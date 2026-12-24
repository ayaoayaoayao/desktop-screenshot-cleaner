# desktop-screenshot-cleaner

Safe, two-stage macOS desktop screenshot cleaner designed for both **native macOS automation (`launchd`)** and **sandboxed AI agents (e.g., Gemini Scheduled Actions)**.

> **Core Philosophy**: *When in doubt, keep.* Never call `rm`. Combine fast local heuristics with semantic visual review so accidental blank captures, loading-state shots, and burst duplicates disappear while study notes, receipts, and split-screen AI sidebars stay safe.

## Why Two-Stage? (Lessons from Real-World Runs)

Built and refined from real macOS desktop screenshot cleanup runs (15 real desktop screenshots audited end-to-end):

1. **Empirical dHash Calibration & Anti-False-Positive Protection (`similar_pair_review` / `sidebar_diff_protected`)**
   - In real Retina (`3456×2234`) screenshot benchmarks, two complementary study screenshots sharing the same lecture slide but containing **completely different AI sidebar notes** measured `full_dhash = 7`, while a true duplicate with a macOS floating thumbnail artifact measured `full_dhash = 9` (and unrelated pages measured `full_dhash = 21`).
   - **Optimization**: `detector.py` restricts zero-review `auto_trash_candidate` strictly to exact SHA-256 duplicates and micro/blank captures (`< 25 KB`, `stddev < 12`), while routing `full_dhash <= 10` pairs to `similar_pair_review` / `sidebar_diff_protected` for Stage 2 semantic text verification.
2. **Micro/Blank & Burst Thumbnail Detection**
   - Tiny accidental crops (e.g., ~6 KB empty UI corners) and exact byte duplicates are caught locally in milliseconds (`micro_blank_accidental`, `exact_duplicate`) without spending vision tokens.
   - Consecutive captures within 10 seconds (`burst_capture`) are flagged for review because macOS frequently embeds the floating preview thumbnail of the previous shot into the bottom-right corner.
3. **Loading-State & Premature Screenshot Signals**
   - In real workflows, premature captures containing skeleton loading bars, spinners, `"正在处理中"`, or chat typing indicators (`...`) are high-confidence redundant shots. These are explicitly codified in the Stage 2 AI prompt (`prompts/gemini_scheduled_task.md`).
4. **Zero-`rm` Sandbox-Aware Safe Trash (`trash.py`)**
   - Inside sandboxed AI runtimes, both macOS `/usr/bin/trash` (`NSCocoaErrorDomain Code=513 / afpAccessDenied`) and Finder AppleScript (`error -600`) can be blocked from accessing `~/.Trash`.
   - **Optimization**: `trash.py` tries `/usr/bin/trash` → Finder AppleScript → hidden reversible local staging bin (`~/Desktop/.screenshot-trash/` with a full `manifest.json` audit log). Files are never permanently deleted and can be restored in one command (`restore`) or flushed to `~/.Trash` from a normal Terminal (`flush-trash`).

## Quick Start

### 1. Run Locally (Zero Required Dependencies; Optional `Pillow` for Vision Heuristics)

```bash
# Optional: enable split-region dHash and blank-variance detection
pip install Pillow

# Stage 1: Scan desktop screenshots and inspect heuristic flags
python3 -m screenshot_cleaner.cli --desktop ~/Desktop scan

# Machine-readable JSON output (ideal for AI agents)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop scan --json

# Dry-run high-confidence local candidates (micro blank / exact & full near-duplicates)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop trash --auto-candidates --dry-run

# Move specific AI-approved files safely to Trash (or .screenshot-trash in sandbox)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop trash --decisions-json decisions.json

# Restore everything from sandbox staging bin back to Desktop
python3 -m screenshot_cleaner.cli --desktop ~/Desktop restore

# Flush sandbox staging bin into macOS system Trash (~/.Trash) from a local Terminal
python3 -m screenshot_cleaner.cli --desktop ~/Desktop flush-trash
```

### 2. Use with Gemini Scheduled Actions (AI Visual Review)

See [`prompts/gemini_scheduled_task.md`](prompts/gemini_scheduled_task.md) for the ready-to-use conditional trigger and two-stage execution prompt.

### 3. Use with macOS `launchd` (Native Local Background Schedule)

Copy [`launchd/com.user.desktop-screenshot-cleaner.plist.example`](launchd/com.user.desktop-screenshot-cleaner.plist.example) to `~/Library/LaunchAgents/`, replace `YOUR_USERNAME`, and load it with:

```bash
launchctl load ~/Library/LaunchAgents/com.user.desktop-screenshot-cleaner.plist
```

## Safety Guarantees

- **Strict Filename Allowlist**: Only touches top-level default macOS screenshot filenames (`截屏YYYY-MM-DD HH.MM.SS.png`, `Screenshot YYYY-MM-DD at ...`, `Screen Shot ...`). Subdirectories, PDFs, documents, and manually renamed images are never touched.
- **Zero Permanent Deletion**: No `rm`, `os.remove`, or `Path.unlink` anywhere in the codebase.
- **Full Auditability**: Every sandbox-staged move is logged to `~/Desktop/.screenshot-trash/manifest.json` with timestamp, size, original path, and reason.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT
