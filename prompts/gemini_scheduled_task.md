# Optimized Gemini Scheduled Action Prompt (v0.2 — 3-Tier Triage & Shadow Rollout)

Copy this prompt into a Gemini Scheduled Action (e.g., daily around 22:00) connected to your macOS Desktop folder (`~/Desktop`).

## Trigger Condition (Yes/No)

> Does the top-level directory of my Mac Desktop (`~/Desktop`) contain any default-named screenshot files (such as `截屏*.png` or `Screenshot*.png`)?

## Execution Query (Week 1 `shadow` Rollout → Switch to `auto` After Graduation)

> **Objective**: Run a two-stage, 3-tier (`trash` / `keep` / `ask`) audit on top-level default screenshots in `~/Desktop`, respecting the 72-hour cooldown, source recoverability, and my saved correction rules.
>
> **Steps**:
> 1. **Stage 1 — Local Triage & Rule Loading**:
>    - Run `python3 -m screenshot_cleaner.cli --desktop ~/Desktop scan --json` to list only top-level default macOS screenshots (`截屏*.png`, `Screenshot*.png`, `Screen Shot*.png`) along with `age_hours`, `in_cooldown` (72h), `last_used_at` (`kMDItemLastUsedDate`), heuristic flags (`micro_blank_accidental`, `exact_duplicate`, `burst_capture`, `similar_pair_review`, `sidebar_diff_protected`), and any saved `feedback_rules` from `.screenshot-cleaner-rules.json`.
>    - Strictly ignore subdirectories, non-screenshot files, and manually renamed images.
> 2. **Stage 2 — AI 3-Tier Visual Classification (`trash` / `keep` / `ask`)**:
>    - Apply saved `feedback_rules` first whenever relevant.
>    - **`trash` (High-Confidence Redundant)**:
>      - Hard junk (exempt from 72h cooldown): accidental micro/blank/blurred crops, exact SHA-256 duplicates, burst duplicates with macOS floating preview thumbnails, and premature loading-state shots (skeleton screens, spinners, `"正在处理中"`, typing `...` bubbles).
>      - Past-cooldown (`age_hours >= 72`) temporary captures whose source is easily recoverable elsewhere.
>    - **`keep` (Valuable)**:
>      - Study slides/notes (including split-screen pairs where the right AI/notes sidebar differs), payment/order/ID/contract proofs (unless user rules say local PDF duplicates can be trashed), tool configs, and work references.
>    - **`ask` (Gray Zone — Ask Me, Keep Concise)**:
>      - Ambiguous captures (e.g., pricing/comparison pages or explore/recommendation pages within 72h, or receipts where a local PDF copy exists). Keep questions concise and batched.
> 3. **Rollout Execution & Dual-Metric Logging**:
>    - **Week 1 (`shadow` mode)**: Run `apply --mode shadow --decisions-json ...` — **do NOT move or delete any files**; only log run metrics (`ask_count`, `trash_count`, `keep_count`) to `.screenshot-trash/metrics.jsonl` and check `metrics summary --days 7`.
>    - **After Graduation (`auto` mode — once 7 days pass with `false_positives == 0` and `avg_ask_per_run <= 2`)**: Switch to `apply --mode auto --decisions-json ...` to move only `trash` items via safe zero-`rm` Trash (`/usr/bin/trash` → Finder → `.screenshot-trash/`).
> 4. **Report**: Deliver a concise 3-tier summary directly in chat (`建议清理` / `保留` / `待你确认`), plus the 7-day rollout metrics (`误判数` & `日均提问数`) when in `shadow` mode.
