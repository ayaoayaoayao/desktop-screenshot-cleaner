# desktop-screenshot-cleaner

Safe, two-stage macOS desktop screenshot cleaner with **3-tier triage (`trash` / `keep` / `ask`)**, **72-hour cooldown**, **user feedback rules**, and **shadow-to-auto rollout** — built for both **native macOS automation (`launchd`)** and **sandboxed AI agents (e.g., Gemini Scheduled Actions)**.

> **Core Philosophy**: *Local heuristics triage, AI judges semantics, humans resolve the gray zone, and every correction teaches the system.* Never calls `rm`.

## Architecture & Real-World Lessons (v0.2)

Refined from real macOS desktop screenshot cleanup runs (15 real Retina `3456×2234` screenshots audited end-to-end):

1. **3-Tier Triage (`trash` / `keep` / `ask`)**
   - Binary keep/delete forces awkward calls on gray-zone captures (such as a pricing comparison page or music discovery screen captured yesterday). Separating high-confidence junk (`trash`) from ambiguous items (`ask`) drives false positives toward zero without cluttering the desktop.
2. **Empirical dHash Calibration & Split-Screen Sidebar Protection (`similar_pair_review` / `sidebar_diff_protected`)**
   - In real Retina benchmarks, two complementary study screenshots sharing the same lecture slide but containing **completely different AI sidebar notes** measured `full_dhash = 7`, while a true duplicate with a macOS floating thumbnail artifact measured `full_dhash = 9` (unrelated pages measured `21`).
   - **Optimization**: Zero-review `auto_trash_candidate` is restricted strictly to exact SHA-256 duplicates and micro/blank captures (`< 25 KB`, `stddev < 12`). Pairs with `full_dhash <= 10` are routed to Stage 2 semantic text verification.
3. **72-Hour Cooldown & Reliable macOS Recency (`kMDItemLastUsedDate`)**
   - POSIX `atime` on macOS APFS is easily polluted by Finder previews or scanning scripts. `detector.py` combines a **72-hour cooldown** (`in_cooldown` / `cooldown_protected`, bypassed only by hard junk) with Spotlight's `mdls -raw -name kMDItemLastUsedDate` (gracefully returning `null` if unavailable in a sandbox).
4. **Source Recoverability & Loading-State Signals**
   - Premature captures showing skeleton loading bars, spinners, `"正在处理中"`, or typing `...` bubbles—and burst shots (`<= 10s`) capturing macOS's floating preview thumbnail—are high-confidence redundant captures. Stage 2 also weighs whether the source is recoverable elsewhere (e.g., a PDF already saved in `~/Downloads` or a chat log saved inside an app).
5. **Persistent Feedback Rules & Week-1 Shadow Rollout (`feedback.py`)**
   - User corrections are persisted in `~/Desktop/.screenshot-cleaner-rules.json` and automatically loaded on every scan.
   - Start in `--mode shadow` (suggest only, zero file moves) for Week 1 while logging two graduation metrics to `.screenshot-trash/metrics.jsonl`: **false positives (target: `0`)** and **average questions per run (target: `<= 2.0`)**. Switch to `--mode auto` once `metrics summary` reports `"ready_for_auto": true`.
6. **Zero-`rm` Sandbox-Aware Safe Trash (`trash.py`)**
   - Inside sandboxed AI runtimes, both `/usr/bin/trash` (`NSCocoaErrorDomain Code=513 / afpAccessDenied`) and Finder AppleScript (`error -600`) can be blocked from `~/.Trash`.
   - `trash.py` tries `/usr/bin/trash` → Finder AppleScript → hidden reversible local staging bin (`~/Desktop/.screenshot-trash/` with `manifest.json`). Restore anytime with `restore`, or flush to `~/.Trash` from a local Terminal with `flush-trash`.

## Quick Start

```bash
# Optional: enable split-region dHash and blank-variance detection
pip install Pillow

# 1. Scan desktop screenshots (includes 72h cooldown, last_used_at, and saved feedback rules)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop scan
python3 -m screenshot_cleaner.cli --desktop ~/Desktop scan --json

# 2. Week-1 Shadow Rollout (3-tier report + metrics logging, ZERO files moved)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop apply --mode shadow --decisions-json decisions.json

# 3. Record a user correction rule for future runs
python3 -m screenshot_cleaner.cli --desktop ~/Desktop feedback add \
  --action ask --rule "Pricing comparison pages younger than 72h should ask before trashing"

# 4. Check 7-day rollout graduation metrics (false_positives == 0 & avg_ask <= 2.0)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop metrics summary --days 7

# 5. Switch to Auto mode once graduated (moves only `trash` items safely; never calls rm)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop apply --mode auto --decisions-json decisions.json

# 6. Restore from sandbox staging bin or flush into macOS system Trash (~/.Trash)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop restore
python3 -m screenshot_cleaner.cli --desktop ~/Desktop flush-trash
```

## Integrations

- **Gemini Scheduled Actions**: See [`prompts/gemini_scheduled_task.md`](prompts/gemini_scheduled_task.md) for the v0.2 conditional trigger and Week-1 shadow-to-auto prompt.
- **macOS `launchd`**: See [`launchd/com.user.desktop-screenshot-cleaner.plist.example`](launchd/com.user.desktop-screenshot-cleaner.plist.example).

## Safety Guarantees

- **Strict Filename Allowlist**: Only touches top-level default macOS screenshot filenames (`截屏YYYY-MM-DD HH.MM.SS.png`, `Screenshot YYYY-MM-DD at ...`, `Screen Shot ...`). Subdirectories, PDFs, documents, and manually renamed images are never touched.
- **Zero Permanent Deletion**: No `rm`, `os.remove`, or `Path.unlink` anywhere in the codebase.
- **Full Auditability**: Every staged move is logged to `~/Desktop/.screenshot-trash/manifest.json` and every run's metrics to `metrics.jsonl`.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT
