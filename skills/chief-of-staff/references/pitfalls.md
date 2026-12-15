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
