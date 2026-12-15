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

Maximize parallel coding (`<= 5` concurrent) and never queue for fake dependencies: only mark a worker as `QUEUED` behind a predecessor when it genuinely consumes that predecessor's code output, API contract, or audit report (or use `dispatch-loop.py --wait-for-done <ID1,ID2>` — plus `--wait-only` for standalone barrier gates — for a zero-CPU `kqueue` gate that holds `QUEUED` until upstreams reach `DONE`; harness failures like missing compiler plugins fast-fail as `VERIFY_HARNESS_ERROR` without wasting LLM rescue turns). Never queue an independent feature worktree behind an intermediate release build or unrelated PR merge—dispatch up to 5 independent coding/audit workers concurrently and serialize only their final merge/build stage via `scripts/wt-merge.sh` (`flock` + build lock):

1. **Coding / Editing Tasks**: Create one isolated git worktree per independent task off latest `origin/main`:
   ```bash
   WORKTREE_ROOT="${WORKTREE_ROOT:-$REPO/.worktrees}"
   git -C "$REPO" fetch origin main
   git -C "$REPO" worktree add -b "wt/<task>" "$WORKTREE_ROOT/$(basename "$REPO")-<task>" origin/main
   ```
   Pass `--cwd "$WT"` to `dispatch-loop.py`.
2. **Read-Only Audits / Research**: Do **not** create a worktree; run with `--cwd "$REPO"` and instruct the worker to write its structured report to `<scratch>/report_<id>.md`.
3. **Serialized Heavy Build Lock**: For resource-intensive toolchains (e.g. Xcode / Simulator / Rust / Flutter), wrap builds in a lock command (e.g., `flock`) and reuse shared caches (`-derivedDataPath "$MAIN_REPO/build/dd-sim" -clonedSourcePackagesDirPath "$HOME/.cache/spm-<repo>"`).
4. **Serialized Merge to `main` (`scripts/wt-merge.sh`)**: Prefer invoking `scripts/wt-merge.sh --repo "$REPO" --wt "$WT" --branch "wt/<task>" --commit-msg "..." [--ios-project ... --ios-scheme ...]` as `--post-cmd` instead of ad-hoc `git pull --ff-only` snippets:
   - Holds `/tmp/<repo>-merge.lock` (`fcntl.flock`), syncs strictly via `git fetch && git merge --ff-only origin/main` (preventing `.git/FETCH_HEAD` races), unlinks symlinked `node_modules` before `git add -A`, auto-resolves pure `project.pbxproj` (`xcodegen generate -q && plutil -lint`) and non-conflicting `*.xcstrings` localization JSON (lossless 3-way merge) conflicts, runs single-path verification (rolling back `main` on failure and surfacing compiler error lines before rollback), pushes, and removes the worktree + branch.
   - If source/key conflicts or post-merge build errors occur, `wt-merge.sh` aborts/rolls back cleanly and `dispatch-loop.py` (`--post-timeout 1800`, `--max-post-rescues 2`, `--max-rescue-timeout-resumes 1`) triggers cross-model `post-cmd` rescue with timeout auto-resume + retry (when `--fallback-engine` is configured and `--no-rescue-post-cmd` is not set) before escalating. For sandboxed Codex worktree rescues where `.git/worktrees` writes are blocked, `dispatch-loop.py` auto-passes `--add-dir <git-common-dir>` and runs host-side bundle adoption / uncommitted-edit auto-commit (`--no-auto-commit-rescue` to disable) before retrying verification or `wt-merge.sh`.
   - **Built-in Tier-3 Chief Auto-Triage (`ESCALATE(chief)`)**: Enabled by default (`--chief-engine` / `--chief-model` / `--chief-timeout 720`; disable with `--no-chief-escalate`). When primary + cross-model rescue still fail (`primary_failed`, `verify_cmd`, or `--post-cmd`), `dispatch-loop.py` enters `ESCALATE(chief)` with a full forensic brief (original brief, failure log tail, prior rescue summary, `git status/diff`, and a systemic sibling-file sweep directive), auto-commits/adopts edits, re-verifies, and retries `--post-cmd` (plus optional Tier-4 `--hard-blocker-model` deadlock turn if configured) before falling back to `BLOCKED_NEEDS_HUMAN`.

### Low-RAM / Constrained-SSD Parallel Strategy ("Edit in Parallel, Build on One Fixed Path")

- **Never duplicate heavy build caches per worktree**: Alternating multiple worktree paths against one shared Xcode `DerivedData` busts Swift's incremental cache on every path switch (causing full cold rebuilds + swap thrashing).
- **Parallel workers edit code only**: Keep parallel workers fast (~0 build RAM/disk churn) by running only lightweight static/lint/JSON checks inside `--verify-cmd` (for Swift, `scripts/swift-fast-typecheck.sh --repo "$REPO" --wt "$WT"` runs ~1–4s zero-lock syntax + warm `DerivedData` typechecks).
- **Single-path incremental verification**: Rebase/merge finished parallel branches and run **one** incremental build per merge wave on a **single fixed path** (`main` or one reusable fixed verify slot `$WORKTREE_ROOT/<repo>-verify`).
- **Cap default concurrent CLI workers (`<= 5`, maximize coding, never fake-queue)** (I/O-bound CLI coding/audit workers can run up to 5 concurrently on Apple Silicon while heavy builds stay strictly serialized 1-at-a-time via lock and same-repo `main` merges stay serialized via `wt-merge.sh` `flock`/`kqueue`) and link/clone large dependencies (`node_modules`, `.env*`) instead of deep-copying directories—unlinking any `node_modules` symlink before `git add`.

## 4. Zero-Wakeup Execution & Cosmic Board (`board.html` / Live SSE)

Let `SKILL_DIR` point to this skill folder and `BOARD_SCRIPTS` point to the Cosmic Board scripts (`board/scripts/`):

1. **Seed `BOARD.md`**: Create `<scratch>/BOARD.md` with columns:
   `| ID | Task | Model | Worktree / Target | Status | Output / Notes |`
2. **Launch Detached**: Write a pipeline script (`<scratch>/pipeline_<tag>.sh`) invoking `scripts/dispatch-loop.py` in parallel (`&` + `wait`; pass `--expect-file <path>` on report/artifact jobs so sibling UUID typos self-heal and missing files retry before `DONE`) and launch via `scripts/launch-detached.py` (`subprocess.Popen(..., start_new_session=True, stdin=subprocess.DEVNULL, close_fds=True)` — immune to tool-runner process-group teardown, and verifies spawned PIDs are alive):
   ```bash
   python3 "$SKILL_DIR/scripts/launch-detached.py" \
     --pipeline "$SCRATCH/pipeline_<tag>.sh" --pipeline-log "$SCRATCH/pipeline_<tag>.log" \
     --board "$SCRATCH/BOARD.md" --html "$OUTPUT_DIR/board.html" \
     --repo "$MAIN_REPO" --alert-file "$SCRATCH/sentinel_alert.json"
   ```
3. **Zero-Reload Local Live Server (`serve_board.py`) & 4-State Manual-Archive Black Hole Flow**: Run the stdlib-only HTTP + SSE server (`http://127.0.0.1:4177` by default), which streams live state over `/events` (`/api/state`, `/api/logs`, `/api/report`, `/health`, `POST /api/archive`, `POST /api/unarchive`) and updates planets, the Gargantua Black Hole count, and the release QR beacon in place with zero page reload:
   ```bash
   python3 "$BOARD_SCRIPTS/serve_board.py" --board "$SCRATCH/BOARD.md" --port 4177
   ```
   - **Planet Modal Report & Live Logs**: Clicking any planet opens a dual-tab inspector — completed/ready-to-archive planets default to a full-page scrollable Markdown report modal (`GET /api/report?id=<ID>`, XSS-safe tables/code/copy raw `.md`, falling back to `brief_*.md`), with metadata and tail logs tucked in the second tab (`GET /api/logs`), while active/queued/rescue planets default to on-demand 16 KB tail logs.
   - **4-State Lifecycle (`QUEUED` -> `RUNNING` / `RESCUE(...)` / `ESCALATE(...)` -> `DONE / Ready to Archive` -> `ARCHIVED / Black Hole`)**: Active `RESCUE(...)` and `ESCALATE(chief)` triage states stay glowing in the active mission belt; completed `DONE` workers align in a dedicated right-side vertical column as emerald-gold ready-to-archive worlds until you explicitly click **Archive** (or bulk **Archive All**), persisting archived IDs atomically into companion `board_archived.json` (zero conflict with `BOARD.md`) and playing the 2.1s WebGL gravitational Black Hole absorption animation.
   - **Low-Power Thermal Engine**: Deep-space FBM nebula bakes once per resize into a cached WebGL FBO texture; idle runs at 18fps (0fps when hidden/unfocused > 8s, or 0% GPU idle in static power-save mode with automatic 60fps bursts on absorption/drag/SSE).
4. **Register Queued Workers (`queue_board.py`)**: Use the file-locked CLI to enqueue `QUEUED (HH:MM)` workers with predecessor hints (`after Wxx` / `queued behind Wxx` / `等待 Wxx`), which render as amber proto-planets chained behind their predecessors with dashed golden trajectories toward the Golden Milestone planet:
   ```bash
   python3 "$BOARD_SCRIPTS/queue_board.py" --board "$SCRATCH/BOARD.md" \
     --id W33 --task "..." --model gpt-5.4 --after W32
   ```
5. **Non-Blocking Detached Wave Sentinel (`watch-wave.py`) — Never Hold an Active Session Task**: **NEVER** launch `watch-wave.py` as an active agent `run_command` background task—an active session task keeps the conversation busy and forces user chat messages into `queued`. Always launch `watch-wave.py` fully detached via `nohup` so the shell call returns immediately (`0%` CPU, zero chat blocking) and triggers instant macOS notifications (`--notify`: `Basso` on `WORKER_BLOCKED`, `Glass` on `WAVE_COMPLETE`) plus optional JSON alert output (`--alert-file`):
   ```zsh
   nohup python3 "$SKILL_DIR/scripts/watch-wave.py" \
     --board "$SCRATCH/BOARD.md" --pids "$PIPE_PID" --repo "$MAIN_REPO" \
     --max-wait 3600 --notify --daemon-safe \
     --alert-file "$SCRATCH/sentinel_alert.json" \
     > "$SCRATCH/watch_wave.log" 2>&1 < /dev/null &
   ```
   - Uses `kqueue` (`KQ_FILTER_VNODE` on `BOARD.md`'s directory + `KQ_FILTER_PROC` on `--pids`, 0.0% CPU on macOS/BSD; 2s fallback on Linux), emits `SENTINEL_EVENT=WORKER_BLOCKED` (with log tails), `SENTINEL_EVENT=WAVE_COMPLETE`, or `SENTINEL_EVENT=TIMEOUT_HEARTBEAT`, and supports `--once` for non-blocking single-pass checks.
6. **Static HTML Export (`render_board.py`)**: Run `python3 "$BOARD_SCRIPTS/render_board.py" --board "$SCRATCH/BOARD.md" --html "$OUTPUT_DIR/board.html" --refresh-template` anytime to re-sort (`Blocked -> Active -> Waiting -> Done`) and export a standalone single-file `board.html`.

### Pluggable Release / OTA QR Interface & Optional Wave-End Release Hook (`ota_latest.json` / `release_latest.json`)

- **Optional Wave-End Release Hook**: For mobile or preview-driven repos, you may chain a detached build/OTA packaging worker automatically at the end of a clean wave to build a signed test artifact, publish to your private staging/OTA host, and refresh `release_latest.json` (or `ota_latest.json`) so the Golden Milestone planet's QR updates live via SSE. Keep production deploys, store submissions, and remote database migrations strictly gated on explicit human approval.
- **Latest-Wins Release / OTA Coalescing (`--supersede-key`)**: Pass `--supersede-key ota:<repo>` on wave-end release/OTA `dispatch-loop.py` jobs so newer builds automatically supersede older `QUEUED` (or colliding `RUNNING`) jobs, inherit unfinished upstream waits, and auto-archive the superseded planet (`SUPERSEDED`).
- `render_board.py` and `serve_board.py` auto-detect `ota_latest.json` or `release_latest.json` next to `BOARD.md` / `board.html` (or via `--ota <path>`).
- Supported JSON fields:
  - `app_name` / `title`, `version`, `build`, `commit`, `size_mb`, `sha256` (or `sha256_prefix`)
  - `page_url` (or `install_url` / `url`), optional `manifest_url`, `expires_at`, `published_at`, `notes`, `verified`
  - `qr_data_uri` (`data:image/png;base64,...`) **or** `qr_png` (relative/absolute PNG/SVG path, automatically embedded as a base64 data URI)
- When present, the QR code and build metadata are fused directly **inside** the Golden Milestone planet (`Ready to Install` / `装机就绪`): clicking it opens the unified modal with expiry countdown, install link, and copy button. When absent, the Golden Milestone planet renders cleanly as a target milestone node.

## 5. Field Pitfalls Reference

- Load [references/pitfalls.md](./references/pitfalls.md) on demand for copy-paste troubleshooting recipes (Xcode `DerivedData` cache & `xcodegen`, worktree `node_modules` symlink trap, `FETCH_HEAD` race & `wt-merge.sh`, Cloudflare `wrangler` & CDN WAF UA checks, iOS/SwiftUI boundaries, `select.kqueue()` zero-CPU wait, and Two-Tier 3D asset guardrails).
