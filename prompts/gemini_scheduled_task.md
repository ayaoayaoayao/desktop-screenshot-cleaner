# Optimized Gemini Scheduled Action Prompt (v0.4 — SQLite State Cache, 2×2 Contact-Sheet Triage & 5-Run Graduation)

Copy this prompt into a Gemini Scheduled Action (e.g., daily around 22:00) connected to your macOS Desktop folder (`~/Desktop`).

## Trigger Condition (Yes/No)

> Does the top-level directory of my Mac Desktop (`~/Desktop`) contain any default-named screenshot files (such as `截屏*.png` or `Screenshot*.png`)?

## Execution Query (`shadow` Rollout → Switch to `auto` After 5 Cumulative Valid Runs)

> **Objective**: Run a fast, two-stage, 4-state (`trash` / `keep` / `keep_until` / `ask`) lifecycle audit on top-level default screenshots in `~/Desktop`, skipping already-cached `keep` items, surfacing expired `keep_until` items, batch-inspecting new captures via 2×2 contact sheets, and honoring my saved correction rules in `.screenshot-cleaner/cleaner.db`.
>
> **Steps**:
> 1. **Stage 1 — Fast Local Scan & Contact-Sheet Packing**:
>    - Run `python3 -m screenshot_cleaner.cli --desktop ~/Desktop scan --json` to scan only top-level default macOS screenshots (`截屏*.png`, `Screenshot*.png`, `Screen Shot*.png`).
>    - If `needs_ai_review_count == 0`, skip visual inspection completely and report the concise status.
>    - If `needs_ai_review_count > 0`, run `python3 -m screenshot_cleaner.cli --desktop ~/Desktop pack` to render numbered 2×2 contact sheets inside `.screenshot-cleaner/triage-sheets/`.
>    - Strictly ignore subdirectories, non-screenshot files, and manually renamed images.
> 2. **Stage 2 — AI 4-State Visual Classification (`trash` / `keep` / `keep_until` / `ask`)**:
>    - Inspect the generated 2×2 contact sheets first (zooming into an individual original PNG only when fine text in a specific tile is ambiguous).
>    - Apply saved `feedback_rules` first whenever relevant.
>    - **`trash` (High-Confidence Redundant)**:
>      - Hard junk (exempt from 72h cooldown): accidental micro/blank crops, exact SHA-256 duplicates, burst duplicates with macOS floating preview thumbnails, premature loading/waiting states (spinners, `"正在处理中"`, `"正在等待输入"`), mid-stream AI half-answers superseded moments later by the complete reply, and sensitive zero-value transient UI (password manager lists, account security screens, CAPTCHA errors, OAuth popups, payment error modals).
>      - Past-cooldown (`age_hours >= 72`) temporary captures whose source is easily recoverable elsewhere, or completed-project demo video burst clusters.
>    - **`keep` (Long-Term Valuable)**:
>      - Study slides/notes (including split-screen pairs where the right AI/notes sidebar differs), system configs, permanent receipts/contracts/IDs, and work references.
>    - **`keep_until` (Time-Bounded Temporary Proof)**:
>      - Refund/after-sales notices, shipping trackers, or temporary troubleshooting screenshots that lose value once resolved. Extract the natural time anchor (`ttl_days` or `expires_at: "YYYY-MM-DD"`) so it auto-surfaces as `expired_review` once expired.
>    - **`ask` (Gray Zone — Ask Me, Keep Concise)**:
>      - Ambiguous captures or `expired_review` items that need a quick "done with this?" check. Keep questions concise and batched.
> 3. **Rollout Execution & Cumulative Graduation Check**:
>    - **`shadow` mode**: Run `apply --mode shadow --decisions-json ...` (moves ZERO files) and check `status` to track cumulative graduation (`>= 5` valid runs, `false_positives == 0`, `avg_ask_per_run <= 2.0`).
>    - **`auto` mode (after graduation)**: Switch to `apply --mode auto --decisions-json ...` to safely move `trash` items into `.screenshot-trash/` (zero `rm`) and persist `keep` / `keep_until` states into `.screenshot-cleaner/cleaner.db`. Keep auto-archiving (`ClipArchive`) OFF unless explicitly requested.
> 4. **Report**: Deliver a concise 4-state summary directly in chat (`建议清理` / `长期保留` / `到期重审` / `待你确认`), plus skipped cached count and cumulative graduation progress when in `shadow` mode.
