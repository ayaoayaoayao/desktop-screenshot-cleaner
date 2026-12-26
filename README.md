# desktop-screenshot-cleaner

Safe, two-stage macOS desktop screenshot cleaner with **4-state lifecycle triage (`trash` / `keep` / `keep_until` / `ask`)**, **per-screenshot SHA-256 state caching**, **burst cluster grouping**, **72-hour cooldown**, **user feedback rules**, and **shadow-to-auto rollout** — built for both **native macOS automation (`launchd`)** and **sandboxed AI agents (e.g., Gemini Scheduled Actions)**.

> **Core Philosophy**: *Treat Desktop as an inbox, not a warehouse. Local heuristics triage, AI judges semantics once, time-bounded items expire automatically, and every human correction teaches the system.* Never calls `rm`.

## Architecture & Real-World Lessons (v0.3)

Refined from real macOS desktop screenshot audits (54+ Retina `3456×2234` screenshots audited end-to-end):

1. **4-State Lifecycle Triage (`trash` / `keep` / `keep_until` / `ask`)**
   - **`trash`**: High-confidence redundant captures (exempt from 72h cooldown for hard junk, streaming half-answers, and sensitive transient UI).
   - **`keep`**: Long-term valuable references (course notes, split-screen complementary AI notes, system configs, permanent receipts).
   - **`keep_until`**: Time-bounded temporary proofs (refund tracking, shipping/order notices, temporary troubleshooting) that stay quiet until `expires_at` / `ttl_days`, then automatically surface as `expired_review`.
   - **`ask`**: True gray-zone captures—batched concisely, asked at most once, with user answers persisted to `.screenshot-cleaner-rules.json`.
2. **Per-Screenshot SHA-256 State Cache (`state.py`)**
   - Decisions for `keep` and `keep_until` are stored in `~/Desktop/.screenshot-trash/state.json` keyed by SHA-256.
   - Already-confirmed `keep` and active `keep_until` screenshots report `needs_ai_review: false` and skip pixel decoding + vision review on future runs—saving ~80% of vision tokens and eliminating day-to-day model drift.
3. **Burst Cluster Grouping (`burst_cluster`)**
   - Rapid multi-shot captures (4+ screenshots with consecutive gaps `<= 15s`, such as frame-by-frame captures of a demo video) are grouped into `cluster-01`, `cluster-02`, etc., so Stage 2 AI can inspect representative frames and triage the entire burst as a single unit.
4. **Real-World Semantic Rules Learned in Production**
   - **Streaming Half-Answers**: When two captures of the same AI chat window occur 1–2 minutes apart and the later capture contains the complete answer, supersede the earlier mid-stream capture as `trash`.
   - **High-Priority Sensitive Transient UI**: Accidental or temporary captures of password managers, account security pages, CAPTCHA errors, OAuth consent popups, and payment error modals carry zero retention value and increase desktop privacy exposure—bypass the 72h cooldown and trash immediately.
   - **Financial / Voucher Deduplication**: Keep the cleanest copy of repeated shutdown/policy announcements while strictly preserving every distinct proof (card cancellation, balance, transaction history).
   - **Split-Screen Sidebar Protection (`sidebar_diff_protected`)**: Complementary study screenshots sharing the same lecture slide with different right-hand AI notes are protected from naive duplicate trashing.
5. **72-Hour Cooldown, Reliable Recency & Shadow-to-Auto Rollout**
   - Combines a 72-hour cooldown (`in_cooldown`) with Spotlight's `kMDItemLastUsedDate` (avoiding unreliable POSIX `atime`).
   - Start in `--mode shadow` (zero file moves) while logging `false_positives` (target `0`) and `avg_ask_per_run` (target `<= 2.0`) to `.screenshot-trash/metrics.jsonl`.
6. **Zero-`rm` Sandbox-Aware Safe Trash (`trash.py`)**
   - Tries `/usr/bin/trash` → Finder AppleScript → hidden reversible local staging bin (`~/Desktop/.screenshot-trash/` with `manifest.json`). Restore anytime with `restore`, or flush to `~/.Trash` from a local Terminal with `flush-trash`.

## Quick Start

```bash
# Optional: enable split-region dHash and blank-variance detection
pip install Pillow

# 1. Scan desktop screenshots (respects state.json cache, burst clusters, 72h cooldown, and saved rules)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop scan
python3 -m screenshot_cleaner.cli --desktop ~/Desktop scan --json

# 2. Week-1 Shadow Rollout (4-state report + metrics logging, ZERO files moved)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop apply --mode shadow --decisions-json decisions.json

# 3. Pin or set a TTL expiration on a temporary proof directly
python3 -m screenshot_cleaner.cli --desktop ~/Desktop state set "Screenshot 2026-12-25 at 22.18.40.png" \
  --action keep_until --ttl-days 7 --reason "Refund pending 3 business days"
python3 -m screenshot_cleaner.cli --desktop ~/Desktop state list
python3 -m screenshot_cleaner.cli --desktop ~/Desktop state clear --prune

# 4. Record a standing user correction rule
python3 -m screenshot_cleaner.cli --desktop ~/Desktop feedback add \
  --action keep_until --rule "Refund and shipping status screenshots should expire for re-review after 7 days"

# 5. Check 7-day rollout graduation metrics (false_positives == 0 & avg_ask <= 2.0)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop metrics summary --days 7

# 6. Switch to Auto mode once graduated (moves trash safely & persists keep/keep_until state)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop apply --mode auto --decisions-json decisions.json

# 7. Opt-in Daily Archiving (default OFF; archives permanent `keep` >= 7 days into YYYY-MM-DD/ folders, never touches `keep_until`)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop archive --archive-dir ~/Desktop/ScreenshotsArchive --after-days 7 --granularity day --mode shadow
python3 -m screenshot_cleaner.cli --desktop ~/Desktop archive --archive-dir ~/Desktop/ScreenshotsArchive --after-days 7 --granularity day --mode auto
python3 -m screenshot_cleaner.cli --desktop ~/Desktop archive --restore

# 8. Restore from sandbox staging bin or flush into macOS system Trash (~/.Trash)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop restore
python3 -m screenshot_cleaner.cli --desktop ~/Desktop flush-trash
```

## Integrations

- **Gemini Scheduled Actions**: See [`prompts/gemini_scheduled_task.md`](prompts/gemini_scheduled_task.md) for the v0.3 conditional trigger and 4-state lifecycle prompt.
- **macOS `launchd`**: See [`launchd/com.user.desktop-screenshot-cleaner.plist.example`](launchd/com.user.desktop-screenshot-cleaner.plist.example).

## Safety Guarantees

- **Strict Filename Allowlist**: Only touches top-level default macOS screenshot filenames (`截屏YYYY-MM-DD HH.MM.SS.png`, `Screenshot YYYY-MM-DD at ...`, `Screen Shot ...`). Subdirectories, PDFs, documents, and manually renamed images are never touched.
- **Zero Permanent Deletion**: No `rm`, `os.remove`, or `Path.unlink` anywhere in the codebase.
- **Full Auditability**: Every staged move is logged to `~/Desktop/.screenshot-trash/manifest.json`, lifecycle states to `state.json`, and run metrics to `metrics.jsonl`.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT
