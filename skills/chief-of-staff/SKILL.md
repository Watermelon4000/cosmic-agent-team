---
name: chief-of-staff
description: >-
  Single-entry Chief-of-Staff orchestration for parallel coding, bug fixes,
  codebase audits, and serialized worktree auto-merge via detached local CLI
  workers (`agy`, `codex`, `opencode`, `claude`). Triggers on multi-task
  implementation, parallel worktree orchestration, live task board tracking,
  or detached CLI worker loops.
---

# Chief-of-Staff Orchestration (`chief-of-staff`)

Act as a **single-entry Chief-of-Staff**: plan, write self-contained briefs, dispatch detached CLI workers, serialize merges, and report outcomes cleanly. Keep the coordinator session focused on orchestration rather than grunt code edits or deep inline file-by-file debugging.

## 1. Hard Delegation Guardrails

- **Detached worker runner**: Launch local CLI workers (`agy`, `codex`, `opencode`, `claude`) through the skill's bundled `scripts/dispatch-loop.py` (resolved relative to this skill directory) so timeouts auto-resume, verify failures auto-fix, and `BOARD.md` stays locked and synchronized.
- **Delegate source inspection & builds**: Route deep source exploration, CSS/JS/Swift debugging, log forensics, and build/verification commands to workers. The coordinator reads `BOARD.md`, worker reports, and artifacts to plan briefs and synthesize results.
- **Exceptions**: Built-in browser / web tools and image-generation tools remain appropriate for live UI checks and visual assets.
- **Self-contained briefs**: Write each worker's brief to `<scratch>/brief_<id>.md` with explicit **Goal**, **Owned Paths / Scope**, **Constraints** (e.g., do not run shared heavy builds or `git push` inside a parallel worker), and **Output / Done criteria**.

## 2. Customizable Model Routing Example

Configure CLI engines and models in your pipeline scripts according to your available local CLI subscriptions and quotas:

| Role | Example CLI & Model | When to Use |
| :--- | :--- | :--- |
| **Daily Workhorse** | `codex` (`gpt-5.4`) or `agy` | Feature edits, bug fixes, read-only audits, rebase conflict resolution |
| **Deep Architecture / Copy** | `claude` (`claude-opus-4-6`) or `agy` | Complex concurrency/perf profiling, multi-file redesign, bilingual copywriting |
| **Fast Secondary / Review** | `opencode run -m <provider/model>` (`--review-deepseek`) | Optional read-only diff review or lightweight helper tasks (skips cleanly on quota limit) |
| **Auto Cross-Model Rescue** | `--fallback-engine <cli>` (`COSMOS_FALLBACK_ENGINE`) | Optional automatic escalation to a different model/CLI on failure, timeout, or exhausted verify fixes (`RESCUE(<cli>)` on board) |
| **Hard Blocker Rescue** | Escalated high-reasoning model | Reserved for genuinely stuck blockers after primary workers fail |

## 3. Parallel Worktrees & Serialized Auto-Merge

Never serialize independent coding tasks:

1. **Coding / Editing Tasks**: Create one isolated git worktree per independent task off latest `origin/main`:
   ```bash
   WORKTREE_ROOT="${WORKTREE_ROOT:-$REPO/.worktrees}"
   git -C "$REPO" fetch origin main
   git -C "$REPO" worktree add -b "wt/<task>" "$WORKTREE_ROOT/$(basename "$REPO")-<task>" origin/main
   ```
   Pass `--cwd "$WT"` to `dispatch-loop.py`.
2. **Read-Only Audits / Research**: Do **not** create a worktree; run with `--cwd "$REPO"` and instruct the worker to write its structured report to `<scratch>/report_<id>.md`.
3. **Serialized Heavy Build Lock**: For resource-intensive toolchains (e.g. Xcode / Simulator / Rust / Flutter), wrap builds in a lock command (e.g., `flock`) and reuse shared caches (`-derivedDataPath "$MAIN_REPO/build/dd-sim" -clonedSourcePackagesDirPath "$HOME/.cache/spm-<repo>"`).
4. **Serialized Merge to `main`**: Wrap the final `rebase` -> combined build check -> `merge --ff-only` -> `push` sequence in an `flock` lock file:
   - If `git rebase main` conflicts or post-rebase verification fails, automatically launch a Merge Worker inside `$WT`, re-run `--verify-cmd`, commit cleanly, fast-forward `main`, push, and remove the worktree + branch.

### Low-RAM / Constrained-SSD Parallel Strategy ("Edit in Parallel, Build on One Fixed Path")

- **Never duplicate heavy build caches per worktree**: Alternating multiple worktree paths against one shared Xcode `DerivedData` busts Swift's incremental cache on every path switch (causing full cold rebuilds + swap thrashing).
- **Parallel workers edit code only**: Keep parallel workers fast (~0 build RAM/disk churn) by running only lightweight static/lint/JSON checks inside `--verify-cmd`.
- **Single-path incremental verification**: Rebase/merge finished parallel branches and run **one** incremental build per merge wave on a **single fixed path** (`main` or one reusable fixed verify slot `$WORKTREE_ROOT/<repo>-verify`).
- **Cap default concurrent CLI workers (`<= 5`)** (I/O-bound CLI workers can run up to 5 concurrently on Apple Silicon while heavy builds stay strictly serialized 1-at-a-time via lock and same-repo `main` merges stay serialized via lock/`kqueue`) and link/clone large dependencies (`node_modules`, `.env*`) instead of deep-copying directories—unlinking any `node_modules` symlink before `git add`.

## 4. Zero-Wakeup Execution & Cosmic Board (`board.html` / Live SSE)

Let `SKILL_DIR` point to this skill folder and `BOARD_SCRIPTS` point to the Cosmic Board scripts (`board/scripts/`):

1. **Seed `BOARD.md`**: Create `<scratch>/BOARD.md` with columns:
   `| ID | Task | Model | Worktree / Target | Status | Output / Notes |`
2. **Launch Detached**: Write a pipeline script (`<scratch>/pipeline_<tag>.sh`) invoking `scripts/dispatch-loop.py` in parallel (`&` + `wait`) and launch detached alongside `scripts/watch_board.py`:
   ```bash
   nohup bash "$SCRATCH/pipeline_<tag>.sh" < /dev/null > "$SCRATCH/pipeline_<tag>.log" 2>&1 &
   PIPE_PID=$!
   nohup python3 "$SKILL_DIR/scripts/watch_board.py" "$PIPE_PID" \
     --board "$SCRATCH/BOARD.md" --html "$OUTPUT_DIR/board.html" \
     < /dev/null > "$SCRATCH/watch_board.log" 2>&1 &
   ```
3. **Zero-Reload Local Live Server (`serve_board.py`) & 4-State Manual-Archive Black Hole Flow**: Run the stdlib-only HTTP + SSE server (`http://127.0.0.1:4177` by default), which streams live state over `/events` (`/api/state`, `/api/logs`, `/api/report`, `/health`, `POST /api/archive`, `POST /api/unarchive`) and updates planets, the Gargantua Black Hole count, and the release QR beacon in place with zero page reload:
   ```bash
   python3 "$BOARD_SCRIPTS/serve_board.py" --board "$SCRATCH/BOARD.md" --port 4177
   ```
   - **Planet Modal Report & Live Logs**: Clicking any planet opens a dual-tab inspector — completed/ready-to-archive planets render their Markdown report via `GET /api/report?id=<ID>` (XSS-safe tables/code/copy raw `.md`, falling back to `brief_*.md`), while active/queued/rescue planets default to on-demand 16 KB tail logs via `GET /api/logs`.
   - **4-State Lifecycle (`QUEUED` -> `RUNNING` / `RESCUE(...)` -> `DONE / Ready to Archive` -> `ARCHIVED / Black Hole`)**: Completed `DONE` workers stay visibly orbiting as emerald-gold ready-to-archive worlds until you explicitly click **Archive** (or bulk **Archive All**), persisting archived IDs atomically into companion `board_archived.json` (zero conflict with `BOARD.md`) and playing the 2.1s WebGL gravitational Black Hole absorption animation.
   - **Low-Power Thermal Engine**: Deep-space FBM nebula bakes once per resize into a cached WebGL FBO texture; idle runs at 18fps (0fps when hidden/unfocused > 8s, or 0% GPU idle in static power-save mode with automatic 60fps bursts on absorption/drag/SSE).
4. **Register Queued Workers (`queue_board.py`)**: Use the file-locked CLI to enqueue `QUEUED (HH:MM)` workers with predecessor hints (`after Wxx` / `queued behind Wxx` / `等待 Wxx`), which render as amber proto-planets chained behind their predecessors with dashed golden trajectories toward the Golden Milestone planet:
   ```bash
   python3 "$BOARD_SCRIPTS/queue_board.py" --board "$SCRATCH/BOARD.md" \
     --id W33 --task "..." --model gpt-5.4 --after W32
   ```
5. **No Polling Spam**: Rely on `dispatch-loop.py` auto-resume on timeout (`TIMEOUT_RESUME`) and build auto-fix (`FIXING_BUILD`), reporting cleanly at milestones or when asked for status.
6. **Static HTML Export (`render_board.py`)**: Run `python3 "$BOARD_SCRIPTS/render_board.py" --board "$SCRATCH/BOARD.md" --html "$OUTPUT_DIR/board.html" --refresh-template` anytime to re-sort (`Blocked -> Active -> Waiting -> Done`) and export a standalone single-file `board.html`.

### Pluggable Release / OTA QR Interface & Optional Wave-End Release Hook (`ota_latest.json` / `release_latest.json`)

- **Optional Wave-End Release Hook**: For mobile or preview-driven repos, you may chain a detached build/OTA packaging worker automatically at the end of a clean wave to build a signed test artifact, publish to your private staging/OTA host, and refresh `release_latest.json` (or `ota_latest.json`) so the Golden Milestone planet's QR updates live via SSE. Keep production deploys, store submissions, and remote database migrations strictly gated on explicit human approval.
- `render_board.py` and `serve_board.py` auto-detect `ota_latest.json` or `release_latest.json` next to `BOARD.md` / `board.html` (or via `--ota <path>`).
- Supported JSON fields:
  - `app_name` / `title`, `version`, `build`, `commit`, `size_mb`, `sha256` (or `sha256_prefix`)
  - `page_url` (or `install_url` / `url`), optional `manifest_url`, `expires_at`, `published_at`, `notes`, `verified`
  - `qr_data_uri` (`data:image/png;base64,...`) **or** `qr_png` (relative/absolute PNG/SVG path, automatically embedded as a base64 data URI)
- When present, the QR code and build metadata are fused directly **inside** the Golden Milestone planet (`Ready to Install` / `装机就绪`): clicking it opens the unified modal with expiry countdown, install link, and copy button. When absent, the Golden Milestone planet renders cleanly as a target milestone node.

## 5. Field Pitfalls Reference

- Load [references/pitfalls.md](./references/pitfalls.md) on demand for copy-paste troubleshooting recipes (Xcode `DerivedData` cache & `xcodegen`, worktree `node_modules` symlink trap, Cloudflare `wrangler` auth & staging/prod isolation, `select.kqueue()` zero-CPU wait, and UI/asset guardrails).
