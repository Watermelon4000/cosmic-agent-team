# Cosmic Agent Team — Demo Board (`BOARD.md`)

Updated automatically by worker orchestration scripts (`dispatch-loop.py`, `queue_board.py`).

| ID | Task | Model | Worktree / Target | Status | Output / Notes |
| :--- | :--- | :--- | :--- | :--- | :--- |
| W18 | Rescue OAuth token refresh race condition | gpt-5.4 | starlight-api | RESCUE(codex) (08:19) | Cross-model rescue fixing stale clock skew edge case in `wt/oauth-skew` |
| W15 | Implement WebSocket reconnect backoff | claude-sonnet-4-6 | starlight-ios | RUNNING (08:21) | Streaming jitter tests in isolated worktree `wt/ws-backoff` |
| W16 | Build WebGL volumetric starfield shader | gemini-2.5-pro | starlight-web | VERIFYING (08:22) | Running headless shader uniform & FPS verification |
| W17 | Audit SQLite WAL checkpoint concurrency | deepseek-reasoner | starlight-core | REVIEWING (08:23) | Read-only diff review on lock-order invariants |
| W19 | Package iOS TestFlight-free OTA manifest | gpt-5.4 | starlight-ios | QUEUED (08:23) | after W15 · Waits for reconnect backoff merge before release build |
| W20 | Publish release notes & changelog PR | claude-sonnet-4-6 | starlight-web | QUEUED (08:24) | after W16 + W19 · Final release announcement after build & web checks |
| W14 | Write zero-dependency SSE live hub | claude-sonnet-4-6 | starlight-infra | DONE (08:17) | Merged `wt/sse-hub` · See `reports/report_w14.md` |
| W13 | Add ETag caching to static asset CDN | gpt-5.4 | starlight-api | DONE (08:14) | 304 Not Modified hit rate 94% · See `reports/report_w13.md` |
| W12 | Implement push notification payload parser | deepseek-reasoner | starlight-ios | DONE (08:11) | Decoded rich media attachments · See `reports/report_w12.md` |
| W00 | Scaffold Starlight monorepo & strict TypeScript config | gpt-5.4 | starlight-infra | DONE (06:58) | Workspace aliases & strict tsconfig verified |
| W01 | Bootstrap monorepo CI & lint gates | gpt-5.4 | starlight-infra | DONE (07:05) | Merged `wt/ci-bootstrap` to `main` (zero lint errors) |
| W02 | Configure Swift Package Manager cache | claude-sonnet-4-6 | starlight-ios | DONE (07:12) | Shared `dd-sim` & SPM cache verified cleanly |
| W03 | Design Neon Noir glassmorphism tokens | gemini-2.5-pro | starlight-web | DONE (07:18) | Tailwind theme tokens merged cleanly |
| W04 | Add SQLite FTS5 full-text search index | gpt-5.4 | starlight-core | DONE (07:24) | Migration & query benchmark passed (1.8 ms p99) |
| W05 | Implement offline asset prefetcher | deepseek-reasoner | starlight-ios | DONE (07:31) | Verified background URLSession resume |
| W06 | Build API rate-limiter middleware | gpt-5.4 | starlight-api | DONE (07:38) | Unit & burst tests green |
| W07 | Add OpenTelemetry span exporter | claude-sonnet-4-6 | starlight-api | DONE (07:44) | Zero-allocation trace context propagation |
| W08 | Optimize SVG edge cutout masking | gemini-2.5-pro | starlight-web | DONE (07:50) | Smooth curved dependencies at 60 FPS |
| W09 | Add kqueue zero-CPU detached watcher | gpt-5.4 | starlight-infra | DONE (07:56) | Verified `KQ_FILTER_PROC` exit wakeup |
| W10 | Harden process-group timeout reaper | claude-sonnet-4-6 | starlight-infra | DONE (08:02) | `killpg` cleans orphaned subprocess trees |
| W11 | Add dark-mode accessibility contrast tests | gemini-2.5-pro | starlight-web | DONE (08:07) | WCAG AA contrast verified across modals |
