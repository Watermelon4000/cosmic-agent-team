# Cosmic Agent Team

> **Cosmic multi-agent orchestration suite:** a living low-power WebGL Gargantua Black Hole & deterministic 3D Model-Planet SSE dashboard (with a 4-state manual-archive lifecycle, full-page Markdown report & live log viewer, and built-in release/OTA QR beacon), a detached self-healing Chief-of-Staff CLI worker runner (`<= 5` parallel worktrees + atomic `wt-merge.sh` + automatic cross-model rescue), and a battle-tested `AGENTS.md` / Skill maintenance framework.
>
> **宇宙级多智能体编排套件：** 低功耗动态 WebGL 卡冈图雅黑洞与 3D 模型专属行星零刷新 SSE 任务看板（支持 4 状态手动归档黑洞吸入、全屏 Markdown 报告与终端日志弹窗、内置扫码装机信标）、脱离式自愈总管并发调度器（支持 `<= 5` 并行 worktree、原子化合流与跨模型自动救援），以及经过实战验证的 `AGENTS.md` / Skill 维护体系。

[![Live Demo](https://img.shields.io/badge/Live%20Demo-GitHub%20Pages-fbbf24?style=flat-square&logo=github)](https://watermelon4000.github.io/cosmic-agent-team/)
[![License: MIT](https://img.shields.io/badge/License-MIT-38bdf8?style=flat-square)](./LICENSE)
[![Zero Dependencies](https://img.shields.io/badge/Dashboard-Zero%20Python%20Deps-10b981?style=flat-square)](#quick-start--快速开始)

![Cosmic Agent Board Hero Preview](assets/preview-cosmos.png)

**Live Interactive Demo / 在线交互演示:** [https://watermelon4000.github.io/cosmic-agent-team/](https://watermelon4000.github.io/cosmic-agent-team/)

---

## Three Pillars / 三大核心模块

### 1. Cosmic Agent Board (`board/`) — 宇宙级实时科技树看板

A locked `100vh` deep-space visualization that turns any Markdown `BOARD.md` task table into a living solar system with **zero Python runtime dependencies** (stdlib-only HTTP + SSE server and single-file static HTML exporter):

- **Living Low-Power WebGL Cosmos:** Volumetric FBM deep-space nebula baked once per resize into a cached WebGL FBO texture, rotating distant spiral galaxies, shooting stars, and a Doppler-beamed Schwarzschild Gargantua Black Hole. Throttles cleanly to **18 FPS idle -> 0 FPS when unfocused**, with a **`⚡` 0% GPU static power-save toggle** for fanless laptops.
- **Galaxy-Emergence Planets & Crossing-Minimized Orbits:** New tasks erupt into orbit via a galaxy-emergence birth animation. Sugiyama global edge-crossing minimization pairs with obstacle-avoiding Bezier curves, **deterministic 3D planet skins per AI model** (`gpt-5.4`, `claude-sonnet-4-6`, `gemini-2.5-pro`, `deepseek-reasoner`, etc.), and an interactive **Model Planet Legend** (`🪐`).
- **4-State Manual-Archive Lifecycle & Full-Page Report Modal:**
  - Unarchived `DONE` worlds park in a dedicated **right-side vertical column** (`Ready to Archive`).
  - Clicking any planet opens a **dual-tab full-page scrollable Markdown report modal** (`GET /api/report` with GFM tables, code blocks, and raw `.md` copy) plus on-demand **16 KB live ANSI-stripped terminal logs** (`GET /api/logs`) in the second tab.
  - Clicking **Archive** (or **Archive All**) triggers a **2.1s WebGL Gargantua Black Hole gravitational absorption animation** and persists archived IDs atomically in companion `board_archived.json` (`POST /api/archive`).
- **QR Code Fused Inside the Golden Milestone Planet:** When `ota_latest.json` or `release_latest.json` is present, the offline QR code and build metadata live directly inside the `Ready to Install / 装机就绪` Golden Planet—clicking it opens the unified install modal with expiry countdown and copyable install link.
- **Zero-Reload Local SSE Server (`serve_board.py`):** Streams live JSON snapshots over `/events` (`/api/state`, `/api/report`, `/api/logs`, `/api/archive`, `/health`) and updates planets, Black Hole count, and release QR in place without reloading the page.

<details>
<summary>Screenshot Gallery: Report Modal, Expanded Black Hole & Ready-to-Install QR / 截图画廊：报告弹窗、展开黑洞与扫码装机</summary>

| Markdown Report Modal (`/api/report`) | Black Hole Expanded (`DONE` Satellites) |
| :---: | :---: |
| ![Markdown Report Modal](assets/preview-report-modal.png) | ![Expanded Black Hole](assets/preview-expanded.png) |

| Ready-to-Install Golden Planet Modal | Full Cosmic Tech Tree (`1440×900`) |
| :---: | :---: |
| ![Ready to Install QR Modal](assets/preview-ota-modal.png) | ![Cosmic Agent Board Overview](assets/preview-cosmos.png) |

</details>

---

### 2. Chief-of-Staff Orchestration (`skills/chief-of-staff/`) — 单向总管并发调度 Skill

A single-entry orchestration skill for running up to **5 parallel CLI coding & audit workers** (`<= 5`) across isolated git worktrees without fake-dependency queuing:

- **Self-Healing Worker Loop (`dispatch-loop.py`):** Launches workers (`codex`, `claude`, `agy`, `opencode`) in isolated process groups (`start_new_session=True` + `os.killpg` clean timeout reaping), auto-resumes on turn timeouts (`TIMEOUT_RESUME`), auto-feeds failing build/test errors back into the warm session (`FIXING_BUILD`), runs optional read-only diff reviews (`--review-codex` / `--review-deepseek`), and executes **automatic cross-model rescue (`RESCUE`)** on timeout, verify failure, and `--post-cmd` merge failure (`--fallback-engine`).
- **Atomic Worktree Merger (`wt-merge.sh`):** Serializes same-repo merges with per-repo `flock`, syncs strictly via race-free `git fetch && git merge --ff-only` (preventing concurrent `.git/FETCH_HEAD` corruption), unlinks symlinked `node_modules` before `git add -A`, auto-resolves pure Xcode `project.pbxproj` conflicts via `xcodegen generate -q && plutil -lint`, runs single-path verification (rolling back `main` on failure), and cleans up the worktree/branch.
- **Atomic File-Locked Board (`queue_board.py` & `update_board`):** Concurrent workers update `BOARD.md` safely via `fcntl.flock` without race conditions, supporting `QUEUED (HH:MM)` predecessor chains (`--after W15,W16`).
- **Zero-CPU Detached Watcher (`watch_board.py`):** Uses macOS/BSD `select.kqueue()` (`KQ_FILTER_VNODE` + `KQ_FILTER_PROC`) to sync `BOARD.md` -> `board.html` on change with ~0% idle CPU and exits automatically when the pipeline finishes (portable poll fallback on Linux).
- **Engineering Field Guide (`references/pitfalls.md`):** 9 battle-tested multi-agent engineering recipes covering Xcode `DerivedData` single-path verify slots, `node_modules` symlink `git add` traps, Cloudflare `wrangler` stale token stripping, `select.kqueue()` zero-CPU waiting, Two-Tier 3D visual asset discipline, concurrent `FETCH_HEAD` races & `wt-merge.sh`, CDN WAF UA false positives, and iOS/SwiftUI boundaries.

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

Open **http://127.0.0.1:4177** in your browser. Click any right-side `DONE` planet to read its Markdown report (`examples/reports/`) and archive it into the Gargantua Black Hole, or queue a new task into `examples/BOARD.md` with `queue_board.py` and watch it erupt into orbit live in place:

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
│   │   ├── render_board.py              # Standalone static HTML exporter & board_archived.json manager
│   │   ├── serve_board.py               # Zero-reload HTTP + SSE live server (/api/report, /api/logs, /api/archive)
│   │   └── queue_board.py               # File-locked QUEUED task registrar
│   └── templates/
│       └── board_template.html          # Living WebGL Cosmos + Black Hole + Model Planets + Report & QR Modals
├── skills/
│   ├── chief-of-staff/
│   │   ├── SKILL.md                     # Single-entry multi-CLI orchestration skill (<= 5 parallel worktrees)
│   │   ├── scripts/
│   │   │   ├── dispatch-loop.py         # Detached self-healing worker runner with cross-model RESCUE
│   │   │   ├── wt-merge.sh              # Atomic flock-serialized worktree merger & XcodeGen resolver
│   │   │   └── watch_board.py           # Zero-CPU kqueue / poll board watcher
│   │   └── references/
│   │       └── pitfalls.md              # 9 multi-worktree, FETCH_HEAD, Xcode cache & kqueue field recipes
│   └── maintain-agents/
│       ├── SKILL.md                     # Three-Bucket Filter & progressive-disclosure skill
│       └── scripts/
│           ├── pre-commit               # Secret, filename, 40-line AGENTS.md & drift gate
│           ├── audit-usage.py           # Transcript tool-call auditor for skills/refs
│           └── sync-links.example.sh    # Hybrid global-symlink + workspace-copy sync template
├── examples/
│   ├── BOARD.md                         # Sample board showcasing RESCUE, RUNNING, QUEUED & DONE lifecycle
│   ├── board_archived.json              # Companion Black Hole archived IDs store (12 archived worlds)
│   ├── release_latest.json              # Sample release/OTA metadata with embedded PNG QR
│   └── reports/                         # Sample Markdown reports served by /api/report
├── docs/
│   └── index.html                       # Pre-rendered GitHub Pages live demo
├── assets/                              # Headless Chrome verified 1440×900 dark-mode screenshots
├── THIRD_PARTY_LICENSES.md              # MIT / Unlicense / NASA PD shader attributions
└── LICENSE                              # MIT License
```

---

## Credits & Licenses / 致谢与协议

- **Project License:** [MIT License](./LICENSE) — Copyright (c) 2026 Watermelon4000.
- **WebGL Shaders & Visual References:** See [THIRD_PARTY_LICENSES.md](./THIRD_PARTY_LICENSES.md) for attributions to Ashima Arts / Stefan Gustavson (`webgl-noise`, MIT), Rye Terrell (`space-3d` / `space-scene-2d`, The Unlicense), `Black-Hole-Simulator` & `oseiskar/black-hole` (MIT), and NASA SVS (Public Domain).
