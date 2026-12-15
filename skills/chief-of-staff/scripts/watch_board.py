#!/usr/bin/env python3
"""Watch BOARD.md for changes while a pipeline PID is alive (zero-CPU kqueue on macOS/BSD, portable fallback)."""

from __future__ import annotations

import argparse
import errno
import os
import pathlib
import select
import subprocess
import sys
import time


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        stat = subprocess.check_output(
            ["ps", "-o", "stat=", "-p", str(pid)],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        ).strip()
        if not stat or stat.startswith("Z"):
            return False
    except Exception:
        pass
    return True


def find_renderer(explicit_renderer: str = "") -> pathlib.Path | None:
    if explicit_renderer:
        cand = pathlib.Path(explicit_renderer).expanduser().resolve()
        if cand.is_file():
            return cand
    env_renderer = os.environ.get("COSMIC_BOARD_RENDERER", "").strip()
    if env_renderer:
        cand = pathlib.Path(env_renderer).expanduser().resolve()
        if cand.is_file():
            return cand
    here = pathlib.Path(__file__).resolve().parent
    candidates = [here / "render_board.py"]
    for parent in here.parents:
        candidates.append(parent / "board" / "scripts" / "render_board.py")
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def run_render(renderer: pathlib.Path, board: str, html: str, ota: str, repos: list[str]) -> None:
    cmd = [sys.executable, str(renderer), "--board", board]
    if html:
        cmd.extend(["--html", html])
    if ota:
        cmd.extend(["--ota", ota])
    for r in repos:
        cmd.extend(["--repo", r])
    subprocess.run(cmd, timeout=10, check=False)


def _board_sig(board_path: pathlib.Path) -> tuple[int, int] | None:
    try:
        st = board_path.stat()
        return (st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        return None


def _watch_kqueue(
    pipeline_pid: int,
    board_path: pathlib.Path,
    renderer: pathlib.Path,
    html: str,
    ota: str,
    repos: list[str],
    interval: float,
) -> None:
    kq = select.kqueue()
    dir_fd = -1
    proc_registered = False
    try:
        board_path.parent.mkdir(parents=True, exist_ok=True)
        dir_fd = os.open(str(board_path.parent), os.O_RDONLY)
        vnode_flags = (
            getattr(select, "KQ_NOTE_WRITE", 0x2)
            | getattr(select, "KQ_NOTE_RENAME", 0x20)
            | getattr(select, "KQ_NOTE_DELETE", 0x1)
            | getattr(select, "KQ_NOTE_EXTEND", 0x4)
        )
        events = [
            select.kevent(
                dir_fd,
                filter=select.KQ_FILTER_VNODE,
                flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                fflags=vnode_flags,
            )
        ]
        try:
            proc_ev = select.kevent(
                pipeline_pid,
                filter=select.KQ_FILTER_PROC,
                flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                fflags=select.KQ_NOTE_EXIT,
            )
            kq.control([proc_ev], 0)
            proc_registered = True
        except OSError as exc:
            if exc.errno != errno.ESRCH:
                proc_registered = False

        kq.control([events[0]], 0)

        last_sig = None
        while True:
            sig = _board_sig(board_path)
            if sig != last_sig and board_path.exists():
                run_render(renderer, str(board_path), html, ota, repos)
                last_sig = _board_sig(board_path) or sig

            if not pid_alive(pipeline_pid):
                break

            wait_timeout = max(0.5, interval) if not proc_registered else None
            triggered = kq.control(None, 4, wait_timeout)
            proc_exited = any(ev.filter == select.KQ_FILTER_PROC for ev in triggered)
            if proc_exited or not pid_alive(pipeline_pid):
                break

        if board_path.exists():
            run_render(renderer, str(board_path), html, ota, repos)
    finally:
        if dir_fd >= 0:
            os.close(dir_fd)
        kq.close()


def _watch_poll(
    pipeline_pid: int,
    board_path: pathlib.Path,
    renderer: pathlib.Path,
    html: str,
    ota: str,
    repos: list[str],
    interval: float,
) -> None:
    last_sig = None
    while True:
        sig = _board_sig(board_path)
        if sig != last_sig and board_path.exists():
            run_render(renderer, str(board_path), html, ota, repos)
            last_sig = _board_sig(board_path) or sig

        if not pid_alive(pipeline_pid):
            if board_path.exists():
                run_render(renderer, str(board_path), html, ota, repos)
            break
        time.sleep(interval)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Sync BOARD.md -> board.html on change and auto-exit when pipeline PID exits."
    )
    ap.add_argument("pipeline_pid", type=int, help="PID of the detached pipeline process to watch")
    ap.add_argument("--board", required=True, help="Path to BOARD.md")
    ap.add_argument("--html", default="", help="Path to board.html")
    ap.add_argument("--ota", default="", help="Optional path to ota_latest.json or release_latest.json")
    ap.add_argument("--renderer", default="", help="Optional explicit path to render_board.py")
    ap.add_argument("--repo", action="append", default=[], help="Optional label=path repo spec passed to render_board.py")
    ap.add_argument("--interval", type=float, default=2.5, help="Fallback poll interval in seconds (default: 2.5)")
    args = ap.parse_args()

    board_path = pathlib.Path(args.board).expanduser().resolve()
    renderer = find_renderer(args.renderer)
    if renderer is None:
        print("ERROR: render_board.py not found (pass --renderer or set COSMIC_BOARD_RENDERER)", file=sys.stderr)
        return 1

    if hasattr(select, "kqueue") and hasattr(select, "KQ_FILTER_VNODE"):
        _watch_kqueue(args.pipeline_pid, board_path, renderer, args.html, args.ota, args.repo, args.interval)
    else:
        _watch_poll(args.pipeline_pid, board_path, renderer, args.html, args.ota, args.repo, args.interval)
    return 0


if __name__ == "__main__":
    sys.exit(main())
