---
name: maintain-agents
description: >-
  Audit, refine, streamline, or update Domain Agent configs (`AGENTS.md`,
  `CLAUDE.md`, global/workspace `SKILL.md` folders, and shared references)
  stored in a centralized Git repo (`~/my-agents` or `$AGENTS_REPO`), and
  decide how to split rules across `AGENTS.md`, Skills, executable hooks/scripts,
  and project docs.
---

# Maintain Domain Agents (`maintain-agents`)

Treat each top-level workspace folder as one **Domain Agent** (for example `apps/`, `docs/`, `notes/`, `media/`), with all agent configs version-controlled in one centralized Git repo: **`~/my-agents`** (configurable via `$AGENTS_REPO`).

Every always-on line must **earn its context window**: replace prose with executable scripts, hooks, or tests whenever possible, and validate heavy guidance empirically instead of guessing.

## 1. Research & Inventory First

Before structural refactors:
1. **Check current specs**: review `agents.md`, `agentskills.io`, and your CLI agents' progressive-disclosure guidance (`AGENTS.md`, `CLAUDE.md`, `.agents/skills/`).
2. **Inventory & measure**: locate instruction files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, excluding `archive/`, `node_modules/`, `.git/`, `.worktrees/`), active skills, and references with byte sizes.
3. **Audit real usage**: run `scripts/audit-usage.py` to count actual tool-call opens of every `SKILL.md` and `references/*.md` across local Antigravity / Claude / Codex transcripts; flag 0-open docs as prune candidates.

## 2. Classify Every Claim (Three-Bucket Filter)

Interrogate every existing or proposed rule instead of merely rephrasing it shorter:

| Bucket | Examples | Action |
| :--- | :--- | :--- |
| **1. Common sense / restates code or `ls`** | Generic Git etiquette (`git push --force`, not clobbering dirty files), `ls`-visible directory tables, auto-discovered skill recaps, "read README first". | **Delete.** |
| **2. Mechanically enforceable** | Secret/filename scans, workspace drift checks, `AGENTS.md` line/length budgets, fixed CLI wrapper flags, timed preview wrappers. | **Convert to script, hook, linter, or test — then delete the prose.** |
| **3. Irreducible judgment call** | Production/release approval gates, non-obvious external boundaries (`archive/` read-only, `inbox/` move-not-copy), hardware limits, personal workflow/voice preferences. | **Keep concise** in the right tier below. |

## 3. Progressive Disclosure & Hygiene

| Layer | What belongs here | Anti-patterns (do NOT put here) |
| :--- | :--- | :--- |
| **1. Root `AGENTS.md`** *(Always-on)* | Irreducible cross-project hard guardrails, approval gates, non-obvious external boundaries, and workflow defaults. **Hard cap (enforced by `pre-commit`): <= 40 lines, non-table lines <= 110 chars.** | Generic platitudes, `ls`-obvious directory catalogs, auto-discovered skill summaries, multi-step CLI recipes better wrapped in a script, secrets. |
| **2. Skills (`SKILL.md`)** *(On-demand)* | Reusable multi-step SOPs, bundled `scripts/` or `references/`, specialized workflows (`< 500` lines; heavy docs under `references/`). | Universal always-on safety gates that must hold even when no skill triggers; stale one-off evidence logs nobody opens. |
| **3. Executable Code / Project Docs** | Hooks (`scripts/pre-commit`), helper scripts, per-project `README.md` / `docs/` / local non-committed runbooks. | Domain-wide rules duplicated across repos; credentials inside Git. |

### Rule-Writing Hygiene
- **Code/Hook before Prose**: When an agent hits a recurring mistake, first ask whether a hook, script, linter, or test can block it mechanically; add prose to `AGENTS.md` only when code cannot enforce it.
- **Empirical pruning for heavy guidance**: For bulky skills or large sub-directory `AGENTS.md` files (not trivial 1-line preferences), pre-register a prune rule and run a blinded A/B ablation on 1-2 real tasks (grading blinded diffs/artifacts, checking which files were actually opened) before keeping extra prose.
- **Cross-agent compatibility**: Keep domain `CLAUDE.md` as a 1-line `@AGENTS.md` shim.

## 4. Centralized `$AGENTS_REPO` Layout & Hybrid Sync

Store all source-of-truth files in **`~/my-agents`** (`$AGENTS_REPO`), synchronized by `scripts/sync-links.example.sh` (copied to `scripts/sync-links.sh` in your repo):

- **Why hybrid (Global symlinks + Workspace real copies)?**
  Some IDE/CLI agents enforce **workspace-root containment** on `<workspace>/.agents/skills/`: symlinks pointing outside the workspace are skipped, whereas real copies inside `<workspace>/.agents/skills/` work reliably across Antigravity, Codex, Claude Code, and Git-synced vaults. Global skills under `~/.gemini/config/skills/` follow symlinks cleanly.
- **Bundled scripts in `scripts/`**:
  - `sync-links.example.sh` (`--check` / `--pull`): syncs `global/` symlinks, mirrors `domains/<name>/` into workspaces, wires in-workspace `.claude/skills/*` links, and configures `git core.hooksPath`.
  - `pre-commit`: mechanically blocks forbidden filenames, leaked credentials, root `AGENTS.md` budget violations (`> 40` lines or non-table line `> 110` chars), and unsynced workspace drift.
  - `audit-usage.py`: transcript open-count auditor for all managed skills and references.
- **Global vs. Domain Skills**: Cross-domain -> `global/skills/<name>/`; single-domain -> `domains/<domain>/skills/<name>/`.

## 5. Confirm & Verify

- Before deleting/renaming sub-`AGENTS.md` files inside external git repos, deleting user skills/references, or committing in external repos, confirm scope with the user.
- After editing configs:
  1. Edited in workspace first -> run `"$AGENTS_REPO/scripts/sync-links.sh" --pull`; edited in `$AGENTS_REPO` -> run `"$AGENTS_REPO/scripts/sync-links.sh"`.
  2. Commit cleanly (`pre-commit` hook verifies secrets, `AGENTS.md` budget, and `sync-links.sh --check`) and push.
