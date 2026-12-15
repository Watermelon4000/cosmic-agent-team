#!/usr/bin/env bash
# Atomic, flock-serialized worktree merge helper for parallel Chief-of-Staff workflows.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  wt-merge.sh --repo <main_repo> --wt <worktree_path> --branch <wt_branch> [options]

Required:
  --repo <path>              Path to main git repository
  --wt <path>                Path to feature git worktree
  --branch <name>            Worktree branch name (e.g. wt/feature)

Options:
  --main-branch <name>       Target main branch (default: main)
  --remote <name>            Git remote name (default: origin)
  --commit-msg <msg>         Commit uncommitted worktree changes before rebase
  --ios-project <path>       Xcode project path (rel to --repo or abs)
  --ios-scheme <scheme>      Xcode scheme for Simulator incremental build on main
  --build-lock-cmd <cmd>     Optional lock command prefix for xcodebuild (or WT_MERGE_BUILD_LOCK_CMD)
  --main-verify-cmd <cmd>    Shell verify command run in --repo after ff-merge
  --no-push                  Skip git push after merge and verification
  --keep-wt                  Keep worktree and branch after merge
  --wait-pid <pid>           Wait (kqueue 0% CPU on macOS/BSD) for PID before locking (repeatable)
  -h, --help                 Show this help
EOF
}

die() {
  echo "[wt-merge] ERROR: $*" >&2
  exit 1
}

REPO=""
WT=""
BRANCH=""
MAIN_BRANCH="main"
REMOTE="origin"
COMMIT_MSG=""
HAS_COMMIT_MSG=0
IOS_PROJECT=""
IOS_SCHEME=""
BUILD_LOCK_CMD="${WT_MERGE_BUILD_LOCK_CMD:-}"
MAIN_VERIFY_CMD=""
NO_PUSH=0
KEEP_WT=0
WAIT_PIDS=()

ORIG_ARGS=("$@")

while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo)
      [[ $# -ge 2 ]] || die "--repo requires a value"
      REPO="$2"
      shift 2
      ;;
    --wt)
      [[ $# -ge 2 ]] || die "--wt requires a value"
      WT="$2"
      shift 2
      ;;
    --branch)
      [[ $# -ge 2 ]] || die "--branch requires a value"
      BRANCH="$2"
      shift 2
      ;;
    --main-branch)
      [[ $# -ge 2 ]] || die "--main-branch requires a value"
      MAIN_BRANCH="$2"
      shift 2
      ;;
    --remote)
      [[ $# -ge 2 ]] || die "--remote requires a value"
      REMOTE="$2"
      shift 2
      ;;
    --commit-msg)
      [[ $# -ge 2 ]] || die "--commit-msg requires a value"
      COMMIT_MSG="$2"
      HAS_COMMIT_MSG=1
      shift 2
      ;;
    --ios-project)
      [[ $# -ge 2 ]] || die "--ios-project requires a value"
      IOS_PROJECT="$2"
      shift 2
      ;;
    --ios-scheme)
      [[ $# -ge 2 ]] || die "--ios-scheme requires a value"
      IOS_SCHEME="$2"
      shift 2
      ;;
    --build-lock-cmd)
      [[ $# -ge 2 ]] || die "--build-lock-cmd requires a value"
      BUILD_LOCK_CMD="$2"
      shift 2
      ;;
    --main-verify-cmd)
      [[ $# -ge 2 ]] || die "--main-verify-cmd requires a value"
      MAIN_VERIFY_CMD="$2"
      shift 2
      ;;
    --no-push)
      NO_PUSH=1
      shift
      ;;
    --keep-wt)
      KEEP_WT=1
      shift
      ;;
    --wait-pid)
      [[ $# -ge 2 ]] || die "--wait-pid requires a PID"
      [[ "$2" =~ ^[0-9]+$ ]] && [[ "$2" -gt 0 ]] || die "invalid --wait-pid: $2"
      WAIT_PIDS+=("$2")
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "unknown option: $1"
      ;;
  esac
done

[[ -n "$REPO" ]] || die "--repo is required"
[[ -n "$WT" ]] || die "--wt is required"
[[ -n "$BRANCH" ]] || die "--branch is required"
[[ -d "$REPO" ]] || die "--repo directory does not exist: $REPO"
[[ -d "$WT" ]] || die "--wt directory does not exist: $WT"

REPO="$(cd "$REPO" && pwd -P)"
WT="$(cd "$WT" && pwd -P)"

[[ "$REPO" != "$WT" ]] || die "--wt must not be the same directory as --repo"
[[ "$BRANCH" != "$MAIN_BRANCH" ]] || die "--branch must differ from --main-branch ($MAIN_BRANCH)"

if [[ -n "$IOS_PROJECT" && -z "$IOS_SCHEME" ]]; then
  die "--ios-project requires --ios-scheme"
fi

if [[ -n "$IOS_SCHEME" && -z "$IOS_PROJECT" ]]; then
  xcodeproj_matches=()
  while IFS= read -r p; do
    [[ -n "$p" ]] && xcodeproj_matches+=("$p")
  done < <(find "$REPO" -maxdepth 1 -name '*.xcodeproj' -print)
  if (( ${#xcodeproj_matches[@]} == 1 )); then
    IOS_PROJECT="${xcodeproj_matches[0]}"
  else
    die "--ios-scheme requires --ios-project (found ${#xcodeproj_matches[@]} .xcodeproj in $REPO)"
  fi
fi

REPO_NAME="$(basename "$REPO")"
LOCK_FILE="/tmp/${REPO_NAME}-merge.lock"

# Phase 1 (unlocked): optional kqueue PID wait + optional worktree commit.
if [[ "${_WT_MERGE_LOCK_HELD:-}" != "$LOCK_FILE" ]]; then
  if (( ${#WAIT_PIDS[@]} > 0 )); then
    python3 - "${WAIT_PIDS[@]}" <<'PY'
import errno
import os
import select
import sys
import time

pids = [int(x) for x in sys.argv[1:]]
if hasattr(select, "kqueue"):
    kq = select.kqueue()
    pending = set(pids)
    for pid in list(pending):
        ev = select.kevent(
            pid,
            filter=select.KQ_FILTER_PROC,
            flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
            fflags=select.KQ_NOTE_EXIT,
        )
        try:
            kq.control([ev], 0)
        except OSError as exc:
            if exc.errno == errno.ESRCH:
                pending.discard(pid)
            else:
                raise
    try:
        while pending:
            for ev in kq.control(None, len(pending)):
                pending.discard(ev.ident)
    finally:
        kq.close()
else:
    for pid in pids:
        while True:
            try:
                os.kill(pid, 0)
            except OSError:
                break
            time.sleep(0.25)
PY
  fi

  if (( HAS_COMMIT_MSG == 1 )); then
    if [[ -L "$WT/node_modules" ]]; then
      rm -f "$WT/node_modules"
    fi
    if [[ -n "$(git -C "$WT" status --porcelain)" ]]; then
      git -C "$WT" add -A
      if ! git -C "$WT" diff --cached --quiet; then
        git -C "$WT" commit -m "$COMMIT_MSG"
      fi
    fi
  fi

  exec python3 - "$LOCK_FILE" "$0" "${ORIG_ARGS[@]}" <<'PY'
import fcntl
import os
import subprocess
import sys

lock_file, script = sys.argv[1], sys.argv[2]
script_args = sys.argv[3:]
env = os.environ.copy()
env["_WT_MERGE_LOCK_HELD"] = lock_file

with open(lock_file, "a+", encoding="utf-8") as lf:
    fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
    proc = subprocess.run([script, *script_args], env=env)
    sys.exit(proc.returncode)
PY
fi

# Phase 2 (exclusive per-repo flock held across fetch -> rebase -> merge -> verify -> push -> cleanup).
CUR_MAIN_BRANCH="$(git -C "$REPO" symbolic-ref --short HEAD 2>/dev/null || true)"
[[ "$CUR_MAIN_BRANCH" == "$MAIN_BRANCH" ]] || die "main repo $REPO is on '${CUR_MAIN_BRANCH:-DETACHED}', expected '$MAIN_BRANCH'"

if ! git -C "$REPO" diff --quiet || ! git -C "$REPO" diff --cached --quiet; then
  die "main repo $REPO has dirty tracked changes; aborting merge"
fi

CUR_WT_BRANCH="$(git -C "$WT" symbolic-ref --short HEAD 2>/dev/null || true)"
[[ "$CUR_WT_BRANCH" == "$BRANCH" ]] || die "worktree $WT is on '${CUR_WT_BRANCH:-DETACHED}', expected '$BRANCH'"

if ! git -C "$WT" diff --quiet || ! git -C "$WT" diff --cached --quiet; then
  die "worktree $WT has uncommitted tracked changes; pass --commit-msg or commit first"
fi

# Never use `git pull` (prevents .git/FETCH_HEAD races across concurrent worktrees).
git -C "$REPO" fetch "$REMOTE" "$MAIN_BRANCH"
git -C "$REPO" merge --ff-only "$REMOTE/$MAIN_BRANCH"

is_rebase_in_progress() {
  local wt_dir="$1"
  local rm_dir ra_dir
  rm_dir="$(git -C "$wt_dir" rev-parse --git-path rebase-merge)"
  ra_dir="$(git -C "$wt_dir" rev-parse --git-path rebase-apply)"
  [[ "$rm_dir" = /* ]] || rm_dir="$wt_dir/$rm_dir"
  [[ "$ra_dir" = /* ]] || ra_dir="$wt_dir/$ra_dir"
  [[ -d "$rm_dir" || -d "$ra_dir" ]]
}

if ! git -C "$WT" rebase "$MAIN_BRANCH"; then
  attempt=0
  while true; do
    if ! is_rebase_in_progress "$WT"; then
      die "git rebase $MAIN_BRANCH failed in $WT"
    fi
    attempt=$((attempt + 1))
    if (( attempt > 10 )); then
      git -C "$WT" rebase --abort >/dev/null 2>&1 || true
      die "exceeded max (10) auto-resolve rebase-continue retries in $WT; aborted"
    fi

    conflicts="$(git -C "$WT" diff --name-only --diff-filter=U)"
    if [[ -z "$conflicts" ]]; then
      git -C "$WT" rebase --abort >/dev/null 2>&1 || true
      die "rebase stopped in $WT without unmerged files; aborted"
    fi

    all_auto=1
    pbx_files=()
    xcstrings_files=()
    while IFS= read -r f; do
      [[ -z "$f" ]] && continue
      if [[ "$f" == *.xcodeproj/project.pbxproj ]]; then
        pbx_files+=("$f")
      elif [[ "$f" == *.xcstrings ]]; then
        xcstrings_files+=("$f")
      else
        all_auto=0
        break
      fi
    done <<< "$conflicts"

    pbx_ready=1
    if (( ${#pbx_files[@]} > 0 )); then
      if [[ ! -f "$WT/project.yml" ]] || ! command -v xcodegen >/dev/null 2>&1 || ! command -v plutil >/dev/null 2>&1; then
        pbx_ready=0
      fi
    fi

    if (( all_auto == 1 && pbx_ready == 1 && (${#pbx_files[@]} + ${#xcstrings_files[@]}) > 0 )); then
      for xc in "${xcstrings_files[@]}"; do
        if ! python3 - "$WT" "$xc" <<'PY'
import json
import pathlib
import subprocess
import sys

wt_dir = pathlib.Path(sys.argv[1])
rel_path = sys.argv[2]

ls_proc = subprocess.run(
    ["git", "-C", str(wt_dir), "ls-files", "-u", "--", rel_path],
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text=True,
    check=False,
)
if ls_proc.returncode != 0:
    sys.stderr.write(f"[wt-merge] xcstrings ls-files failed for {rel_path}\n")
    sys.exit(1)

stages = set()
for line in ls_proc.stdout.splitlines():
    meta = line.split("\t", 1)[0].split()
    if len(meta) >= 3:
        stages.add(meta[2])

if "2" not in stages or "3" not in stages:
    sys.stderr.write(f"[wt-merge] xcstrings delete/modify conflict for {rel_path}; aborting\n")
    sys.exit(1)


def read_stage(stage: str):
    proc = subprocess.run(
        ["git", "-C", str(wt_dir), "show", f":{stage}:{rel_path}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise ValueError(f"git show :{stage}:{rel_path} failed")
    data = json.loads(proc.stdout)
    if not isinstance(data, dict) or not isinstance(data.get("strings"), dict):
        raise ValueError(f"invalid xcstrings schema in :{stage}:{rel_path}")
    return data


try:
    ours = read_stage("2")
    theirs = read_stage("3")
    base = read_stage("1") if "1" in stages else None
except Exception as exc:
    sys.stderr.write(f"[wt-merge] xcstrings parse error ({rel_path}): {exc}\n")
    sys.exit(1)

for key in ("sourceLanguage", "version"):
    vals = [d.get(key) for d in (base, ours, theirs) if d is not None]
    if len(set(json.dumps(v, sort_keys=True) for v in vals)) > 1:
        sys.stderr.write(f"[wt-merge] xcstrings top-level '{key}' conflict in {rel_path}\n")
        sys.exit(1)

extra_keys = set(ours.keys()) | set(theirs.keys()) | (set(base.keys()) if base is not None else set())
extra_keys.discard("strings")
for key in extra_keys:
    vals = [d.get(key) for d in (base, ours, theirs) if d is not None]
    if len(set(json.dumps(v, sort_keys=True) for v in vals)) > 1:
        sys.stderr.write(f"[wt-merge] xcstrings metadata '{key}' conflict in {rel_path}\n")
        sys.exit(1)

base_strings = base["strings"] if base is not None else {}
ours_strings = ours["strings"]
theirs_strings = theirs["strings"]
merged_strings = {}

for k in sorted(set(base_strings) | set(ours_strings) | set(theirs_strings)):
    in_b = k in base_strings
    in_o = k in ours_strings
    in_t = k in theirs_strings
    b_val = base_strings.get(k)
    o_val = ours_strings.get(k)
    t_val = theirs_strings.get(k)

    if in_o and in_t and o_val == t_val:
        merged_strings[k] = o_val
    elif not in_b:
        if in_o and not in_t:
            merged_strings[k] = o_val
        elif in_t and not in_o:
            merged_strings[k] = t_val
        else:
            sys.stderr.write(f"[wt-merge] xcstrings key conflict on added key '{k}' in {rel_path}\n")
            sys.exit(1)
    else:
        if in_o and o_val == b_val:
            if in_t:
                merged_strings[k] = t_val
        elif in_t and t_val == b_val:
            if in_o:
                merged_strings[k] = o_val
        else:
            sys.stderr.write(f"[wt-merge] xcstrings key conflict on '{k}' in {rel_path}\n")
            sys.exit(1)

merged_doc = dict(ours)
merged_doc["strings"] = merged_strings
out_text = json.dumps(merged_doc, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
json.loads(out_text)
(wt_dir / rel_path).write_text(out_text, encoding="utf-8")
PY
        then
          git -C "$WT" rebase --abort >/dev/null 2>&1 || true
          echo "[wt-merge] REBASE_CONFLICT in $WT (aborted):" >&2
          echo "$conflicts" >&2
          exit 1
        fi
        git -C "$WT" add -- "$xc"
      done

      if (( ${#pbx_files[@]} > 0 )); then
        for pbx in "${pbx_files[@]}"; do
          git -C "$WT" checkout --ours -- "$pbx"
        done
        if ! (cd "$WT" && xcodegen generate -q); then
          git -C "$WT" rebase --abort >/dev/null 2>&1 || true
          die "xcodegen generate -q failed during rebase auto-resolve; aborted"
        fi
        for pbx in "${pbx_files[@]}"; do
          if ! plutil -lint "$WT/$pbx" >/dev/null; then
            git -C "$WT" rebase --abort >/dev/null 2>&1 || true
            die "plutil -lint failed for $pbx during rebase auto-resolve; aborted"
          fi
          git -C "$WT" add -- "$pbx"
        done
      fi

      if GIT_EDITOR=true git -C "$WT" rebase --continue; then
        break
      fi
    else
      git -C "$WT" rebase --abort >/dev/null 2>&1 || true
      echo "[wt-merge] REBASE_CONFLICT in $WT (aborted):" >&2
      echo "$conflicts" >&2
      exit 1
    fi
  done
fi

OLD_MAIN="$(git -C "$REPO" rev-parse HEAD)"
git -C "$REPO" merge --ff-only "$BRANCH"

VERIFY_LOG=""
cleanup_verify_log() {
  if [[ -n "${VERIFY_LOG:-}" && -f "$VERIFY_LOG" ]]; then
    rm -f "$VERIFY_LOG"
  fi
}
trap cleanup_verify_log EXIT

verify_failed=0
if [[ -n "$IOS_SCHEME" || -n "$MAIN_VERIFY_CMD" ]]; then
  VERIFY_LOG="$(mktemp "${TMPDIR:-/tmp}/wt-merge-verify.XXXXXX")"
fi

if [[ -n "$IOS_SCHEME" ]]; then
  if [[ "$IOS_PROJECT" = /* ]]; then
    PROJ_PATH="$IOS_PROJECT"
  else
    PROJ_PATH="$REPO/$IOS_PROJECT"
  fi
  [[ -e "$PROJ_PATH" ]] || {
    git -C "$REPO" reset --hard "$OLD_MAIN"
    die "iOS project not found: $PROJ_PATH (rolled back $MAIN_BRANCH to $OLD_MAIN)"
  }

  IOS_DEST_VAL="${IOS_DEST:-iPhone 16 Pro}"
  DD_PATH="$REPO/build/dd-sim"
  SPM_PATH="$HOME/.cache/spm-$REPO_NAME"

  xb_cmd=(
    xcodebuild
    -project "$PROJ_PATH"
    -scheme "$IOS_SCHEME"
    -configuration Debug
    -destination "platform=iOS Simulator,name=$IOS_DEST_VAL"
    -derivedDataPath "$DD_PATH"
    -clonedSourcePackagesDirPath "$SPM_PATH"
    build
  )

  if [[ -n "$BUILD_LOCK_CMD" ]]; then
    quoted_xb=""
    for tok in "${xb_cmd[@]}"; do
      printf -v qtok '%q' "$tok"
      quoted_xb+="${quoted_xb:+ }$qtok"
    done
    if ! bash -lc "$BUILD_LOCK_CMD $quoted_xb" >> "$VERIFY_LOG" 2>&1; then
      verify_failed=1
    fi
  else
    if ! "${xb_cmd[@]}" >> "$VERIFY_LOG" 2>&1; then
      verify_failed=1
    fi
  fi
fi

if (( verify_failed == 0 )) && [[ -n "$MAIN_VERIFY_CMD" ]]; then
  if ! (cd "$REPO" && bash -lc "$MAIN_VERIFY_CMD") >> "$VERIFY_LOG" 2>&1; then
    verify_failed=1
  fi
fi

if (( verify_failed != 0 )); then
  echo "[wt-merge] === Post-merge verification error summary ===" >&2
  err_summary="$({ grep -E '(error:|BUILD FAILED|The following build commands failed)' "$VERIFY_LOG" || true; } | head -n 40)"
  if [[ -n "$err_summary" ]]; then
    echo "$err_summary" >&2
  fi
  echo "[wt-merge] === Verification log tail (last 50 lines) ===" >&2
  tail -n 50 "$VERIFY_LOG" >&2 || true
  echo "[wt-merge] ============================================" >&2
  git -C "$REPO" reset --hard "$OLD_MAIN"
  die "post-merge verification failed; rolled back $MAIN_BRANCH to $OLD_MAIN"
fi

if (( NO_PUSH == 0 )); then
  git -C "$REPO" push "$REMOTE" "$MAIN_BRANCH"
fi

SHORT_SHA="$(git -C "$REPO" rev-parse --short HEAD)"
if (( NO_PUSH == 0 )); then
  echo "MERGED_PUSHED $SHORT_SHA"
else
  echo "MERGED_LOCAL $SHORT_SHA"
fi

if (( KEEP_WT == 0 )); then
  git -C "$REPO" worktree remove --force "$WT"
  git -C "$REPO" branch -D "$BRANCH"
fi
