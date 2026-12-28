# Screenshot Cleaner · macOS 桌面截图清理

Safe, two-stage macOS desktop screenshot cleaner with **unified SQLite state storage**, **zero-I/O stat-cache scanning**, **2×2 native-sharpness contact-sheet triage (`pack`)**, **4-state lifecycle (`trash` / `keep` / `keep_until` / `ask`)**, **burst cluster grouping**, **72-hour cooldown**, **user feedback rules**, and **shadow-to-auto rollout** — built for both **native macOS automation (`launchd`)** and **sandboxed AI agents (e.g., Gemini Scheduled Actions)**.

> **Core Philosophy**: *Treat Desktop as an inbox, not a warehouse. Keep metadata physically isolated from Trash, avoid redundant I/O and vision tokens, expire temporary proofs automatically, and never call `rm`.*

## What's New in v0.4.0 (Empirical Benchmark & Architecture Simplification)

Refined through isolated live-mirror benchmarks and visual inspection on real macOS Retina (`3456×2234`) screenshots:

1. **Physical Isolation + Single SQLite Store (`store.py`)**
   - All cleaner metadata lives in `<desktop>/.screenshot-cleaner/cleaner.db` (zero external dependencies, Python stdlib `sqlite3` in WAL mode) plus declarative defaults in `<desktop>/.screenshot-cleaner/config.json`.
   - `<desktop>/.screenshot-trash/` now holds **only** staged PNGs — emptying or flushing staged images can never wipe your state cache, rules, or audit logs.
   - Seamless, idempotent one-command migration (`migrate`) moves legacy v0.3 JSON/JSONL files intact into `.screenshot-cleaner/legacy-backup/` (zero `rm`).
2. **Zero-I/O Stat-Cache Fast Path + Batched Spotlight `mdls` (`detector.py`)**
   - Caches `(filename, size_bytes, mtime_ns) -> (sha256, width, height, stddev_luma, dHashes)` in SQLite `file_index`.
   - Warm scans of unchanged screenshots skip both SHA-256 disk reads and PIL pixel decoding, while active Spotlight `kMDItemLastUsedDate` lookups run in a single batched `mdls -plist -` call instead of `N` subprocess forks.
   - Measured on 12 real Retina PNGs (`33 MB`): warm scan drops from `1,253 ms` (cold) to `14.8 ms` with `mdls` (`3.5 ms` without `mdls`, **85×–352× faster**).
3. **Stage-2 Contact-Sheet Triage Packer (`triage_pack.py` / `pack`)**
   - Packs `needs_ai_review` screenshots into numbered **2×2 JPEG contact sheets** (`1,544×1,090`, staying below the `1,600 px` AI vision downscale cap for 1:1 native text clarity) with macOS CJK system font headers (`Hiragino Sans GB` / `PingFang`) and multi-threaded PIL decoding.
   - Automatically collapses multi-shot `burst_cluster` groups (4+ shots within 15s gaps) to 3 representative frames (first, middle, last), cutting Stage-2 image tool calls by **4×–12×**.
4. **Streamlined CLI & Practical Shadow Graduation (`feedback.py`, `cli.py`)**
   - Dropped duplicate `trash` alias; unified rollback into `undo --from trash|archive|all` and health/metrics into `status`.
   - Shadow graduation now tracks **5 cumulative valid runs** (no 7-day calendar expiration), `0` false positives, and `avg_ask_per_run <= 2.0`.
5. **Opt-In Daily Archiver (`archive.py`, Default `ClipArchive`)**
   - Archives confirmed permanent `keep` screenshots aged `>= 7` days into `~/Desktop/ClipArchive/YYYY-MM-DD/` while maintaining a clickable `INDEX.md` table. Never touches `keep_until`, `ask`, or unreviewed captures.
6. **Optional Local Apple Vision OCR (`ocr.py`)**
   - Opt-in `--ocr` flag uses PyObjC `VNRecognizeTextRequest` when installed locally, degrading gracefully to a zero-latency no-op in sandboxed Python.

## Quick Start

```bash
# Optional: enable split-region dHash, blank-variance detection, and `pack` contact sheets
pip install Pillow

# 1. Migrate legacy v0.3 JSON files (if upgrading) into .screenshot-cleaner/cleaner.db
python3 -m screenshot_cleaner.cli --desktop ~/Desktop migrate

# 2. Check unified health, cache, staging bin, archive, and shadow graduation status
python3 -m screenshot_cleaner.cli --desktop ~/Desktop status

# 3. Scan desktop screenshots (stat-cache fast path + SQLite lifecycle state + burst clusters)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop scan
python3 -m screenshot_cleaner.cli --desktop ~/Desktop scan --json

# 4. Pack pending `needs_ai_review` screenshots into native-sharpness 2x2 contact sheets
python3 -m screenshot_cleaner.cli --desktop ~/Desktop pack

# 5. Shadow Rollout (4-state report + metrics logging, ZERO files moved)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop apply --mode shadow --decisions-json decisions.json

# 6. Auto mode once graduated (5 cumulative valid runs, 0 FP, avg_ask <= 2.0)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop apply --mode auto --decisions-json decisions.json

# 7. Pin or set a TTL expiration on a temporary proof directly
python3 -m screenshot_cleaner.cli --desktop ~/Desktop state set "Screenshot 2026-12-25 at 22.18.40.png" \
  --action keep_until --ttl-days 7 --reason "Refund pending 3 business days"
python3 -m screenshot_cleaner.cli --desktop ~/Desktop state list

# 8. Record a standing user correction rule or false positive
python3 -m screenshot_cleaner.cli --desktop ~/Desktop feedback add \
  --action keep_until --rule "Refund and shipping status screenshots should expire for re-review after 7 days"
python3 -m screenshot_cleaner.cli --desktop ~/Desktop feedback record-fp --count 1 --notes "Misclassified receipt"

# 9. Opt-in Daily Archiving (default OFF; archives aged permanent `keep` into ~/Desktop/ClipArchive/YYYY-MM-DD/)
python3 -m screenshot_cleaner.cli --desktop ~/Desktop archive --mode shadow
python3 -m screenshot_cleaner.cli --desktop ~/Desktop archive --mode auto

# 10. Unified reversible rollback (`trash`, `archive`, or `all`) & system Trash flush
python3 -m screenshot_cleaner.cli --desktop ~/Desktop undo --from trash
python3 -m screenshot_cleaner.cli --desktop ~/Desktop undo --from archive
python3 -m screenshot_cleaner.cli --desktop ~/Desktop flush-trash
```

## Integrations

- **Gemini Scheduled Actions**: See [`prompts/gemini_scheduled_task.md`](prompts/gemini_scheduled_task.md) for the v0.4.0 contact-sheet triage and 4-state lifecycle prompt.
- **macOS `launchd`**: See [`launchd/com.user.desktop-screenshot-cleaner.plist.example`](launchd/com.user.desktop-screenshot-cleaner.plist.example).

## Safety Guarantees

- **Strict Filename Allowlist**: Only touches top-level default macOS screenshot filenames (`截屏YYYY-MM-DD HH.MM.SS.png`, `Screenshot YYYY-MM-DD at ...`, `Screen Shot ...`). Subdirectories, PDFs, documents, and manually renamed images are never touched.
- **Zero Permanent Deletion**: No `rm`, `os.remove`, or `Path.unlink` anywhere in the codebase.
- **Physical Metadata Isolation**: `.screenshot-cleaner/cleaner.db` and `config.json` are completely separated from `.screenshot-trash/` (pure PNG staging only).

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT
