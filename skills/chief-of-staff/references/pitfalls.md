# Field Pitfalls & Guardrails Reference

On-demand troubleshooting cheatsheet for `chief-of-staff` multi-agent pipelines.

## 1. iOS Multi-Worktree Cache & XcodeGen

- **Why `build/dd-sim` busts across worktrees**: Swift's incremental driver keys module/compilation inputs by absolute source file path. Alternating `wt-A` and `wt-B` against the same `-derivedDataPath` invalidates incremental caches and triggers full cold rebuilds + 16 GB RAM swap.
- **Fixed verify slot pattern**: Keep parallel coding workers build-free (`--verify-cmd` static/JSON checks only), then merge/reset into **one** fixed path (`main` or `$WORKTREE_ROOT/<repo>-verify`) and run a single locked incremental build:
  ```bash
  git -C "$VERIFY_WT" reset --hard origin/main
  flock "$MAIN_REPO/.xcodebuild.lock" \
    xcodebuild build -project "$VERIFY_WT/App.xcodeproj" -scheme App \
      -destination 'platform=iOS Simulator,name=iPhone 16 Pro' \
      -derivedDataPath "$MAIN_REPO/build/dd-sim" \
      -clonedSourcePackagesDirPath "$HOME/.cache/spm-<repo>"
  ```
- **XcodeGen after file add/remove**: Whenever Swift/resource files are added, deleted, or moved, regenerate the `.xcodeproj` before building:
  ```bash
  (cd "$WT" && xcodegen generate -q)
  ```

## 2. Worktree `node_modules` Symlink Trap

- `.gitignore` patterns with a trailing slash (`node_modules/`) ignore **directories only**—they do **not** ignore a symlink named `node_modules`.
- Running `git add -A` inside a worktree with a symlinked `node_modules` stages the symlink into Git!
- **Always unlink before staging/committing**, then re-link afterward if needed for local preview:
  ```bash
  [ -L "$WT/node_modules" ] && rm -f "$WT/node_modules"
  git -C "$WT" add -A && git -C "$WT" commit -m "..."
  # Re-link only if a local preview/test still needs it:
  # ln -s "$MAIN_REPO/node_modules" "$WT/node_modules"
  ```

## 3. Cloudflare `wrangler` Auth & Internal vs External Release Gate

- **Strip stale API tokens**: A leftover `CLOUDFLARE_API_TOKEN` in the shell environment overrides `wrangler`'s OAuth session and causes `403` permission errors. Always prefix deploys with `env -u CLOUDFLARE_API_TOKEN`:
  ```bash
  env -u CLOUDFLARE_API_TOKEN npx wrangler deploy
  ```
- **Internal vs External pre-flight check**: Never mix staging/internal artifacts with production/external channels:
  | Channel | Internal (Staging / Dev) | External (Prod / Release) |
  | :--- | :--- | :--- |
  | **API / Worker** | `staging` Wrangler env / preview URL | Production Wrangler deploy (needs approval) |
  | **iOS Build** | `Debug` / Internal OTA (`ota_latest.json`) | `Release` / App Store Connect (needs approval) |
  | **Web** | Local preview server | Production site deploy (needs approval) |
- **Scoped zero-diff gate**: Before committing unrelated web changes, confirm sensitive shared subtrees (e.g., localized landing routes) were not modified accidentally:
  ```bash
  git -C "$WT" diff --stat -- '<protected-subtree>'
  ```

## 4. Zero-CPU Detached Waiting (`select.kqueue`)

- Avoid tight `sleep`-polling loops when waiting on detached pipeline/worker PIDs in Python. On macOS/BSD, use `select.kqueue()` (`KQ_FILTER_PROC` + `KQ_NOTE_EXIT`) for 0% CPU wakeup:
  ```python
  import errno, select

  def wait_pids_kqueue(pids: list[int]) -> None:
      kq = select.kqueue()
      pending = set(pids)
      events = [
          select.kevent(pid, filter=select.KQ_FILTER_PROC,
                        flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                        fflags=select.KQ_NOTE_EXIT)
          for pid in pending
      ]
      for ev in events:
          try:
              kq.control([ev], 0)
          except OSError as exc:
              if exc.errno == errno.ESRCH:
                  pending.discard(ev.ident)
      while pending:
          for ev in kq.control(None, len(pending)):
              pending.discard(ev.ident)
      kq.close()
  ```
- Report at **milestones only** (start, wave merge, final completion/blocker) — never spam periodic status pings.

## 5. Visual Redesign & Generated Asset Guardrails

- **Single-screen sign-off first**: For UI/visual overhauls, prototype **one representative screen** locally and get user sign-off before rolling out across all pages and locales—never run monolithic blind site-wide rewrites.
- **Throttle image-generation concurrency**: Keep generated asset calls to `<= 3` concurrent/batched requests to avoid `429`/`503` rate-limit failures.
- **Original recomposition from references**: When passing style references, explicitly instruct: *"Draw inspiration only from color palette, lighting, and artistic medium; compose a completely original scene/layout—never clone the reference composition."*
- **Chroma-key backdrop rule**: Use solid `#FF00FF` (magenta) when the subject contains green tones; use solid `#00FF00` (pure green) otherwise.

## 6. Concurrent Merge `FETCH_HEAD` Race & Auto `project.pbxproj` Resolution

- **Never run `git pull --ff-only` concurrently**: Parallel worktree pipelines sharing `.git/FETCH_HEAD` collide and fail with `fatal: Cannot fast-forward to multiple branches.`
- **Locked fetch + merge + atomic helper**: Serialize the entire merge sequence under an exclusive `fcntl.flock` (`/tmp/<repo>-merge.lock`) and sync `main` strictly via `git fetch origin main && git merge --ff-only origin/main`.
- **Use `scripts/wt-merge.sh`**: Automatically unlinks symlinked `node_modules` before staging, holds the per-repo `flock`, rebases onto `main`, auto-resolves pure `*.xcodeproj/project.pbxproj` conflicts when `project.yml` is present (`git checkout --ours <pbxproj>` -> `xcodegen generate -q` -> `plutil -lint` -> `git add` -> `GIT_EDITOR=true git rebase --continue`), aborts cleanly on source conflicts, runs single-path verification (rolling back `main` on failure), pushes, and cleans up the worktree/branch.

## 7. CDN / Object Storage Verification WAF False Positive

- Bare `Python-urllib` `User-Agent` headers frequently trigger Cloudflare/edge WAF `403` false positives on public CDN or object-storage asset URLs.
- Always verify public CDN/model endpoints using `curl -fsSI` or a realistic client `User-Agent` (e.g., iOS `CFNetwork`), checking all three:
  - `HTTP 200` on `HEAD` / full `GET`
  - `Range: bytes=0-1023` returns `HTTP 206`
  - Downloaded payload matches the expected `SHA-256`.

## 8. iOS / SwiftUI Field Boundaries

- **Inline buttons in `Form` / `List` rows**: Always apply `.buttonStyle(.borderless)` to inline row buttons—without it, SwiftUI's row container swallows taps or triggers every button in the row at once. Guard internal preview/test menus at the top of `SettingsView` strictly with `#if DEBUG`.
- **iOS 26 `SpeechTranscriber` vs `DictationTranscriber`**: `SpeechTranscriber` does **not** support `AnalysisContext.contextualStrings` (only short-form `DictationTranscriber` accepts `contextualStrings`). For long-form proper-noun / domain-term correction, use `ReportingOption.alternativeTranscriptions` paired with on-device phonetic/entity mapping.
- **SwiftUI `Debug-iphoneos` (`-Onone`) 1 MB main-thread stack overflow**: Keep `< 12` linear modifiers on a complex root view (`body`) and never nest giant inline `some View` generic trees (which blow the 1 MB stack inside `TypeDecoder::decodeGenericArgs` under `-Onone` even when Release survives). Group pure side-effect observers (`.onChange`/`.onReceive`/`.task`) into sibling `.background` leaves and break deep generic chains with extracted `View` structs or a non-generic type boundary.

## 9. Two-Tier 3D Visual Asset Discipline

- Classify visual assets by native depth suitability before slicing or layering:
  - **Tier A ("Born-for-3D")**: Single high-volume isolated subject on a solid matte backdrop with clean silhouette margins (no cropped edges or edge-bleeding smoke) -> render as true multi-layer parallax relief.
  - **Tier B (Flat Archival / Full-Bleed Illustrations)**: Historical prints, dense flat paintings, or full-bleed compositions -> render as subtle micro-emboss / foil thick-paper cards instead of forcing fake depth slicing.

## 10. Codex Worktree `.git` Seatbelt & Silent Detached Failures

- **Codex Seatbelt `.git/worktrees` write block**: Running `codex exec --sandbox workspace-write` inside a Git worktree blocks writes to the shared `<main-repo>/.git/worktrees/<wt>` metadata directory; Codex edits files cleanly (or exports a `.bundle`) but cannot update `HEAD`, causing `verify-cmd` or `wt-merge.sh` retries to fail.
  - *Mechanical fix in `dispatch-loop.py`*: Automatically appends `--add-dir <git-common-dir>` for worktrees, instructs rescue agents to leave verified working-tree edits or export `<out_dir>/<job_id>_rescue.bundle`, and performs host-side bundle adoption (`git fetch <bundle> HEAD && git reset --hard FETCH_HEAD`) or auto-commit (unlinking any `node_modules` symlink first) before retrying `--verify-cmd` / `--post-cmd`.
- **Detached worker silent failures & active-task `queued` chat trap**: Background pipeline scripts that block or fail inside `dispatch-loop.py` do not notify the coordinator on their own, **and** keeping `watch-wave.py` open as an active agent `run_command` background task holds the session busy so user chat messages pile into `queued`.
  - *Mechanical fix (`scripts/watch-wave.py`)*: Launch a fully detached `nohup ... --notify --daemon-safe >/path/to/watch_wave.log 2>&1 </dev/null &` `kqueue` sentinel watching `BOARD.md`'s parent directory (`KQ_FILTER_VNODE`) and wave PIDs (`KQ_FILTER_PROC`, 0.0% CPU on macOS/BSD; 2s fallback on Linux) so the coordinator stays idle/responsive while any `BLOCKED`/`FAILED` status or wave exit fires an instant macOS notification (`Basso`/`Glass`), writes `--alert-file` JSON, and logs `SENTINEL_EVENT=WORKER_BLOCKED` or `WAVE_COMPLETE`.

## 11. Parallel iOS Wave Hygiene (Worktree Fetch, `.xcstrings`, Tests & Swift 5)

- **Branch off local `origin/main` during active merge waves**: When another `wt-merge.sh` is running, do **not** run an unlocked `git fetch origin main` before `git worktree add` (races `.git/FETCH_HEAD`). Create the new worktree directly from local `origin/main` and let `wt-merge.sh` fetch & rebase under its exclusive `flock`.
- **Auto-merged `.xcstrings` & multi-stage post-cmd rescue**: `wt-merge.sh` auto-merges disjoint `*.xcstrings` key additions via lossless 3-way JSON merge (aborting cleanly to the fallback rescue model if both sides edit the same key differently). `dispatch-loop.py` uses `--post-timeout 1800` (preventing false timeouts while queued on `flock`/build locks), `--max-post-rescues 2` (conflict pass + compile-fix pass), and `--max-rescue-timeout-resumes 1` so near-finished rescues resume instead of abandoning worktree edits.
- **Zero-`pbxproj`-conflict regression tests**: During a parallel iOS wave, prefer adding targeted `final class <Feature>Tests: XCTestCase` inside an existing registered `AppTests/*.swift` file untouched by sibling workers (`xcodebuild -only-testing:Target/<TestClass>` matches Swift class name, not filename) to avoid `project.pbxproj` churn.
- **`swiftc -parse` typechecking blind spot -> `swift-fast-typecheck.sh`**: `swiftc -parse` checks syntax only—it misses Swift 5 type/control-flow errors like implicit-return nested `switch` expressions (`missing return`) or `@MainActor` isolation violations. Run `scripts/swift-fast-typecheck.sh --repo "$MAIN_REPO" --wt "$WT"` as a zero-lock pre-flight (`-parse` + Stage-1 `-emit-sil` on app files + Stage-2 ephemeral worktree host `.swiftmodule` for `*Tests` with Xcode `TestingMacros` plugins, zero writes to `dd-sim`); use `dispatch-loop.py --wait-only --wait-for-done <IDs>` for zero-CPU barrier gates instead of inline Python.
- **`xcodebuild test` 600s diagnostic hang**: Always pass `-collect-test-diagnostics never -enableCodeCoverage NO` (or inject automatically in your build-lock wrapper) whenever `xcodebuild test` or `test-without-building` runs, preventing 600s simulator sysdiagnose stalls on test failure.
- **Clean post-OTA `project.pbxproj` drift**: After running a signed device build on `main`, check `git status --short` and revert stray build-generated `project.pbxproj` reorder drift before the next merge wave.
