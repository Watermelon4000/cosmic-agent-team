#!/usr/bin/env python3
"""File-locked CLI to register or update QUEUED/WAITING worker rows in BOARD.md and refresh board.html."""

from __future__ import annotations

import argparse
import datetime
import fcntl
import pathlib
import re
import sys

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import render_board  # noqa: E402

DEFAULT_HEADER = [
    "# Chief-of-Staff Live Task Board (`BOARD.md`)",
    "",
    "| ID | Task | Model | Worktree / Target | Status | Output / Notes |",
    "| :--- | :--- | :--- | :--- | :--- | :--- |",
]


def _clean_cell(value: str) -> str:
    return value.replace("|", "/").replace("\n", " ").strip() or "-"


def _parse_after_list(values: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for v in values:
        for tok in re.split(r"[\s,+、，/&]+", v.strip()):
            tok = tok.strip("` ")
            if tok and tok not in seen:
                seen.add(tok)
                out.append(tok)
    return out


def upsert_queued_row(
    board_path: pathlib.Path,
    job_id: str,
    task: str,
    model: str,
    target: str,
    status_code: str,
    notes: str,
    after_ids: list[str],
) -> dict:
    board_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = board_path.with_suffix(board_path.suffix + ".lock")
    now_hhmm = datetime.datetime.now().strftime("%H:%M")
    status_str = f"{status_code.upper()} ({now_hhmm})"

    clean_notes = notes.strip()
    if after_ids:
        existing_deps = set(render_board.extract_dependencies(job_id, clean_notes))
        missing = [a for a in after_ids if a not in existing_deps]
        if missing:
            wait_prefix = f"等待 {' + '.join(missing)}"
            clean_notes = f"{wait_prefix} · {clean_notes}" if clean_notes else wait_prefix
    if not clean_notes:
        clean_notes = "Queued for execution"

    new_row_md = (
        f"| {_clean_cell(job_id)} | {_clean_cell(task)} | {_clean_cell(model)} "
        f"| {_clean_cell(target)} | {_clean_cell(status_str)} | {_clean_cell(clean_notes)} |"
    )

    with open(lock_path, "w", encoding="utf-8") as lockf:
        fcntl.flock(lockf, fcntl.LOCK_EX)
        try:
            text = board_path.read_text(encoding="utf-8") if board_path.exists() else ""
            header_lines, rows = render_board.parse_board_rows(text)
            if not any(line.startswith("| ID |") for line in header_lines):
                header_lines = list(DEFAULT_HEADER)

            replaced = False
            rebuilt_rows: list[dict] = []
            for r in rows:
                if r["id"].strip() == job_id.strip():
                    _, parsed_new = render_board.parse_board_rows(
                        "| ID | Task | Model | Worktree / Target | Status | Output / Notes |\n"
                        "| :--- | :--- | :--- | :--- | :--- | :--- |\n"
                        + new_row_md
                        + "\n"
                    )
                    rebuilt_rows.extend(parsed_new)
                    replaced = True
                else:
                    rebuilt_rows.append(r)

            if not replaced:
                _, parsed_new = render_board.parse_board_rows(
                    "| ID | Task | Model | Worktree / Target | Status | Output / Notes |\n"
                    "| :--- | :--- | :--- | :--- | :--- | :--- |\n"
                    + new_row_md
                    + "\n"
                )
                rebuilt_rows.extend(parsed_new)

            sorted_rows = render_board.sort_rows(rebuilt_rows)
            rebuilt = list(header_lines)
            for r in sorted_rows:
                rebuilt.append(
                    f"| {r['id']} | {r['task_raw']} | {r['model_raw']} | {r['target_raw']} | {r['status_raw']} | {r['notes_raw']} |"
                )
            board_path.write_text("\n".join(rebuilt) + "\n", encoding="utf-8")
        finally:
            fcntl.flock(lockf, fcntl.LOCK_UN)

    return {
        "id": job_id,
        "status": status_str,
        "notes": clean_notes,
        "replaced": replaced,
    }


def main() -> int:
    ap = argparse.ArgumentParser(
        description="File-locked CLI to register or update QUEUED workers in BOARD.md and refresh board.html."
    )
    ap.add_argument("--board", default="BOARD.md", help="Path to BOARD.md (default: ./BOARD.md)")
    ap.add_argument("--id", required=True, help="Worker ID (e.g., W33)")
    ap.add_argument("--task", required=True, help="Concise task summary")
    ap.add_argument("--model", default="-", help="Planned model name")
    ap.add_argument("--target", default="-", help="Target repo or worktree")
    ap.add_argument(
        "--after",
        "--depends",
        dest="after",
        action="append",
        default=[],
        help="Predecessor worker ID(s), repeatable or comma/+ separated (e.g., --after W32 or --after W31,W34)",
    )
    ap.add_argument("--notes", default="", help="Optional queue notes")
    ap.add_argument(
        "--status",
        default="QUEUED",
        choices=("QUEUED", "WAITING", "PENDING"),
        help="Waiting status code (default: QUEUED)",
    )
    ap.add_argument("--html", "--out", dest="html", default="", help="Optional board.html path to refresh")
    ap.add_argument("--ota", default="", help="Optional ota_latest.json / release_latest.json path")
    ap.add_argument("--no-render", action="store_true", help="Only update BOARD.md without rendering static board.html")
    args = ap.parse_args()

    board_path = pathlib.Path(args.board).expanduser().resolve()
    after_ids = _parse_after_list(args.after)
    res = upsert_queued_row(
        board_path=board_path,
        job_id=args.id.strip(),
        task=args.task,
        model=args.model,
        target=args.target,
        status_code=args.status,
        notes=args.notes,
        after_ids=after_ids,
    )

    if not args.no_render:
        html_path = pathlib.Path(args.html).expanduser().resolve() if args.html else render_board.default_html_path(board_path)
        render_board.sync_board(
            board_path=board_path,
            html_path=html_path,
            repo_specs=[],
            sort_md=False,
            ota_path=args.ota or None,
        )

    action = "UPDATED" if res["replaced"] else "QUEUED"
    print(f"{action} {res['id']} -> {res['status']} ({res['notes']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
