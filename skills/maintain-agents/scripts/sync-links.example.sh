#!/usr/bin/env bash
# Example hybrid sync script for a centralized agent config repo (e.g. ~/my-agents / $AGENTS_REPO).
#
# Why hybrid (Global symlinks + Workspace real copies)?
# Agents that enforce workspace-root containment skip symlinks inside `<workspace>/.agents/skills/`
# pointing outside the workspace, whereas real copies inside `<workspace>/.agents/skills/` are discovered
# reliably across Antigravity, Codex, Claude Code, and Git-synced vaults.
# Global skills under `~/.gemini/config/skills/` follow symlinks cleanly.
#
# Usage:
#   ./sync-links.sh          # push $AGENTS_REPO -> workspaces + global symlinks
#   ./sync-links.sh --check  # read-only verification (non-zero on drift)
#   ./sync-links.sh --pull   # pull edits from workspaces -> $AGENTS_REPO
set -euo pipefail

REPO_ROOT="${AGENTS_REPO:-$(cd "$(dirname "$0")/.." && pwd)}"
MODE="push"
case "${1:-}" in
  "" ) MODE="push" ;;
  --check ) MODE="check" ;;
  --pull ) MODE="pull" ;;
  * ) echo "Usage: $0 [--check|--pull]" >&2; exit 2 ;;
esac

# Customize domain -> workspace mappings ("domain_name:path")
DOMAIN_SPECS=(
  "apps:$HOME/apps"
  "docs:$HOME/docs"
  "notes:$HOME/notes"
  "media:$HOME/media"
)

GLOBAL_SKILL_ROOTS=(
  "$HOME/.agents/skills"
  "$HOME/.gemini/config/skills"
  "$HOME/.claude/skills"
  "$HOME/.codex/skills"
)

ERRORS=0

ensure_link() {
  local target="$1"
  local link_path="$2"

  if [[ ! -e "$target" ]]; then
    echo "ERROR: target does not exist: $target" >&2
    ERRORS=$((ERRORS + 1))
    return
  fi

  if [[ -L "$link_path" ]]; then
    local current
    current="$(readlink "$link_path")"
    if [[ "$current" == "$target" ]]; then
      echo "OK    $link_path -> $target"
      return
    fi
    if [[ "$MODE" == "check" ]]; then
      echo "DRIFT $link_path -> $current (expected $target)" >&2
      ERRORS=$((ERRORS + 1))
      return
    fi
    ln -sfn "$target" "$link_path"
    echo "FIXED $link_path -> $target"
    return
  fi

  if [[ -e "$link_path" ]]; then
    echo "CONFLICT (real path, not symlink): $link_path (expected -> $target)" >&2
    ERRORS=$((ERRORS + 1))
    return
  fi

  if [[ "$MODE" == "check" ]]; then
    echo "MISS  $link_path (expected -> $target)" >&2
    ERRORS=$((ERRORS + 1))
    return
  fi

  mkdir -p "$(dirname "$link_path")"
  ln -s "$target" "$link_path"
  echo "LINK  $link_path -> $target"
}

sync_file() {
  local repo_file="$1"
  local ws_file="$2"

  if [[ "$MODE" == "pull" ]]; then
    if [[ -f "$ws_file" && ! -L "$ws_file" ]]; then
      if ! cmp -s "$repo_file" "$ws_file"; then
        cp -p "$ws_file" "$repo_file"
        echo "PULL  $ws_file -> $repo_file"
      else
        echo "OK    $ws_file"
      fi
    fi
    return
  fi

  if [[ "$MODE" == "check" ]]; then
    if [[ -L "$ws_file" ]]; then
      echo "DRIFT $ws_file is a symlink (expected real file synced from $repo_file)" >&2
      ERRORS=$((ERRORS + 1))
    elif [[ ! -f "$ws_file" ]]; then
      echo "MISS  $ws_file (expected copy of $repo_file)" >&2
      ERRORS=$((ERRORS + 1))
    elif ! cmp -s "$repo_file" "$ws_file"; then
      echo "DRIFT $ws_file differs from $repo_file" >&2
      ERRORS=$((ERRORS + 1))
    else
      echo "OK    $ws_file"
    fi
    return
  fi

  mkdir -p "$(dirname "$ws_file")"
  [[ -L "$ws_file" ]] && rm -f "$ws_file"
  if [[ ! -f "$ws_file" ]] || ! cmp -s "$repo_file" "$ws_file"; then
    cp -p "$repo_file" "$ws_file"
    echo "SYNC  $ws_file <- $repo_file"
  else
    echo "OK    $ws_file"
  fi
}

sync_dir() {
  local repo_dir="$1"
  local ws_dir="$2"

  if [[ "$MODE" == "pull" ]]; then
    if [[ -d "$ws_dir" && ! -L "$ws_dir" ]]; then
      if ! diff -rq -x '.DS_Store' -x '__pycache__' -x '.wrangler' -x '.git' "$repo_dir" "$ws_dir" >/dev/null 2>&1; then
        rsync -a --delete --exclude='.DS_Store' --exclude='__pycache__' --exclude='.wrangler' --exclude='.git' "$ws_dir/" "$repo_dir/"
        echo "PULL  $ws_dir -> $repo_dir"
      else
        echo "OK    $ws_dir"
      fi
    fi
    return
  fi

  if [[ "$MODE" == "check" ]]; then
    if [[ -L "$ws_dir" ]]; then
      echo "DRIFT $ws_dir is a symlink (expected real directory for workspace discovery)" >&2
      ERRORS=$((ERRORS + 1))
    elif [[ ! -d "$ws_dir" ]]; then
      echo "MISS  $ws_dir (expected copy of $repo_dir)" >&2
      ERRORS=$((ERRORS + 1))
    elif ! diff -rq -x '.DS_Store' -x '__pycache__' -x '.wrangler' -x '.git' "$repo_dir" "$ws_dir" >/dev/null 2>&1; then
      echo "DRIFT $ws_dir differs from $repo_dir" >&2
      ERRORS=$((ERRORS + 1))
    else
      echo "OK    $ws_dir"
    fi
    return
  fi

  mkdir -p "$(dirname "$ws_dir")"
  [[ -L "$ws_dir" ]] && rm -f "$ws_dir"
  mkdir -p "$ws_dir"
  if ! diff -rq -x '.DS_Store' -x '__pycache__' -x '.wrangler' -x '.git' "$repo_dir" "$ws_dir" >/dev/null 2>&1; then
    rsync -a --delete --exclude='.DS_Store' --exclude='__pycache__' --exclude='.wrangler' --exclude='.git' "$repo_dir/" "$ws_dir/"
    echo "SYNC  $ws_dir <- $repo_dir"
  else
    echo "OK    $ws_dir"
  fi
}

# 0. Ensure git pre-commit hook is active when hooks directory exists
if [[ -d "$REPO_ROOT/.git" && -d "$REPO_ROOT/scripts/hooks" ]]; then
  current_hooks="$(git -C "$REPO_ROOT" config --local --get core.hooksPath 2>/dev/null || true)"
  if [[ "$current_hooks" == "scripts/hooks" ]]; then
    echo "OK    git core.hooksPath -> scripts/hooks"
  elif [[ "$MODE" == "check" ]]; then
    echo "DRIFT git core.hooksPath is '${current_hooks:-<unset>}' (expected scripts/hooks)" >&2
    ERRORS=$((ERRORS + 1))
  elif [[ "$MODE" == "push" ]]; then
    git -C "$REPO_ROOT" config --local core.hooksPath scripts/hooks
    echo "FIXED git core.hooksPath -> scripts/hooks"
  fi
fi

# 1. Global AGENTS.md & global skills (symlinks work cleanly in global skill roots)
if [[ "$MODE" != "pull" ]]; then
  if [[ -f "$REPO_ROOT/global/AGENTS.md" ]]; then
    ensure_link "$REPO_ROOT/global/AGENTS.md" "$HOME/AGENTS.md"
    ensure_link "$REPO_ROOT/global/AGENTS.md" "$HOME/.gemini/config/AGENTS.md"
  fi

  if [[ -d "$REPO_ROOT/global/skills" ]]; then
    for skill_dir in "$REPO_ROOT/global/skills"/*; do
      [[ -d "$skill_dir" ]] || continue
      skill_name="$(basename "$skill_dir")"
      for root in "${GLOBAL_SKILL_ROOTS[@]}"; do
        ensure_link "$skill_dir" "$root/$skill_name"
      done
    done
  fi
fi

# 2. Domain agents: real synced copies inside workspace + in-workspace symlinks for .claude/skills
for spec in "${DOMAIN_SPECS[@]}"; do
  domain="${spec%%:*}"
  target_ws="${spec#*:}"
  domain_dir="$REPO_ROOT/domains/$domain"
  [[ -d "$domain_dir" ]] || continue
  if [[ ! -d "$target_ws" ]]; then
    echo "SKIP  domain '$domain': workspace not found ($target_ws)"
    continue
  fi

  [[ -f "$domain_dir/AGENTS.md" ]] && sync_file "$domain_dir/AGENTS.md" "$target_ws/AGENTS.md"
  [[ -f "$domain_dir/CLAUDE.md" ]] && sync_file "$domain_dir/CLAUDE.md" "$target_ws/CLAUDE.md"

  if [[ -d "$domain_dir/skills" ]]; then
    for skill_dir in "$domain_dir/skills"/*; do
      [[ -d "$skill_dir" ]] || continue
      skill_name="$(basename "$skill_dir")"
      ws_skill="$target_ws/.agents/skills/$skill_name"
      sync_dir "$skill_dir" "$ws_skill"
      if [[ "$MODE" != "pull" ]]; then
        ensure_link "$ws_skill" "$target_ws/.claude/skills/$skill_name"
      fi
    done
  fi
done

if (( ERRORS > 0 )); then
  echo "FAILED: $ERRORS issue(s) found." >&2
  exit 1
fi
echo "ALL SYNC & LINKS VERIFIED."
