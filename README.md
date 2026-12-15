# Cosmic Agent Team

> **Cosmic multi-agent orchestration suite:** a WebGL Gargantua Black Hole & 3D Rotating Planet live SSE dashboard (with a built-in release/OTA QR beacon), a detached self-healing Chief-of-Staff CLI worker runner, and a battle-tested `AGENTS.md` / Skill maintenance framework.
>
> **宇宙级多智能体编排套件：** 基于 WebGL 卡冈图雅黑洞与 3D 旋转行星的零刷新 SSE 实时任务看板（内置扫码装机信标）、脱离式自愈总管并发调度器，以及经过实战验证的 `AGENTS.md` / Skill 维护体系。

[![Live Demo](https://img.shields.io/badge/Live%20Demo-GitHub%20Pages-fbbf24?style=flat-square&logo=github)](https://watermelon4000.github.io/cosmic-agent-team/)
[![License: MIT](https://img.shields.io/badge/License-MIT-38bdf8?style=flat-square)](./LICENSE)
[![Zero Dependencies](https://img.shields.io/badge/Dashboard-Zero%20Python%20Deps-10b981?style=flat-square)](#quick-start--快速开始)

![Cosmic Agent Board Hero Preview](assets/preview-cosmos.png)

**Live Interactive Demo / 在线交互演示:** [https://watermelon4000.github.io/cosmic-agent-team/](https://watermelon4000.github.io/cosmic-agent-team/)

---

## Three Pillars / 三大核心模块

### 1. Cosmic Agent Board (`board/`) — 宇宙级实时科技树看板

A locked `100vh` deep-space visualization that turns any Markdown `BOARD.md` task table into a living solar system with **zero Python runtime dependencies** (stdlib-only HTTP + SSE server and single-file static HTML exporter):

- **WebGL Deep Space & Gargantua Black Hole:** Volumetric FBM nebula, multi-depth twinkling starfield, and a Doppler-beamed Schwarzschild accretion disk holding all completed (`DONE`) tasks—click the Black Hole to expand/collapse finished satellites.
- **3D Rotating Ray-Sphere Planets:** Active (`RUNNING`, `VERIFYING`, `REVIEWING`), queued (`QUEUED` amber proto-planets with `after Wxx` dependency trajectories), and blocked/failed (`FAILED` volcanic lava planet) workers each render as distinct procedural 3D planets.
- **QR Code Fused Inside the Golden Planet:** When `ota_latest.json` or `release_latest.json` is present, the offline QR code and build metadata live directly inside the `Ready to Install / 装机就绪` Golden Planet—clicking it opens the unified install modal with expiry countdown and copyable install link.
- **Zero-Reload Local SSE Server (`serve_board.py`):** Streams live JSON snapshots over `/events` (`/api/state`, `/health`) and updates planets, Black Hole count, and release QR in place without flashing or reloading the page.

<details>
<summary>Screenshots: Expanded Black Hole & Ready-to-Install QR Modal / 截图：展开黑洞与装机二维码弹窗</summary>

| Black Hole Expanded (`DONE` Satellites) | Ready-to-Install Golden Planet Modal |
| :---: | :---: |
| ![Expanded Black Hole](assets/preview-expanded.png) | ![Ready to Install QR Modal](assets/preview-ota-modal.png) |

</details>

---

### 2. Chief-of-Staff Orchestration (`skills/chief-of-staff/`) — 单向总管并发调度 Skill

A single-entry orchestration skill for running detached local CLI workers (`codex`, `claude`, `agy`, `opencode`) in parallel git worktrees with serialized auto-merge:

- **Self-Healing Worker Loop (`dispatch-loop.py`):** Launches workers in isolated process groups (`start_new_session=True` + `os.killpg` clean timeout reaping), auto-resumes on turn timeouts (`TIMEOUT_RESUME`), auto-feeds failing build/test errors back into the warm session (`FIXING_BUILD`), and optionally runs read-only diff review (`--review-codex` / `--review-deepseek`).
- **Atomic File-Locked Board (`queue_board.py` & `update_board`):** Concurrent workers update `BOARD.md` safely via `fcntl.flock` without race conditions, supporting `QUEUED (HH:MM)` predecessor chains (`--after W15,W16`).
- **Zero-CPU Detached Watcher (`watch_board.py`):** Uses macOS/BSD `select.kqueue()` (`KQ_FILTER_VNODE` + `KQ_FILTER_PROC`) to sync `BOARD.md` -> `board.html` on change with ~0% idle CPU and exits automatically when the pipeline finishes (portable poll fallback on Linux).
- **Engineering Field Guide (`references/pitfalls.md`):** Hard-won recipes covering Xcode `DerivedData` incremental cache busting across worktrees, the `node_modules` symlink `git add` trap, Cloudflare `wrangler` stale token stripping, and `kqueue` waiting.

---

### 3. Maintain-Agents Hygiene (`skills/maintain-agents/`) — 领域 Agent 规范治理 Skill

A disciplined methodology for keeping `AGENTS.md`, `CLAUDE.md`, and skills lean, verifiable, and empirically grounded across centralized config repos (`~/my-agents` / `$AGENTS_REPO`):

- **Three-Bucket Rule Filter:** Every rule is classified into *Delete* (common sense / `ls`-obvious), *Convert to Code/Hook* (secrets, formatting, budgets), or *Keep Concise* (irreducible judgment calls & release gates).
- **40-Line / 110-Char `AGENTS.md` Budget (`scripts/pre-commit`):** Mechanically enforces root `AGENTS.md` conciseness (`<= 40` lines, non-table lines `<= 110` chars), blocks forbidden key/secret files (`.p8`, `.pem`, `.env*`, API tokens), and checks workspace sync drift on every commit.
- **Empirical Usage Auditor (`scripts/audit-usage.py`):** Scans local Antigravity, Claude Code, and Codex `.jsonl` session transcripts to measure actual tool-call open counts for every `SKILL.md` and `references/*.md`, surfacing 0-open bloat for pruning.
- **Hybrid Sync (`scripts/sync-links.example.sh`):** Explains and implements global symlinks (`~/.gemini/config/skills/`, `~/.claude/skills/`, `~/.codex/skills/`) paired with real workspace copies (`.agents/skills/`) to satisfy workspace-root containment checks.

---

## Quick Start / 快速开始

### Option A: Launch the Live SSE Dashboard (Zero Dependencies)

```bash
git clone https://github.com/Watermelon4000/cosmic-agent-team.git
cd cosmic-agent-team

# Start the zero-reload HTTP + SSE server on http://127.0.0.1:4177
python3 board/scripts/serve_board.py \
  --board examples/BOARD.md \
  --ota examples/release_latest.json \
  --port 4177
```

Open **http://127.0.0.1:4177** in your browser. Try updating a row in `examples/BOARD.md` or queuing a new task with `queue_board.py` and watch the cosmos update live in place:

```bash
python3 board/scripts/queue_board.py \
  --board examples/BOARD.md \
  --id W21 \
  --task "Run E2E Playwright smoke suite" \
  --model gpt-5.4 \
  --target starlight-web \
  --after W16 \
  --no-render
```

### Option B: Export a Standalone Single-File `board.html`

```bash
python3 board/scripts/render_board.py \
  --board examples/BOARD.md \
  --ota examples/release_latest.json \
  --out board.html \
  --refresh-template
```

### Option C: Install the Skills Globally

```bash
# Antigravity / Codex / Claude Code global skill directories
mkdir -p ~/.agents/skills ~/.gemini/config/skills ~/.claude/skills ~/.codex/skills

for skill in chief-of-staff maintain-agents; do
  ln -sfn "$PWD/skills/$skill" "$HOME/.agents/skills/$skill"
  ln -sfn "$PWD/skills/$skill" "$HOME/.gemini/config/skills/$skill"
  ln -sfn "$PWD/skills/$skill" "$HOME/.claude/skills/$skill"
  ln -sfn "$PWD/skills/$skill" "$HOME/.codex/skills/$skill"
done
```

Or copy `skills/chief-of-staff` and `skills/maintain-agents` directly into `<your-repo>/.agents/skills/`.

---

## Repository Layout / 目录结构

```text
cosmic-agent-team/
├── board/
│   ├── scripts/
│   │   ├── render_board.py              # Standalone static HTML exporter
│   │   ├── serve_board.py               # Zero-reload HTTP + SSE live server
│   │   └── queue_board.py               # File-locked QUEUED task registrar
│   └── templates/
│       └── board_template.html          # WebGL Deep Space + Black Hole + 3D Planets + QR Modal
├── skills/
│   ├── chief-of-staff/
│   │   ├── SKILL.md                     # Single-entry multi-CLI orchestration skill
│   │   ├── scripts/
│   │   │   ├── dispatch-loop.py         # Detached self-healing worker runner
│   │   │   └── watch_board.py           # Zero-CPU kqueue / poll board watcher
│   │   └── references/
│   │       └── pitfalls.md              # Multi-worktree, Xcode cache & kqueue field guide
│   └── maintain-agents/
│       ├── SKILL.md                     # Three-Bucket Filter & progressive-disclosure skill
│       └── scripts/
│           ├── pre-commit               # Secret, filename, 40-line AGENTS.md & drift gate
│           ├── audit-usage.py           # Transcript tool-call auditor for skills/refs
│           └── sync-links.example.sh    # Hybrid global-symlink + workspace-copy sync template
├── examples/
│   ├── BOARD.md                         # Sample board showcasing DONE, RUNNING, QUEUED & FAILED
│   └── release_latest.json              # Sample release/OTA metadata with embedded PNG QR
├── docs/
│   └── index.html                       # Pre-rendered GitHub Pages live demo
├── assets/                              # Playwright-verified screenshots
├── THIRD_PARTY_LICENSES.md              # MIT / Unlicense / NASA PD shader attributions
└── LICENSE                              # MIT License
```

---

## Credits & Licenses / 致谢与协议

- **Project License:** [MIT License](./LICENSE) — Copyright (c) 2026 Watermelon4000.
- **WebGL Shaders & Visual References:** See [THIRD_PARTY_LICENSES.md](./THIRD_PARTY_LICENSES.md) for attributions to Ashima Arts / Stefan Gustavson (`webgl-noise`, MIT), Rye Terrell (`space-3d` / `space-scene-2d`, The Unlicense), `Black-Hole-Simulator` & `oseiskar/black-hole` (MIT), and NASA SVS (Public Domain).
