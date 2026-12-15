#!/usr/bin/env bash
# Fast, read-only Swift 5 syntax parse + warm-DerivedData typecheck pre-flight.
# Zero writes to DerivedData and no build-lock wrapper required.
#
# Usage:
#   swift-fast-typecheck.sh --repo <main_repo> [--wt <wt_dir>] [--dd <dd_sim_path>] [--scheme <target_name>] [--files <f1> ...]

set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  swift-fast-typecheck.sh --repo <main_repo> [--wt <wt_dir>] [--dd <dd_sim_path>] [--scheme <target_name>] [--files <f1> ...]
EOF
}

REPO=""
WT=""
DD=""
SCHEME=""
FILES=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --repo)
      [[ $# -ge 2 ]] || { echo "[swift-fast-typecheck] ERROR: --repo requires a value" >&2; exit 2; }
      REPO="$2"
      shift 2
      ;;
    --wt)
      [[ $# -ge 2 ]] || { echo "[swift-fast-typecheck] ERROR: --wt requires a value" >&2; exit 2; }
      WT="$2"
      shift 2
      ;;
    --dd)
      [[ $# -ge 2 ]] || { echo "[swift-fast-typecheck] ERROR: --dd requires a value" >&2; exit 2; }
      DD="$2"
      shift 2
      ;;
    --scheme)
      [[ $# -ge 2 ]] || { echo "[swift-fast-typecheck] ERROR: --scheme requires a value" >&2; exit 2; }
      SCHEME="$2"
      shift 2
      ;;
    --files)
      shift
      while [[ $# -gt 0 && "$1" != --* ]]; do
        FILES+=("$1")
        shift
      done
      ;;
    *)
      echo "[swift-fast-typecheck] ERROR: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ -z "$REPO" ]]; then
  echo "[swift-fast-typecheck] ERROR: --repo is required" >&2
  usage >&2
  exit 2
fi

REPO="$(cd "$REPO" && pwd)"
if [[ -z "$WT" ]]; then
  WT="$REPO"
else
  WT="$(cd "$WT" && pwd)"
fi
if [[ -z "$DD" ]]; then
  DD="$REPO/build/dd-sim"
fi

add_unique_file() {
  local cand="$1"
  [[ -z "$cand" ]] && return 0
  if [[ "$cand" != /* ]]; then
    cand="$WT/$cand"
  fi
  [[ -f "$cand" && "$cand" == *.swift ]] || return 0
  local abs_dir abs_file
  abs_dir="$(cd "$(dirname "$cand")" && pwd)"
  abs_file="$abs_dir/$(basename "$cand")"
  local existing
  for existing in "${TARGET_FILES[@]+"${TARGET_FILES[@]}"}"; do
    [[ "$existing" == "$abs_file" ]] && return 0
  done
  TARGET_FILES+=("$abs_file")
}

TARGET_FILES=()

if [[ ${#FILES[@]} -gt 0 ]]; then
  for f in "${FILES[@]}"; do
    add_unique_file "$f"
  done
else
  # Auto-discover changed / untracked .swift files in --wt.
  if git -C "$WT" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    while IFS= read -r line; do
      [[ -z "$line" ]] && continue
      local_path="${line:3}"
      if [[ "$local_path" == *" -> "* ]]; then
        local_path="${local_path##* -> }"
      fi
      add_unique_file "$local_path"
    done < <(git -C "$WT" status --porcelain -- '*.swift' 2>/dev/null || true)

    while IFS= read -r rel; do
      add_unique_file "$rel"
    done < <(git -C "$WT" diff --name-only HEAD -- '*.swift' 2>/dev/null || true)

    if [[ ${#TARGET_FILES[@]} -eq 0 ]]; then
      if git -C "$WT" rev-parse --verify origin/main >/dev/null 2>&1; then
        while IFS= read -r rel; do
          add_unique_file "$rel"
        done < <(git -C "$WT" diff --name-only origin/main...HEAD -- '*.swift' 2>/dev/null || true)
      fi
    fi
  fi
fi

if [[ ${#TARGET_FILES[@]} -eq 0 ]]; then
  echo "[swift-fast-typecheck] no changed .swift files; OK"
  exit 0
fi

# Pass 1: Syntax parse (always).
for f in "${TARGET_FILES[@]}"; do
  xcrun swiftc -parse -swift-version 5 "$f"
done

# Pass 2: Best-effort fast read-only typecheck against warm Simulator artifacts.
DD_PROD="$DD/Build/Products/Debug-iphonesimulator"
if [[ ! -d "$DD_PROD" ]]; then
  echo "[swift-fast-typecheck] dd-sim cold; syntax parse passed (${#TARGET_FILES[@]} file(s))"
  exit 0
fi

HAS_MODULES=0
for mod in "$DD_PROD"/*.swiftmodule; do
  if [[ -e "$mod" ]]; then
    HAS_MODULES=1
    break
  fi
done

if [[ "$HAS_MODULES" -eq 0 ]]; then
  echo "[swift-fast-typecheck] dd-sim cold; syntax parse passed (${#TARGET_FILES[@]} file(s))"
  exit 0
fi

SDK_PATH="$(xcrun --sdk iphonesimulator --show-sdk-path)"
SDK_VER="$(xcrun --sdk iphonesimulator --show-sdk-version)"
DEV_DIR="$(xcode-select -p)"

detect_deployment_target() {
  local root yml pbx ver=""
  for root in "$WT" "$REPO"; do
    yml="$root/project.yml"
    if [[ -f "$yml" ]]; then
      ver="$(sed -nE 's/^[[:space:]]*iOS:[[:space:]]*"?([0-9]+(\.[0-9]+)?)"?.*/\1/p' "$yml" | head -n 1 || true)"
      if [[ -n "$ver" ]]; then
        echo "$ver"
        return 0
      fi
    fi
    for pbx in "$root"/*.xcodeproj/project.pbxproj; do
      if [[ -f "$pbx" ]]; then
        ver="$(sed -nE 's/.*IPHONEOS_DEPLOYMENT_TARGET = ([0-9]+(\.[0-9]+)?);.*/\1/p' "$pbx" | head -n 1 || true)"
        if [[ -n "$ver" ]]; then
          echo "$ver"
          return 0
        fi
      fi
    done
  done
  echo "$SDK_VER"
}

DEPLOY_TARGET="$(detect_deployment_target)"
TARGET_TRIPLE="arm64-apple-ios${DEPLOY_TARGET}-simulator"

GEN_MM="$DD/Build/Intermediates.noindex/GeneratedModuleMaps-iphonesimulator"
SIM_FW="$DEV_DIR/Platforms/iPhoneSimulator.platform/Developer/Library/Frameworks"
SIM_LIB="$DEV_DIR/Platforms/iPhoneSimulator.platform/Developer/usr/lib"

SEARCH_FLAGS=(-I "$DD_PROD")
[[ -d "$GEN_MM" ]] && SEARCH_FLAGS+=(-I "$GEN_MM")
[[ -d "$SIM_LIB" ]] && SEARCH_FLAGS+=(-I "$SIM_LIB")
SEARCH_FLAGS+=(-F "$DD_PROD")
[[ -d "$DD_PROD/PackageFrameworks" ]] && SEARCH_FLAGS+=(-F "$DD_PROD/PackageFrameworks")
[[ -d "$SIM_FW" ]] && SEARCH_FLAGS+=(-F "$SIM_FW")

if [[ -d "$GEN_MM" ]]; then
  for mm in "$GEN_MM"/*.modulemap; do
    [[ -f "$mm" ]] && SEARCH_FLAGS+=(-Xcc "-fmodule-map-file=$mm")
  done
fi

PLUGIN_FLAGS=()
INPROC_PLUGIN="$DEV_DIR/Toolchains/XcodeDefault.xctoolchain/usr/lib/swift/host/libSwiftInProcPluginServer.dylib"
[[ -f "$INPROC_PLUGIN" ]] && PLUGIN_FLAGS+=(-in-process-plugin-server-path "$INPROC_PLUGIN")
IOS_PLUGINS="$DEV_DIR/Platforms/iPhoneOS.platform/Developer/usr/lib/swift/host/plugins"
IOS_LOCAL_PLUGINS="$DEV_DIR/Platforms/iPhoneOS.platform/Developer/usr/local/lib/swift/host/plugins"
IOS_PLUGIN_SERVER="$DEV_DIR/Platforms/iPhoneOS.platform/Developer/usr/bin/swift-plugin-server"
if [[ -x "$IOS_PLUGIN_SERVER" ]]; then
  [[ -d "$IOS_PLUGINS" ]] && PLUGIN_FLAGS+=(-external-plugin-path "${IOS_PLUGINS}#${IOS_PLUGIN_SERVER}")
  [[ -d "$IOS_LOCAL_PLUGINS" ]] && PLUGIN_FLAGS+=(-external-plugin-path "${IOS_LOCAL_PLUGINS}#${IOS_PLUGIN_SERVER}")
fi
TC_PLUGINS="$DEV_DIR/Toolchains/XcodeDefault.xctoolchain/usr/lib/swift/host/plugins"
TC_LOCAL_PLUGINS="$DEV_DIR/Toolchains/XcodeDefault.xctoolchain/usr/local/lib/swift/host/plugins"
[[ -d "$TC_PLUGINS" ]] && PLUGIN_FLAGS+=(-plugin-path "$TC_PLUGINS")
[[ -d "$TC_LOCAL_PLUGINS" ]] && PLUGIN_FLAGS+=(-plugin-path "$TC_LOCAL_PLUGINS")

infer_module_dir() {
  local file="$1"
  if [[ "$file" == "$WT/"* ]]; then
    local rel="${file#"$WT"/}"
    local top="${rel%%/*}"
    if [[ -n "$top" && -d "$WT/$top" && -e "$DD_PROD/$top.swiftmodule" ]]; then
      echo "$top"
      return 0
    fi
  fi
  return 1
}

typecheck_one_file() {
  local file="$1"
  local mod_dir=""
  local mod_name="${SCHEME:-FastTypecheck}"
  local extra_flags=()
  local other_files=()

  if mod_dir="$(infer_module_dir "$file")"; then
    mod_name="$mod_dir"
    if [[ "$mod_name" == *Tests ]]; then
      extra_flags+=(-enable-testing)
    fi
    while IFS= read -r sib; do
      [[ "$sib" == "$file" ]] && continue
      other_files+=("$sib")
    done < <(find "$WT/$mod_dir" -type f -name '*.swift' 2>/dev/null | sort)

    for ds_dir in "$DD"/Build/Intermediates.noindex/*.build/Debug-iphonesimulator/"$mod_dir".build/DerivedSources; do
      if [[ -d "$ds_dir" ]]; then
        while IFS= read -r ds; do
          other_files+=("$ds")
        done < <(find "$ds_dir" -type f -name '*.swift' 2>/dev/null | sort)
      fi
    done
  else
    extra_flags+=(-enable-testing)
    if [[ -n "$SCHEME" && -d "$WT/$SCHEME" && -e "$DD_PROD/$SCHEME.swiftmodule" ]]; then
      mod_name="$SCHEME"
    fi
  fi

  xcrun swiftc -frontend -emit-sil -o /dev/null -swift-version 5 -DDEBUG \
    -module-name "$mod_name" \
    -sdk "$SDK_PATH" -target "$TARGET_TRIPLE" \
    "${extra_flags[@]+"${extra_flags[@]}"}" \
    "${PLUGIN_FLAGS[@]+"${PLUGIN_FLAGS[@]}"}" \
    "${SEARCH_FLAGS[@]}" \
    -primary-file "$file" \
    "${other_files[@]+"${other_files[@]}"}"
}

for f in "${TARGET_FILES[@]}"; do
  typecheck_one_file "$f"
done

echo "[swift-fast-typecheck] OK (${#TARGET_FILES[@]} file(s), target=$TARGET_TRIPLE)"
