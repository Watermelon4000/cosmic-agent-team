#!/usr/bin/env python3
"""Audit actual tool-call opens of managed Skills and reference docs across local CLI transcripts."""

from __future__ import annotations

import argparse
import collections
import glob
import json
import os
import sys

TRANSCRIPT_ROOTS = [
    ("antigravity", os.path.expanduser("~/.gemini/antigravity/brain")),
    ("claude", os.path.expanduser("~/.claude/projects")),
    ("codex", os.path.expanduser("~/.codex/sessions")),
]
READ_TOOLS = {"read_file", "view_file", "Read", "run_command", "Bash", "exec_command", "shell_command"}


def extract_tool_calls(obj: object, blobs: list[str]) -> None:
    if isinstance(obj, dict):
        tname = obj.get("name") or obj.get("tool") or obj.get("toolName") or ""
        otype = obj.get("type")
        if (isinstance(tname, str) and tname in READ_TOOLS) or (
            isinstance(otype, str) and otype in ("tool_use", "function_call", "custom_tool_call")
        ):
            blobs.append(json.dumps(obj, ensure_ascii=False))
            return
        for v in obj.values():
            extract_tool_calls(v, blobs)
    elif isinstance(obj, list):
        for v in obj:
            extract_tool_calls(v, blobs)


def main() -> int:
    ap = argparse.ArgumentParser(description="Audit tool-call reads of SKILL.md and references/*.md files.")
    ap.add_argument(
        "--root",
        default=os.environ.get("AGENTS_REPO") or os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")),
        help="Root directory containing skills (defaults to $AGENTS_REPO or parent repo)",
    )
    args = ap.parse_args()
    repo_root = os.path.abspath(os.path.expanduser(args.root))

    skills: dict[str, tuple[str, int]] = {}
    for p in sorted(glob.glob(os.path.join(repo_root, "**/SKILL.md"), recursive=True)):
        name = os.path.basename(os.path.dirname(p))
        skills[name] = (os.path.relpath(p, repo_root), os.path.getsize(p))

    refs: dict[str, int] = {}
    for p in sorted(glob.glob(os.path.join(repo_root, "**/references/*.md"), recursive=True)):
        sname = os.path.basename(os.path.dirname(os.path.dirname(p)))
        rname = os.path.basename(p)
        refs[f"{sname}/references/{rname}"] = os.path.getsize(p)

    skill_counts = {s: collections.Counter() for s in skills}
    ref_counts = {r: collections.Counter() for r in refs}
    scanned = collections.Counter()

    for label, root in TRANSCRIPT_ROOTS:
        if not os.path.isdir(root):
            continue
        for dp, _, fns in os.walk(root):
            for fn in fns:
                if not fn.endswith(".jsonl") or fn == "transcript_full.jsonl":
                    continue
                scanned[label] += 1
                fp = os.path.join(dp, fn)
                seen_s: set[str] = set()
                seen_r: set[str] = set()
                try:
                    with open(fp, "rb") as fh:
                        for raw in fh:
                            if b"SKILL.md" not in raw and b"/references/" not in raw:
                                continue
                            try:
                                obj = json.loads(raw)
                            except Exception:
                                continue
                            blobs: list[str] = []
                            extract_tool_calls(obj, blobs)
                            if not blobs:
                                continue
                            joined = "\n".join(blobs)
                            for s in skills:
                                if s not in seen_s and f"{s}/SKILL.md" in joined:
                                    seen_s.add(s)
                            for r in refs:
                                if r not in seen_r and r in joined:
                                    seen_r.add(r)
                except OSError:
                    continue
                for s in seen_s:
                    skill_counts[s][label] += 1
                for r in seen_r:
                    ref_counts[r][label] += 1

    print("Scanned transcripts:", ", ".join(f"{k}={v}" for k, v in scanned.items()) or "none")
    print("\n=== SKILLS (actual tool-call reads) ===")
    for s, (_rel, sz) in sorted(skills.items(), key=lambda kv: (-sum(skill_counts[kv[0]].values()), -kv[1][1])):
        tot = sum(skill_counts[s].values())
        det = ", ".join(f"{k}:{v}" for k, v in sorted(skill_counts[s].items()) if v) or "0"
        print(f"  {s:30s} {sz:6d} B  opens={tot:3d}  ({det})")

    print("\n=== REFERENCES (actual tool-call reads) ===")
    for r, _sz in sorted(ref_counts.items(), key=lambda kv: (-sum(kv[1].values()), -refs[kv[0]])):
        tot = sum(ref_counts[r].values())
        det = ", ".join(f"{k}:{v}" for k, v in sorted(ref_counts[r].items()) if v) or "0"
        print(f"  {r:60s} {refs[r]:6d} B  opens={tot:3d}  ({det})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
