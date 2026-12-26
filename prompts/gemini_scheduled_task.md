# Optimized Gemini Scheduled Action Prompt (v0.3 — Lifecycle State Cache, `keep_until` TTL & Burst Clusters)

Copy this prompt into a Gemini Scheduled Action (e.g., daily around 22:00) connected to your macOS Desktop folder (`~/Desktop`).

## Trigger Condition (Yes/No)

> Does the top-level directory of my Mac Desktop (`~/Desktop`) contain any default-named screenshot files (such as `截屏*.png` or `Screenshot*.png`)?

## Execution Query (Week 1 `shadow` Rollout → Switch to `auto` After Graduation)

> **Objective**: Run a two-stage, 4-state (`trash` / `keep` / `keep_until` / `ask`) lifecycle audit on top-level default screenshots in `~/Desktop`, skipping already-cached `keep` items, surfacing expired `keep_until` items, grouping rapid burst clusters, and honoring my saved correction rules.
>
> **Steps**:
> 1. **Stage 1 — Local Triage, State Cache & Rule Loading**:
>    - Run `python3 -m screenshot_cleaner.cli --desktop ~/Desktop scan --json` to list only top-level default macOS screenshots (`截屏*.png`, `Screenshot*.png`, `Screen Shot*.png`).
>    - Inspect ONLY records with `needs_ai_review == true` (skip `cached_keep` and active `cached_keep_until` files to save tokens and prevent model drift).
>    - Pay special attention to `expired_review` (temporary proofs whose `expires_at` has passed), `burst_cluster` groups (inspect representative frames and triage the cluster as a unit), `sidebar_diff_protected`, and `feedback_rules` from `.screenshot-cleaner-rules.json`.
>    - Strictly ignore subdirectories, non-screenshot files, and manually renamed images.
> 2. **Stage 2 — AI 4-State Visual Classification (`trash` / `keep` / `keep_until` / `ask`)**:
>    - Apply saved `feedback_rules` first whenever relevant.
>    - **`trash` (High-Confidence Redundant)**:
>      - Hard junk (exempt from 72h cooldown): accidental micro/blank crops, exact SHA-256 duplicates, burst duplicates with macOS floating preview thumbnails, premature loading/waiting states (spinners, `"正在处理中"`, `"正在等待输入"`), mid-stream AI half-answers superseded moments later by the complete reply, and sensitive zero-value transient UI (password manager lists, account security screens, CAPTCHA errors, OAuth popups, payment error modals).
>      - Past-cooldown (`age_hours >= 72`) temporary captures whose source is easily recoverable elsewhere, or completed-project demo video burst clusters.
>    - **`keep` (Long-Term Valuable)**:
>      - Study slides/notes (including split-screen pairs where the right AI/notes sidebar differs), system configs, permanent receipts/contracts/IDs, and work references.
>    - **`keep_until` (Time-Bounded Temporary Proof)**:
>      - Refund/after-sales notices, shipping trackers, or temporary troubleshooting screenshots that lose value once resolved. Extract the natural time anchor (e.g., `ttl_days: 7` or `expires_at: "YYYY-MM-DD"`) so it auto-surfaces for re-review once expired.
>    - **`ask` (Gray Zone — Ask Me, Keep Concise)**:
>      - Ambiguous captures or `expired_review` items that need a quick "done with this?" check. Keep questions concise and batched.
> 3. **Rollout Execution & Dual-Metric Logging**:
>    - **Week 1 (`shadow` mode)**: Run `apply --mode shadow --decisions-json ...` — **do NOT move or delete any files**; only log run metrics (`ask_count`, `trash_count`, `keep_count`) to `.screenshot-trash/metrics.jsonl` and check `metrics summary --days 7`.
>    - **After Graduation (`auto` mode — once 7 days pass with `false_positives == 0` and `avg_ask_per_run <= 2`)**: Switch to `apply --mode auto --decisions-json ...` to safely move `trash` items (zero `rm`) and automatically persist `keep` / `keep_until` hashes into `.screenshot-trash/state.json`.
> 4. **Report**: Deliver a concise 4-state summary directly in chat (`建议清理` / `长期保留` / `到期重审` / `待你确认`), plus skipped cached count and 7-day rollout metrics when in `shadow` mode.
