#!/usr/bin/env python3
"""Spawn a detached pipeline, watch_board.py, and watch-wave.py in isolated POSIX sessions.

Using ``subprocess.Popen(..., start_new_session=True, stdin=subprocess.DEVNULL, close_fds=True)``
places every child in its own session and process group so tool-runner process-group teardown
(such as ``run_command`` exit) never reaps detached background workers.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import shlex
import subprocess
import sys
import time


def _tail_text(path: pathlib.Path, max_lines: int = 40) -> str:
    if not path.is_file():
        return ""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-max_lines:])


def _resolve_pipeline_cmd(raw: str) -> list[str]:
    stripped = raw.strip()
    if not stripped:
        raise ValueError("--pipeline must not be empty")
    cand = pathlib.Path(stripped)
    if cand.is_file() and not any(ch in stripped for ch in ("\n", ";", "&", "|", ">", "<")):
        if os.access(cand, os.X_OK) and cand.suffix != ".sh":
            return [str(cand)]
        return ["bash", str(cand)]
    tokens = shlex.split(stripped)
    if len(tokens) == 1 and pathlib.Path(tokens[0]).is_file():
        return ["bash", tokens[0]]
    return ["bash", "-lc", stripped]


def _spawn_detached(cmd: list[str], log_path: pathlib.Path, cwd: pathlib.Path | None = None) -> subprocess.Popen[bytes]:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "wb") as logf:
        return subprocess.Popen(
            cmd,
            cwd=str(cwd) if cwd else None,
            stdin=subprocess.DEVNULL,
            stdout=logf,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _probe_child(proc: subprocess.Popen[bytes]) -> tuple[bool, int | None]:
    rc = proc.poll()
    if rc is not None:
        return False, rc
    return _pid_alive(proc.pid), None


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Launch pipeline + optional watch_board.py + watch-wave.py in detached POSIX sessions."
    )
    ap.add_argument("--pipeline", required=True, help="Pipeline script path or shell command to run detached")
    ap.add_argument("--pipeline-log", required=True, help="Log path for pipeline stdout/stderr")
    ap.add_argument("--board", default="", help="Optional BOARD.md path (enables watch_board/watch-wave)")
    ap.add_argument("--html", default="", help="Optional board.html path (with --board, launches watch_board.py)")
    ap.add_argument("--repo", default="", help="Optional main repo path (with --board, launches watch-wave.py)")
    ap.add_argument("--alert-file", default="", help="Optional alert JSON path passed to watch-wave.py")
    ap.add_argument("--max-wait", type=int, default=3600, help="Max wait seconds for watch-wave.py (default: 3600)")
    ap.add_argument(
        "--verify-delay",
        type=float,
        default=1.5,
        help="Seconds to wait before verifying spawned PIDs are alive (default: 1.5)",
    )
    ap.add_argument("--cwd", default="", help="Optional working directory for the pipeline process")
    ap.add_argument("--watch-board-log", default="", help="Optional log path for watch_board.py")
    ap.add_argument("--watch-wave-log", default="", help="Optional log path for watch-wave.py")
    args = ap.parse_args()

    script_dir = pathlib.Path(__file__).resolve().parent
    pipeline_log = pathlib.Path(args.pipeline_log).expanduser().resolve()
    pipeline_cwd = pathlib.Path(args.cwd).expanduser().resolve() if args.cwd else None
    pipeline_cmd = _resolve_pipeline_cmd(args.pipeline)

    procs: dict[str, tuple[subprocess.Popen[bytes], pathlib.Path]] = {}

    pipe_proc = _spawn_detached(pipeline_cmd, pipeline_log, cwd=pipeline_cwd)
    procs["pipeline"] = (pipe_proc, pipeline_log)

    if args.board and args.html:
        watch_board_py = script_dir / "watch_board.py"
        if not watch_board_py.is_file():
            print(f"[launch-detached] ERROR: missing {watch_board_py}", file=sys.stderr, flush=True)
            return 1
        wb_log = (
            pathlib.Path(args.watch_board_log).expanduser().resolve()
            if args.watch_board_log
            else pipeline_log.parent / "watch_board.log"
        )
        wb_cmd = [
            sys.executable,
            str(watch_board_py),
            str(pipe_proc.pid),
            "--board",
            args.board,
            "--html",
            args.html,
        ]
        procs["watch_board"] = (_spawn_detached(wb_cmd, wb_log), wb_log)

    if args.board and args.repo:
        watch_wave_py = script_dir / "watch-wave.py"
        if not watch_wave_py.is_file():
            print(f"[launch-detached] ERROR: missing {watch_wave_py}", file=sys.stderr, flush=True)
            return 1
        ww_log = (
            pathlib.Path(args.watch_wave_log).expanduser().resolve()
            if args.watch_wave_log
            else pipeline_log.parent / "watch_wave.log"
        )
        ww_cmd = [
            sys.executable,
            str(watch_wave_py),
            "--board",
            args.board,
            "--pids",
            str(pipe_proc.pid),
            "--repo",
            args.repo,
            "--max-wait",
            str(args.max_wait),
            "--notify",
            "--daemon-safe",
        ]
        if args.alert_file:
            ww_cmd.extend(["--alert-file", args.alert_file])
        procs["watch_wave"] = (_spawn_detached(ww_cmd, ww_log), ww_log)

    if args.verify_delay > 0:
        time.sleep(args.verify_delay)

    summary: dict[str, object] = {}
    failed = False
    for name, (proc, log_path) in procs.items():
        alive, rc = _probe_child(proc)
        sid = None
        if alive:
            try:
                sid = os.getsid(proc.pid)
            except OSError:
                sid = None
        summary[name] = {
            "pid": proc.pid,
            "sid": sid,
            "alive": alive,
            "returncode": rc,
            "log": str(log_path),
        }
        if not alive and (rc is None or rc != 0):
            failed = True
            print(
                f"[launch-detached] ERROR: {name} (pid={proc.pid}) exited early with rc={rc}",
                file=sys.stderr,
                flush=True,
            )
            tail = _tail_text(log_path, 40)
            if tail:
                print(f"--- {log_path} ---\n{tail}", file=sys.stderr, flush=True)
        elif name == "pipeline" and not alive and rc == 0:
            # Short-lived pipeline exited 0 before verify-delay elapsed; warn clearly in summary.
            summary[name]["note"] = "completed quickly with rc=0"

    print(f"PIPE_PID={pipe_proc.pid}")
    if "watch_board" in procs:
        print(f"WATCH_BOARD_PID={procs['watch_board'][0].pid}")
    if "watch_wave" in procs:
        print(f"WATCH_WAVE_PID={procs['watch_wave'][0].pid}")
    print(json.dumps(summary, ensure_ascii=False))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
