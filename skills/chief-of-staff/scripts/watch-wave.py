#!/usr/bin/env python3
"""Zero-CPU event-driven sentinel that wakes Chief-of-Staff on worker failure or wave completion."""

from __future__ import annotations

import argparse
import datetime
import errno
import json
import os
import pathlib
import select
import signal
import subprocess
import sys
import time


def parse_board(board_path: pathlib.Path) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    if not board_path.exists():
        return rows
    for line in board_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.startswith("|"):
            continue
        parts = [p.strip() for p in line.strip().strip("|").split("|")]
        if len(parts) < 6 or parts[0] in ("ID", "---") or parts[0].startswith(":---"):
            continue
        rows.append(
            {
                "id": parts[0],
                "task": parts[1],
                "model": parts[2],
                "target": parts[3],
                "status": parts[4],
                "note": parts[5],
            }
        )
    return rows


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError as exc:
        return exc.errno == errno.EPERM


def tail_file(path: pathlib.Path, max_lines: int = 25) -> str:
    if not path.is_file():
        return ""
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    return "\n".join(lines[-max_lines:])


def _find_pipeline_logs(watch_dir: pathlib.Path, job_id: str) -> list[pathlib.Path]:
    candidates = [
        watch_dir / f"pipeline_{job_id.lower().replace('-', '')}.log",
        watch_dir / f"pipeline_{job_id.lower()}.log",
    ]
    seen: set[pathlib.Path] = set()
    found: list[pathlib.Path] = []
    for cand in candidates:
        if cand not in seen and cand.is_file():
            seen.add(cand)
            found.append(cand)
    return found


def _now_iso() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def _send_macos_notification(title: str, message: str, sound: str) -> None:
    if sys.platform != "darwin":
        return
    clean_msg = " ".join(message.split())[:220]
    clean_title = " ".join(title.split())[:80]
    script = (
        f"display notification {json.dumps(clean_msg)} "
        f"with title {json.dumps(clean_title)} "
        f"sound name {json.dumps(sound)}"
    )
    try:
        subprocess.run(
            ["osascript", "-e", script],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except Exception:
        pass


def _write_alert_file(
    alert_file: str,
    event: str,
    jobs: list[dict[str, str]],
) -> None:
    if not alert_file:
        return
    path = pathlib.Path(alert_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "event": event,
        "timestamp": _now_iso(),
        "jobs": jobs,
    }
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(path)


def _wait_kqueue(
    watch_dir: pathlib.Path,
    watched_pids: list[int],
    exited_pids: set[int],
    max_wait: int,
    check_state,
    on_timeout,
) -> int:
    dir_flags = os.O_EVTONLY if hasattr(os, "O_EVTONLY") else os.O_RDONLY
    dir_fd = os.open(str(watch_dir), dir_flags)
    kq = select.kqueue()
    start = time.monotonic()
    try:
        vnode_ev = select.kevent(
            dir_fd,
            filter=select.KQ_FILTER_VNODE,
            flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
            fflags=select.KQ_NOTE_WRITE | select.KQ_NOTE_EXTEND | select.KQ_NOTE_RENAME,
        )
        kq.control([vnode_ev], 0, 0)

        for pid in watched_pids:
            if pid in exited_pids or not pid_alive(pid):
                exited_pids.add(pid)
                continue
            proc_ev = select.kevent(
                pid,
                filter=select.KQ_FILTER_PROC,
                flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                fflags=select.KQ_NOTE_EXIT,
            )
            try:
                kq.control([proc_ev], 0, 0)
            except OSError as exc:
                if exc.errno == errno.ESRCH:
                    exited_pids.add(pid)
                else:
                    raise

        # Close race window between initial check_state() and kevent registration.
        if check_state():
            return 0

        while True:
            elapsed = time.monotonic() - start
            remaining = max_wait - elapsed
            if remaining <= 0:
                on_timeout()
                return 0
            try:
                fired = kq.control(None, 16, min(remaining, 300.0))
            except OSError as exc:
                if exc.errno == errno.EINTR:
                    continue
                raise
            for ev in fired:
                if ev.filter == select.KQ_FILTER_PROC:
                    exited_pids.add(int(ev.ident))
            if fired:
                time.sleep(0.25)  # brief debounce for atomic write + board render
            if check_state():
                return 0
    finally:
        kq.close()
        os.close(dir_fd)


def _wait_poll(max_wait: int, check_state, on_timeout) -> int:
    start = time.monotonic()
    while True:
        elapsed = time.monotonic() - start
        remaining = max_wait - elapsed
        if remaining <= 0:
            on_timeout()
            return 0
        time.sleep(min(2.0, remaining))
        if check_state():
            return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Zero-CPU sentinel watching BOARD.md and worker PIDs for blocker/completion callbacks."
    )
    ap.add_argument("--board", required=True, help="Path to BOARD.md")
    ap.add_argument("--pids", default="", help="Optional comma-separated worker/pipeline PIDs to watch")
    ap.add_argument("--ignore-blocked", default="", help="Optional comma-separated job IDs to ignore if BLOCKED/FAILED")
    ap.add_argument("--repo", default="", help="Optional git repository path to print recent HEAD commits on completion")
    ap.add_argument("--max-wait", type=int, default=3600, help="Max wait seconds before TIMEOUT_HEARTBEAT (default: 3600)")
    ap.add_argument("--notify", action="store_true", help="Send native macOS notification on WORKER_BLOCKED / WAVE_COMPLETE")
    ap.add_argument("--alert-file", default="", help="Optional path to write JSON status {event, timestamp, jobs} on sentinel events")
    ap.add_argument("--daemon-safe", action="store_true", help="Ignore SIGHUP and emit clean timestamped logs for detached nohup execution")
    ap.add_argument("--once", action="store_true", help="Evaluate board/PID state once and exit immediately without waiting")
    args = ap.parse_args()

    if args.daemon_safe and hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, signal.SIG_IGN)

    def log_meta(msg: str) -> None:
        if args.daemon_safe:
            print(f"[{_now_iso()}] {msg}", flush=True)

    board_path = pathlib.Path(args.board)
    watch_dir = board_path.parent
    watch_dir.mkdir(parents=True, exist_ok=True)
    loop_logs = watch_dir / "loop_logs"
    watched_pids = [int(x.strip()) for x in args.pids.split(",") if x.strip().isdigit()]
    ignore_blocked = {x.strip() for x in args.ignore_blocked.split(",") if x.strip()}
    exited_pids: set[int] = set()

    log_meta(f"watch-wave started board={board_path} pids={watched_pids}")

    def is_live(pid: int) -> bool:
        if pid in exited_pids:
            return False
        if pid_alive(pid):
            return True
        exited_pids.add(pid)
        return False

    def on_timeout() -> None:
        rows = parse_board(board_path)
        log_meta("sentinel timeout reached")
        print("SENTINEL_EVENT=TIMEOUT_HEARTBEAT", flush=True)
        _write_alert_file(
            args.alert_file,
            "TIMEOUT_HEARTBEAT",
            [{"id": r["id"], "status": r["status"], "note": r["note"]} for r in rows],
        )

    def check_state() -> bool:
        rows = parse_board(board_path)
        blocked = [
            r
            for r in rows
            if (r["status"].upper().startswith("BLOCKED") or r["status"].upper().startswith("FAILED"))
            and r["id"] not in ignore_blocked
        ]
        if blocked:
            log_meta(f"detected {len(blocked)} blocked/failed job(s)")
            print("SENTINEL_EVENT=WORKER_BLOCKED", flush=True)
            for r in blocked:
                print(f"JOB={r['id']} STATUS={r['status']} NOTE={r['note']}", flush=True)
                if loop_logs.is_dir():
                    matches = sorted(loop_logs.glob(f"{r['id']}*"), key=lambda p: p.stat().st_mtime, reverse=True)
                    if matches:
                        print(f"--- LOG {matches[0].name} ---", flush=True)
                        print(tail_file(matches[0], 25), flush=True)
                for plog in _find_pipeline_logs(watch_dir, r["id"]):
                    print(f"--- LOG {plog.name} ---", flush=True)
                    print(tail_file(plog, 25), flush=True)
            _write_alert_file(
                args.alert_file,
                "WORKER_BLOCKED",
                [{"id": r["id"], "status": r["status"], "note": r["note"]} for r in blocked],
            )
            if args.notify:
                ids = ", ".join(r["id"] for r in blocked)
                _send_macos_notification(
                    "Cosmic Agent Team",
                    f"Worker blocked: {ids} ({blocked[0]['status']})",
                    "Basso",
                )
            return True

        live_pids = [p for p in watched_pids if is_live(p)]
        non_done = [
            (r["id"], r["status"])
            for r in rows
            if not r["status"].upper().startswith(("DONE", "SUPERSEDED"))
        ]
        if (watched_pids and not live_pids) or (not watched_pids and rows and not non_done):
            superseded_count = sum(1 for r in rows if r["status"].upper().startswith("SUPERSEDED"))
            log_meta(f"wave complete remaining_non_done={len(non_done)}")
            print("SENTINEL_EVENT=WAVE_COMPLETE", flush=True)
            print(f"REMAINING_NON_DONE={non_done}", flush=True)
            ota_path = watch_dir / "ota_latest.json"
            if ota_path.is_file():
                print("--- OTA_LATEST ---", flush=True)
                print(ota_path.read_text(encoding="utf-8", errors="ignore").strip(), flush=True)
            if args.repo:
                try:
                    head = subprocess.check_output(
                        ["git", "-C", args.repo, "log", "-n", "5", "--oneline"],
                        text=True,
                        stderr=subprocess.DEVNULL,
                    ).strip()
                    print("--- REPO_HEAD ---", flush=True)
                    print(head, flush=True)
                except Exception:
                    pass
            _write_alert_file(
                args.alert_file,
                "WAVE_COMPLETE",
                [{"id": r["id"], "status": r["status"], "note": r["note"]} for r in rows],
            )
            if args.notify:
                if not non_done:
                    summary = (
                        f"Wave complete ({len(rows)} jobs, all DONE)"
                        if superseded_count == 0
                        else f"Wave complete ({len(rows) - superseded_count} DONE, {superseded_count} SUPERSEDED)"
                    )
                else:
                    summary = f"Wave complete ({len(non_done)} non-DONE)"
                _send_macos_notification("Cosmic Agent Team", summary, "Glass")
            return True

        return False

    if check_state():
        return 0
    if args.once:
        log_meta("single-pass check complete (no terminal event)")
        print("SENTINEL_EVENT=NO_EVENT", flush=True)
        return 0

    if hasattr(select, "kqueue"):
        return _wait_kqueue(watch_dir, watched_pids, exited_pids, args.max_wait, check_state, on_timeout)
    return _wait_poll(args.max_wait, check_state, on_timeout)


if __name__ == "__main__":
    sys.exit(main())
