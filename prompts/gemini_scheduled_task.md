# Optimized Gemini Scheduled Action Prompt

Copy this prompt into a Gemini Scheduled Action (e.g., daily around 22:00) connected to your macOS Desktop folder (`~/Desktop`).

## Trigger Condition (Yes/No)

> Does the top-level directory of my Mac Desktop (`~/Desktop`) contain any default-named screenshot files (such as `截屏*.png` or `Screenshot*.png`)?

## Execution Query

> **Objective**: Inspect default-named screenshots in the top-level directory of my Mac Desktop (`~/Desktop`), use a two-stage pipeline (local heuristic pre-screening + visual inspection) to safely move temporary/redundant/duplicate screenshots to Trash, keep valuable ones, and report the summary.
>
> **Steps**:
> 1. **Stage 1 — Local Pre-Screening**: If `desktop-screenshot-cleaner` is available, run `python3 -m screenshot_cleaner.cli --desktop ~/Desktop scan --json` to list only top-level default macOS screenshots (`截屏*.png`, `Screenshot*.png`, `Screen Shot*.png`) and extract heuristic signals (`micro_blank_accidental`, `exact_duplicate`, `near_duplicate`, `burst_capture`, `sidebar_diff_protected`). Strictly ignore all subdirectories, non-screenshot files, and manually renamed images.
> 2. **Stage 2 — AI Visual Verification**: Inspect the screenshots visually, prioritizing `ai_review`, `burst_capture`, and `sidebar_diff_protected` items:
>    - **Redundant (Trash)**:
>      - Accidental micro/blank/blurred captures (e.g., tiny empty UI crops).
>      - Near-duplicates where both main content and sidebars are unchanged, or burst shots where macOS captured the floating screenshot preview thumbnail in the bottom-right corner.
>      - Premature / loading-state captures (skeleton loading bars, spinners, `"正在处理中"`, typing `...` bubbles).
>      - One-off public web pricing/explore pages or transient chat fragments already saved in the app.
>    - **Valuable (Keep — "When in doubt, keep")**:
>      - Receipts, invoices, orders, payment proofs, IDs, contracts, or booking confirmations.
>      - Course slides, diagrams, code snippets, workflow configs, and study notes.
>      - **Split-Screen Sidebar Protection**: When two screenshots share the same main slide/video but have different AI assistant or note content in the right sidebar, keep both as complementary study notes.
> 3. **Safe Zero-`rm` Trash Execution**:
>    - Move confirmed redundant screenshots via `desktop-screenshot-cleaner trash` (which attempts `/usr/bin/trash`, then Finder AppleScript, and automatically falls back to a reversible hidden staging bin `~/Desktop/.screenshot-trash/` with a `manifest.json` audit log when running inside a sandbox where `~/.Trash` is inaccessible).
>    - Never run `rm` or permanently delete any file, and never touch non-screenshot files or folders.
> 4. **Report**: Deliver a concise summary directly in chat listing:
>    - **Moved to Trash / Staging Bin**: filename, size, and one-sentence reason (plus recovery command if sandbox staging was used).
>    - **Kept on Desktop**: filename and one-sentence reason.
