#!/usr/bin/env python3
"""Self-healing, zero-wakeup CLI worker orchestrator with atomic BOARD.md updates."""

from __future__ import annotations

import argparse
import datetime
import errno
import fcntl
import json
import os
import pathlib
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time

DEFAULT_BOARD_HEADER = [
    "# Chief-of-Staff Live Task Board (`BOARD.md`)",
    "",
    "Updated automatically by worker scripts.",
    "",
    "| ID | Task | Model | Worktree / Target | Status | Output / Notes |",
    "| :--- | :--- | :--- | :--- | :--- | :--- |",
]

QUOTA_LIMIT_RE = re.compile(r"(usage limit|rate limit|quota exceeded|429)", re.IGNORECASE)
TERMINAL_OK_STATUS_PREFIXES = ("DONE", "SUPERSEDED")
SUPERSEDE_HISTORY_LIMIT = 50

_VERIFY_PLUGIN_NOT_FOUND_RE = re.compile(r"plugin for module '([^']+)' not found")
_VERIFY_UNRECOGNIZED_ARGS_RE = re.compile(r"unrecognized arguments:\s*([^\n]+)", re.IGNORECASE)
_VERIFY_LAUNCH_ERR_RE = re.compile(
    r"(No such file or directory|Permission denied|command not found)",
    re.IGNORECASE,
)
_HARNESS_TRACEBACK_FRAME_RE = re.compile(
    r'File "[^"]*(?:chief-of-staff/scripts/|board/scripts/)[^"]*"'
)


def _extract_verify_launch_tokens(verify_cmd: str) -> list[str]:
    """Extract executable and script tokens from verify_cmd for launch-error matching."""
    raw = (verify_cmd or "").strip()
    if not raw:
        return []
    try:
        tokens = shlex.split(raw)
    except ValueError:
        tokens = raw.split()
    if not tokens:
        return []

    idx = 0
    while idx < len(tokens) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=.*$", tokens[idx]):
        idx += 1
    if idx >= len(tokens):
        return []

    candidates: list[str] = [tokens[idx]]
    base0 = pathlib.Path(tokens[idx]).name
    if base0 in ("env", "bash", "sh", "zsh", "python", "python3"):
        for sub in tokens[idx + 1 :]:
            if sub.startswith("-") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=.*$", sub):
                continue
            candidates.append(sub)
            break

    out: list[str] = []
    seen: set[str] = set()
    for tok in candidates:
        for item in (tok, pathlib.Path(tok).name):
            if item and item not in seen:
                seen.add(item)
                out.append(item)
    return out


def detect_verify_harness_error(output_text: str, verify_cmd: str) -> str | None:
    """Detect unambiguous verifier harness/environment failures that LLM edits cannot fix."""
    text = output_text or ""
    if not text.strip():
        return None

    m_plugin = _VERIFY_PLUGIN_NOT_FOUND_RE.search(text)
    if m_plugin:
        return f"missing Swift compiler plugin '{m_plugin.group(1)}'"

    m_arg = _VERIFY_UNRECOGNIZED_ARGS_RE.search(text)
    if m_arg:
        return f"verify script argument mismatch: {m_arg.group(1).strip()[:100]}"

    tb_idx = text.find("Traceback (most recent call last):")
    if tb_idx != -1 and _HARNESS_TRACEBACK_FRAME_RE.search(text[tb_idx:]):
        return "verify harness Python traceback"

    launch_tokens = _extract_verify_launch_tokens(verify_cmd)
    if launch_tokens:
        for line in text.splitlines():
            if not _VERIFY_LAUNCH_ERR_RE.search(line):
                continue
            if any(tok in line for tok in launch_tokens):
                return f"verify command launch error: {line.strip()[:120]}"

    return None


class _SignalInterrupt(BaseException):
    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


class _SupersededAbort(BaseException):
    """Raised when the current job is superseded by a newer --supersede-key job."""


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    """Terminate an entire child process group cleanly (SIGTERM -> wait 3s -> SIGKILL -> wait 2s)."""
    pgid = proc.pid
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except OSError:
        try:
            proc.terminate()
        except OSError:
            pass

    if proc.poll() is None:
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass

    # If leader exited quickly, give grandchildren a brief grace window before escalating.
    deadline = time.monotonic() + 0.3
    while True:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return
        except OSError:
            break
        if proc.poll() is not None and time.monotonic() >= deadline:
            break
        if proc.poll() is None:
            break
        time.sleep(0.05)

    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass

    if proc.poll() is None:
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass


def _drain_pipes(proc: subprocess.Popen[str], exc: subprocess.TimeoutExpired | None = None) -> tuple[str, str]:
    """Drain remaining stdout/stderr after process group termination."""
    try:
        rem_out, rem_err = proc.communicate(timeout=2)
        return (rem_out or ""), (rem_err or "")
    except Exception:
        out = ""
        err = ""
        if exc is not None:
            if isinstance(exc.stdout, bytes):
                out = exc.stdout.decode("utf-8", errors="replace")
            elif isinstance(exc.stdout, str):
                out = exc.stdout
            if isinstance(exc.stderr, bytes):
                err = exc.stderr.decode("utf-8", errors="replace")
            elif isinstance(exc.stderr, str):
                err = exc.stderr
        return out, err


def run_process_group(cmd: list[str], cwd: pathlib.Path | str, timeout: int | float) -> tuple[int, str, str, bool]:
    """Run cmd in a dedicated process group and reap all descendants on timeout or signal."""
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )

    is_main = threading.current_thread() is threading.main_thread()
    prev_handlers: dict[int, object] = {}

    def forward_signal(signum: int, _frame) -> None:
        try:
            os.killpg(proc.pid, signum)
        except OSError:
            pass
        raise _SignalInterrupt(signum)

    if is_main:
        for sig in (signal.SIGINT, signal.SIGTERM):
            prev_handlers[sig] = signal.signal(sig, forward_signal)

    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        rc = (128 + (-proc.returncode)) if proc.returncode < 0 else proc.returncode
        return rc, (stdout or ""), (stderr or ""), False
    except subprocess.TimeoutExpired as exc:
        _kill_process_group(proc)
        stdout, stderr = _drain_pipes(proc, exc)
        return 124, stdout, stderr, True
    except _SignalInterrupt:
        if is_main:
            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, signal.SIG_IGN)
        _kill_process_group(proc)
        _drain_pipes(proc)
        raise
    except BaseException:
        _kill_process_group(proc)
        _drain_pipes(proc)
        raise
    finally:
        for sig, handler in prev_handlers.items():
            signal.signal(sig, handler)


def find_renderer(
    board_path: pathlib.Path | str,
    explicit_renderer: str = "",
    include_local: bool = True,
) -> pathlib.Path | None:
    board_path = pathlib.Path(board_path)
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
    candidates: list[pathlib.Path] = []
    if include_local:
        candidates.append(board_path.parent / "render_board.py")
    candidates.append(here / "render_board.py")
    for parent in here.parents:
        candidates.append(parent / "board" / "scripts" / "render_board.py")
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def update_board(
    board_path: pathlib.Path | str,
    job_id: str,
    status: str,
    note: str,
    task_desc: str = "",
    model: str = "",
    target: str = "",
    html_path: pathlib.Path | str = "",
    repos: list[str] | None = None,
    renderer_path: str = "",
) -> None:
    board_path = pathlib.Path(board_path)
    html_obj = pathlib.Path(html_path) if html_path else None
    board_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = board_path.with_suffix(board_path.suffix + ".lock")
    now = datetime.datetime.now().strftime("%H:%M")
    safe_note = note.replace("\n", " ").replace("|", "/")[:220]
    with open(lock_path, "w", encoding="utf-8") as lockf:
        fcntl.flock(lockf, fcntl.LOCK_EX)
        try:
            text = board_path.read_text(encoding="utf-8") if board_path.exists() else ""
            lines = text.splitlines() if text.strip() else list(DEFAULT_BOARD_HEADER)
            if not any(ln.startswith("| ID |") for ln in lines):
                lines = list(DEFAULT_BOARD_HEADER) + lines
            found = False
            out = []
            for line in lines:
                if line.startswith(f"| {job_id} |"):
                    parts = [p.strip() for p in line.split("|")]
                    if len(parts) >= 7:
                        parts[5] = f"{status} ({now})"
                        parts[6] = safe_note
                        if not status.upper().startswith("SUPERSEDED") and parts[4].strip("` ").upper().startswith("SUPERSEDED"):
                            out.append(line)
                            found = True
                            continue
                        line = "| " + " | ".join(parts[1:-1]) + " |"
                        found = True
                out.append(line)
            if not found:
                safe_task = (task_desc or job_id).replace("\n", " ").replace("|", "/")
                safe_model = (model or "-").replace("\n", " ").replace("|", "/")
                safe_target = (target or "-").replace("\n", " ").replace("|", "/")
                out.append(
                    f"| {job_id} | {safe_task} | {safe_model} | {safe_target} | {status} ({now}) | {safe_note} |"
                )
            board_path.write_text("\n".join(out) + "\n", encoding="utf-8")
        finally:
            fcntl.flock(lockf, fcntl.LOCK_UN)

    renderer = find_renderer(board_path, renderer_path)
    if renderer:
        cmd = [sys.executable, str(renderer), "--board", str(board_path)]
        if html_obj:
            cmd.extend(["--html", str(html_obj)])
        for repo_spec in repos or []:
            cmd.extend(["--repo", repo_spec])
        try:
            subprocess.run(cmd, timeout=10, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass


def _parse_wait_ids(raw: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for tok in re.split(r"[\s,]+", (raw or "").strip()):
        tid = tok.strip("` ")
        if tid and tid not in seen:
            seen.add(tid)
            out.append(tid)
    return out


def read_board_statuses(board_path: pathlib.Path | str) -> dict[str, str]:
    """Read {job_id: UPPERCASE_STATUS} safely from BOARD.md under shared flock."""
    board_path = pathlib.Path(board_path)
    if not board_path.exists():
        return {}
    board_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = board_path.with_suffix(board_path.suffix + ".lock")
    with open(lock_path, "w", encoding="utf-8") as lockf:
        fcntl.flock(lockf, fcntl.LOCK_SH)
        try:
            text = board_path.read_text(encoding="utf-8", errors="ignore")
        finally:
            fcntl.flock(lockf, fcntl.LOCK_UN)
    statuses: dict[str, str] = {}
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        parts = [p.strip() for p in line.strip().strip("|").split("|")]
        if len(parts) < 6 or parts[0] in ("ID", "---") or parts[0].startswith(":---"):
            continue
        rid = parts[0].strip("` ")
        rstatus = parts[4].strip("` ").upper()
        if rid:
            statuses[rid] = rstatus
    return statuses


def _pid_is_live(pid: int) -> bool:
    """Return True if pid > 1 is alive and not a zombie."""
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    try:
        proc = subprocess.run(
            ["ps", "-o", "stat=", "-p", str(pid)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
            check=False,
        )
        if proc.returncode != 0:
            return False
        stat = proc.stdout.strip().upper()
        if not stat or stat.startswith("Z"):
            return False
    except Exception:
        pass
    return True


def _dedup_preserve_order(items: list[str], exclude: set[str] | None = None) -> list[str]:
    excluded = exclude or set()
    seen: set[str] = set()
    out: list[str] = []
    for raw in items:
        item = (raw or "").strip("` ")
        if not item or item in excluded or item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def _registry_paths(board_path: pathlib.Path | str) -> tuple[pathlib.Path, pathlib.Path]:
    board_dir = pathlib.Path(board_path).parent
    return board_dir / ".supersede_registry.json", board_dir / ".supersede_registry.lock"


def _read_registry_unlocked(reg_path: pathlib.Path) -> dict:
    if not reg_path.is_file():
        return {}
    try:
        raw = reg_path.read_text(encoding="utf-8").strip()
        if not raw:
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_registry_unlocked(reg_path: pathlib.Path, data: dict) -> None:
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    tmp = reg_path.with_name(f".{reg_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, reg_path)
    finally:
        tmp.unlink(missing_ok=True)


def _record_superseded_id(entry: dict, old_id: str, new_id: str) -> None:
    sup = entry.get("superseded_ids")
    if not isinstance(sup, dict):
        sup = {}
    if old_id in sup:
        del sup[old_id]
    sup[old_id] = new_id
    while len(sup) > SUPERSEDE_HISTORY_LIMIT:
        oldest_key = next(iter(sup))
        del sup[oldest_key]
    entry["superseded_ids"] = sup


def _is_job_superseded(board_path: pathlib.Path | str, supersede_key: str, job_id: str) -> bool:
    board_path = pathlib.Path(board_path)
    if supersede_key:
        reg_path, lock_path = _registry_paths(board_path)
        if reg_path.is_file():
            try:
                board_path.parent.mkdir(parents=True, exist_ok=True)
                with open(lock_path, "w", encoding="utf-8") as lockf:
                    fcntl.flock(lockf, fcntl.LOCK_SH)
                    try:
                        data = _read_registry_unlocked(reg_path)
                    finally:
                        fcntl.flock(lockf, fcntl.LOCK_UN)
                entry = data.get(supersede_key)
                if isinstance(entry, dict):
                    sup = entry.get("superseded_ids")
                    if isinstance(sup, dict) and job_id in sup:
                        return True
            except OSError:
                pass
    statuses = read_board_statuses(board_path)
    return statuses.get(job_id, "").startswith("SUPERSEDED")


def _append_board_archived(board_path: pathlib.Path | str, job_id: str, renderer_path: str = "") -> None:
    board_path = pathlib.Path(board_path)
    renderer = find_renderer(board_path, renderer_path, include_local=False) or find_renderer(
        board_path, renderer_path, include_local=True
    )
    if renderer is not None:
        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    str(renderer),
                    "--board",
                    str(board_path),
                    "--archive-id",
                    job_id,
                    "--archive-only",
                ],
                timeout=10,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if proc.returncode == 0:
                return
        except Exception:
            pass
    archive_path = board_path.parent / "board_archived.json"
    lock_path = archive_path.with_name(archive_path.name + ".lock")
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w", encoding="utf-8") as lockf:
        fcntl.flock(lockf, fcntl.LOCK_EX)
        try:
            current_list: list[str] = []
            if archive_path.is_file():
                try:
                    raw = json.loads(archive_path.read_text(encoding="utf-8") or "{}")
                    items = raw.get("archived", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
                    seen: set[str] = set()
                    for x in items:
                        s = str(x).strip()
                        if s and s not in seen:
                            seen.add(s)
                            current_list.append(s)
                except Exception:
                    current_list = []
            if job_id not in current_list:
                current_list.append(job_id)
            payload_text = json.dumps({"archived": current_list}, ensure_ascii=False, indent=2) + "\n"
            tmp = archive_path.with_name(f".{archive_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            try:
                tmp.write_text(payload_text, encoding="utf-8")
                os.replace(tmp, archive_path)
            finally:
                tmp.unlink(missing_ok=True)
        finally:
            fcntl.flock(lockf, fcntl.LOCK_UN)


def _terminate_process_cleanly(pid: int, pgid: int, wait_secs: float = 4.0) -> None:
    """Send SIGTERM (to pgid when distinct from ours, else pid), wait up to wait_secs, then SIGKILL if alive."""
    if pid <= 1 or pid == os.getpid():
        return
    use_pgid = pgid > 1 and pgid != os.getpgrp()
    try:
        if use_pgid:
            os.killpg(pgid, signal.SIGTERM)
        else:
            os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
            use_pgid = False
        except OSError:
            return

    if wait_secs <= 0:
        return
    deadline = time.monotonic() + wait_secs
    while time.monotonic() < deadline:
        if not _pid_is_live(pid):
            return
        time.sleep(0.1)

    try:
        if use_pgid:
            os.killpg(pgid, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _supersede_phase1_register(
    board_path: pathlib.Path | str,
    supersede_key: str,
    job_id: str,
    self_wait: list[str],
    task_desc: str,
    model: str,
    target: str,
) -> tuple[list[str], dict | None]:
    """Phase 1: Register in queued slot (if waiting), superseding any older queued job and merging waits."""
    board_path = pathlib.Path(board_path)
    reg_path, lock_path = _registry_paths(board_path)
    board_path.parent.mkdir(parents=True, exist_ok=True)
    statuses = read_board_statuses(board_path)
    merged_wait = _dedup_preserve_order(self_wait, exclude={job_id})
    superseded_old: dict | None = None

    with open(lock_path, "w", encoding="utf-8") as lockf:
        fcntl.flock(lockf, fcntl.LOCK_EX)
        try:
            data = _read_registry_unlocked(reg_path)
            entry = data.get(supersede_key)
            if not isinstance(entry, dict):
                entry = {"queued": None, "running": None, "superseded_ids": {}}

            old_q = entry.get("queued")
            if isinstance(old_q, dict):
                old_id = str(old_q.get("job_id") or "").strip()
                old_pid = int(old_q.get("pid") or 0)
                old_wait = old_q.get("wait_for_done") or []
                is_board_queued = statuses.get(old_id, "").startswith(("QUEUED", "WAITING", "PENDING", "WAIT"))
                if old_id and old_id != job_id and (_pid_is_live(old_pid) or is_board_queued):
                    merged_wait = _dedup_preserve_order(
                        list(self_wait) + list(old_wait),
                        exclude={old_id, job_id},
                    )
                    _record_superseded_id(entry, old_id, job_id)
                    superseded_old = {
                        "job_id": old_id,
                        "pid": old_pid,
                        "pgid": int(old_q.get("pgid") or 0),
                        "task_desc": str(old_q.get("task_desc") or ""),
                        "model": str(old_q.get("model") or ""),
                        "target": str(old_q.get("target") or ""),
                    }
                    entry["queued"] = None
                elif old_id != job_id:
                    entry["queued"] = None

            if merged_wait:
                entry["queued"] = {
                    "job_id": job_id,
                    "pid": os.getpid(),
                    "pgid": os.getpgrp(),
                    "wait_for_done": merged_wait,
                    "registered_at": time.time(),
                    "task_desc": task_desc,
                    "model": model,
                    "target": target,
                }
            else:
                entry["queued"] = None

            data[supersede_key] = entry
            _write_registry_unlocked(reg_path, data)
        finally:
            fcntl.flock(lockf, fcntl.LOCK_UN)

    return merged_wait, superseded_old


def _supersede_phase2_enter_running(
    board_path: pathlib.Path | str,
    supersede_key: str,
    job_id: str,
    task_desc: str,
    model: str,
    target: str,
) -> tuple[bool, dict | None]:
    """Phase 2: Enter running slot; return (is_superseded, old_running_to_evict)."""
    board_path = pathlib.Path(board_path)
    reg_path, lock_path = _registry_paths(board_path)
    board_path.parent.mkdir(parents=True, exist_ok=True)
    evict_old: dict | None = None

    with open(lock_path, "w", encoding="utf-8") as lockf:
        fcntl.flock(lockf, fcntl.LOCK_EX)
        try:
            data = _read_registry_unlocked(reg_path)
            entry = data.get(supersede_key)
            if not isinstance(entry, dict):
                entry = {"queued": None, "running": None, "superseded_ids": {}}

            sup = entry.get("superseded_ids")
            if isinstance(sup, dict) and job_id in sup:
                return True, None

            cur_q = entry.get("queued")
            if isinstance(cur_q, dict) and str(cur_q.get("job_id") or "").strip() == job_id:
                entry["queued"] = None

            old_run = entry.get("running")
            if isinstance(old_run, dict):
                old_id = str(old_run.get("job_id") or "").strip()
                old_pid = int(old_run.get("pid") or 0)
                old_pgid = int(old_run.get("pgid") or 0)
                if old_id and old_id != job_id and _pid_is_live(old_pid):
                    _record_superseded_id(entry, old_id, job_id)
                    evict_old = {
                        "job_id": old_id,
                        "pid": old_pid,
                        "pgid": old_pgid,
                        "task_desc": str(old_run.get("task_desc") or ""),
                        "model": str(old_run.get("model") or ""),
                        "target": str(old_run.get("target") or ""),
                    }

            entry["running"] = {
                "job_id": job_id,
                "pid": os.getpid(),
                "pgid": os.getpgrp(),
                "started_at": time.time(),
                "task_desc": task_desc,
                "model": model,
                "target": target,
            }
            data[supersede_key] = entry
            _write_registry_unlocked(reg_path, data)
        finally:
            fcntl.flock(lockf, fcntl.LOCK_UN)

    return False, evict_old


def _release_supersede_slots(board_path: pathlib.Path | str, supersede_key: str, job_id: str) -> None:
    if not supersede_key:
        return
    board_path = pathlib.Path(board_path)
    reg_path, lock_path = _registry_paths(board_path)
    if not reg_path.is_file():
        return
    try:
        with open(lock_path, "w", encoding="utf-8") as lockf:
            fcntl.flock(lockf, fcntl.LOCK_EX)
            try:
                data = _read_registry_unlocked(reg_path)
                entry = data.get(supersede_key)
                if not isinstance(entry, dict):
                    return
                changed = False
                for slot_name in ("queued", "running"):
                    slot = entry.get(slot_name)
                    if isinstance(slot, dict) and str(slot.get("job_id") or "").strip() == job_id:
                        entry[slot_name] = None
                        changed = True
                if changed:
                    data[supersede_key] = entry
                    _write_registry_unlocked(reg_path, data)
            finally:
                fcntl.flock(lockf, fcntl.LOCK_UN)
    except OSError:
        pass


def wait_for_upstream_done(
    board_path: pathlib.Path | str,
    wait_ids: list[str],
    poll_timeout: int,
    fail_on_upstream_blocked: bool,
    board_sync,
    job_id: str = "",
    supersede_key: str = "",
) -> tuple[bool, str]:
    """Wait at 0.0% CPU (kqueue on macOS, 2s poll fallback) until all wait_ids reach DONE or SUPERSEDED."""
    board_path = pathlib.Path(board_path)
    deps_label = " + ".join(wait_ids)
    last_note = f"等待 {deps_label} DONE"
    board_sync("QUEUED", last_note, init_meta=True)

    def evaluate() -> tuple[str, str]:
        statuses = read_board_statuses(board_path)
        if job_id and (
            statuses.get(job_id, "").startswith("SUPERSEDED")
            or (supersede_key and _is_job_superseded(board_path, supersede_key, job_id))
        ):
            return "superseded", ""
        if all(dep in statuses and statuses[dep].startswith(TERMINAL_OK_STATUS_PREFIXES) for dep in wait_ids):
            return "ready", ""
        failed = [
            dep
            for dep in wait_ids
            if statuses.get(dep, "").startswith(("BLOCKED", "FAILED"))
        ]
        if failed:
            failed_label = ", ".join(failed)
            if fail_on_upstream_blocked:
                return "abort_blocked", f"上游 {failed_label} 阻塞/失败，已拦截启动 ({deps_label})"
            return "wait", f"等待 {deps_label} · 等待上游 {failed_label} 修复完成（已拦截提前启动）"
        return "wait", f"等待 {deps_label} DONE"

    def maybe_update_note(desired_note: str) -> None:
        nonlocal last_note
        if desired_note and desired_note != last_note:
            last_note = desired_note
            board_sync("QUEUED", desired_note, init_meta=False)

    start = time.monotonic()
    outcome, note = evaluate()
    if outcome == "superseded":
        raise _SupersededAbort()
    if outcome == "ready":
        return True, ""
    if outcome == "abort_blocked":
        board_sync("BLOCKED_UPSTREAM", note, init_meta=False)
        return False, note
    maybe_update_note(note)

    if hasattr(select, "kqueue"):
        dir_flags = os.O_EVTONLY if hasattr(os, "O_EVTONLY") else os.O_RDONLY
        dir_fd = os.open(str(board_path.parent), dir_flags)
        kq = select.kqueue()
        file_fd: int | None = None
        file_ino: tuple[int, int] | None = None

        def sync_file_watch() -> None:
            nonlocal file_fd, file_ino
            try:
                st = board_path.stat()
                cur_ino = (st.st_dev, st.st_ino)
            except OSError:
                cur_ino = None
            if cur_ino == file_ino:
                return
            if file_fd is not None:
                try:
                    os.close(file_fd)
                except OSError:
                    pass
                file_fd = None
            file_ino = cur_ino
            if cur_ino is not None:
                try:
                    ffd = os.open(str(board_path), dir_flags)
                    fev = select.kevent(
                        ffd,
                        filter=select.KQ_FILTER_VNODE,
                        flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                        fflags=(
                            select.KQ_NOTE_WRITE
                            | select.KQ_NOTE_RENAME
                            | select.KQ_NOTE_ATTRIB
                            | select.KQ_NOTE_DELETE
                        ),
                    )
                    kq.control([fev], 0, 0)
                    file_fd = ffd
                except OSError:
                    file_ino = None

        try:
            dir_ev = select.kevent(
                dir_fd,
                filter=select.KQ_FILTER_VNODE,
                flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                fflags=select.KQ_NOTE_WRITE | select.KQ_NOTE_RENAME | select.KQ_NOTE_ATTRIB,
            )
            kq.control([dir_ev], 0, 0)
            sync_file_watch()

            outcome, note = evaluate()
            if outcome == "superseded":
                raise _SupersededAbort()
            if outcome == "ready":
                return True, ""
            if outcome == "abort_blocked":
                board_sync("BLOCKED_UPSTREAM", note, init_meta=False)
                return False, note
            maybe_update_note(note)

            while True:
                if poll_timeout > 0:
                    remaining = poll_timeout - (time.monotonic() - start)
                    if remaining <= 0:
                        timeout_note = f"等待上游 {deps_label} DONE 超时 ({poll_timeout}s)"
                        board_sync("BLOCKED_UPSTREAM", timeout_note, init_meta=False)
                        return False, timeout_note
                    slice_sec = min(remaining, 60.0)
                else:
                    slice_sec = 60.0
                try:
                    fired = kq.control(None, 8, slice_sec)
                except OSError as exc:
                    if exc.errno == errno.EINTR:
                        continue
                    raise
                if fired:
                    time.sleep(0.15)
                    sync_file_watch()
                outcome, note = evaluate()
                if outcome == "superseded":
                    raise _SupersededAbort()
                if outcome == "ready":
                    return True, ""
                if outcome == "abort_blocked":
                    board_sync("BLOCKED_UPSTREAM", note, init_meta=False)
                    return False, note
                maybe_update_note(note)
        finally:
            if file_fd is not None:
                try:
                    os.close(file_fd)
                except OSError:
                    pass
            kq.close()
            os.close(dir_fd)
    else:
        while True:
            if poll_timeout > 0:
                remaining = poll_timeout - (time.monotonic() - start)
                if remaining <= 0:
                    timeout_note = f"等待上游 {deps_label} DONE 超时 ({poll_timeout}s)"
                    board_sync("BLOCKED_UPSTREAM", timeout_note, init_meta=False)
                    return False, timeout_note
                sleep_sec = min(2.0, remaining)
            else:
                sleep_sec = 2.0
            time.sleep(sleep_sec)
            outcome, note = evaluate()
            if outcome == "superseded":
                raise _SupersededAbort()
            if outcome == "ready":
                return True, ""
            if outcome == "abort_blocked":
                board_sync("BLOCKED_UPSTREAM", note, init_meta=False)
                return False, note
            maybe_update_note(note)


def run_agy(
    cwd: pathlib.Path,
    model: str,
    effort: str,
    prompt: str,
    out_json: pathlib.Path,
    err_log: pathlib.Path,
    timeout: int,
    add_dirs: list[str],
    resume_id: str = "",
) -> tuple[int, str, str, str]:
    cmd = [
        "agy",
        "--mode",
        "auto",
        "--dangerously-skip-permissions",
        "--model",
        model,
        "--output-format",
        "json",
        "--print-timeout",
        f"{timeout}s",
    ]
    if effort:
        cmd.extend(["--effort", effort])
    for d in add_dirs:
        cmd.extend(["--add-dir", d])
    if resume_id:
        cmd.extend(["-r", resume_id])
    cmd.extend(["-p", prompt])

    rc, stdout, stderr, timed_out = run_process_group(cmd, cwd, timeout + 45)
    out_json.write_text(stdout, encoding="utf-8")
    if timed_out:
        err_log.write_text(f"hard_timeout\n{stderr}" if stderr else "hard_timeout\n", encoding="utf-8")
    else:
        err_log.write_text(stderr, encoding="utf-8")

    conv_id = resume_id
    finished_reason = ""
    response = ""
    try:
        data = json.loads(out_json.read_text(encoding="utf-8"))
        conv_id = data.get("conversation_id") or conv_id
        finished_reason = data.get("finished_reason") or ""
        response = data.get("response") or ""
        if data.get("status") == "ERROR" and rc == 0:
            rc = 3 if finished_reason == "print_timeout" else 1
    except Exception:
        pass
    return rc, conv_id, finished_reason, response


def resolve_git_common_dir(cwd: pathlib.Path) -> str | None:
    """Return resolved git common-dir when it lives outside cwd (e.g. a git worktree)."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--git-common-dir"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
    except Exception:
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    raw = pathlib.Path(proc.stdout.strip())
    common = (cwd / raw).resolve() if not raw.is_absolute() else raw.resolve()
    cwd_resolved = cwd.resolve()
    try:
        common.relative_to(cwd_resolved)
        return None
    except ValueError:
        return str(common) if common.exists() else None


def build_codex_add_dirs(cwd: pathlib.Path, add_dirs: list[str] | None = None) -> list[str]:
    """Build deduplicated --add-dir list, auto-including external git-common-dir for worktrees."""
    resolved_seen: set[str] = set()
    result: list[str] = []
    for d in add_dirs or []:
        if not d:
            continue
        result.append(d)
        try:
            resolved_seen.add(str(pathlib.Path(d).expanduser().resolve()))
        except OSError:
            resolved_seen.add(d)
    common_dir = resolve_git_common_dir(cwd)
    if common_dir and common_dir not in resolved_seen:
        result.append(common_dir)
    return result


def run_codex_worker(
    cwd: pathlib.Path,
    model: str,
    effort: str,
    prompt: str,
    out_md: pathlib.Path,
    log_file: pathlib.Path,
    timeout: int,
    resume_id: str = "",
    add_dirs: list[str] | None = None,
) -> tuple[int, str, str, str]:
    extra_dirs: list[str] = []
    for d in build_codex_add_dirs(cwd, add_dirs):
        extra_dirs.extend(["--add-dir", d])

    if resume_id:
        cmd = [
            "codex",
            "exec",
            "--sandbox",
            "workspace-write",
            *extra_dirs,
            "resume",
            "--disable",
            "apps",
            "--disable",
            "plugins",
            "--disable",
            "hooks",
            "-c",
            'sandbox_mode="workspace-write"',
            "-c",
            'approval_policy="never"',
            "-c",
            f'model="{model}"',
            "-c",
            f'model_reasoning_effort="{effort or "high"}"',
            "-o",
            str(out_md),
            resume_id,
            prompt,
        ]
    else:
        cmd = [
            "codex",
            "exec",
            "--sandbox",
            "workspace-write",
            "--disable",
            "apps",
            "--disable",
            "plugins",
            "--disable",
            "hooks",
            "-C",
            str(cwd),
            *extra_dirs,
            "-c",
            'approval_policy="never"',
            "-c",
            f'model="{model}"',
            "-c",
            f'model_reasoning_effort="{effort or "high"}"',
            "-o",
            str(out_md),
            prompt,
        ]

    rc, stdout, stderr, _timed_out = run_process_group(cmd, cwd, timeout)
    combined = f"{stdout}\n{stderr}"
    log_file.write_text(combined, encoding="utf-8")

    sess_id = resume_id
    m = re.search(r"session id:\s*([0-9a-fA-F-]+)", combined, re.IGNORECASE)
    if m:
        sess_id = m.group(1)
    response = out_md.read_text(encoding="utf-8") if out_md.exists() else ""
    reason = "print_timeout" if rc == 124 else ""
    return rc, sess_id, reason, response


def run_opencode_worker(
    cwd: pathlib.Path,
    model: str,
    prompt: str,
    out_md: pathlib.Path,
    log_file: pathlib.Path,
    timeout: int,
    resume_id: str = "",
) -> tuple[int, str, str, str]:
    cmd = ["opencode", "run", "--auto", "-m", model]
    if resume_id:
        cmd.extend(["-s", resume_id])
    cmd.extend(["--", prompt])
    rc, stdout, stderr, timed_out = run_process_group(cmd, cwd, timeout)
    out_md.write_text(stdout, encoding="utf-8")
    prefix = "TIMEOUT\n" if timed_out else ""
    log_file.write_text(f"{prefix}{stdout}\n{stderr}", encoding="utf-8")
    reason = "print_timeout" if rc == 124 else ""
    return rc, resume_id, reason, out_md.read_text(encoding="utf-8") if out_md.exists() else ""


def run_claude_worker(
    cwd: pathlib.Path,
    model: str,
    prompt: str,
    out_json: pathlib.Path,
    err_log: pathlib.Path,
    timeout: int,
    add_dirs: list[str],
    resume_id: str = "",
) -> tuple[int, str, str, str]:
    cmd = [
        "claude",
        "-p",
        prompt,
        "--output-format",
        "json",
        "--dangerously-skip-permissions",
    ]
    if model:
        cmd.extend(["--model", model])
    for d in add_dirs:
        cmd.extend(["--add-dir", d])
    if resume_id:
        cmd.extend(["--resume", resume_id])

    rc, stdout, stderr, timed_out = run_process_group(cmd, cwd, timeout)
    out_json.write_text(stdout, encoding="utf-8")
    err_log.write_text(f"hard_timeout\n{stderr}" if timed_out else stderr, encoding="utf-8")

    sess_id = resume_id
    response = ""
    try:
        data = json.loads(stdout)
        if isinstance(data, dict):
            sess_id = data.get("session_id") or sess_id
            response = data.get("result") or ""
    except Exception:
        pass
    reason = "print_timeout" if timed_out else ""
    return rc, sess_id, reason, response


FALLBACK_DEFAULT_MODELS = {
    "codex": "gpt-5.4",
    "claude": "claude-sonnet-4-6",
    "agy": "gemini-2.5-pro",
    "opencode": "opencode/deepseek-reasoner",
}


def resolve_fallback_config(args) -> tuple[str, str, str]:
    """Resolve (fallback_engine, fallback_model, fallback_effort) for opt-in cross-model rescue."""
    if getattr(args, "no_fallback", False) or getattr(args, "max_rescue_attempts", 1) <= 0:
        return "", "", ""
    fb_engine = (getattr(args, "fallback_engine", "") or "").strip()
    if not fb_engine or fb_engine == args.engine:
        return "", "", ""
    fb_model = (
        (getattr(args, "fallback_model", "") or "").strip()
        or os.environ.get("COSMOS_FALLBACK_MODEL", "").strip()
        or FALLBACK_DEFAULT_MODELS.get(fb_engine, "")
    )
    fb_effort = (getattr(args, "fallback_effort", "") or "high").strip()
    return fb_engine, fb_model, fb_effort


def tail_text(text: str, max_lines: int = 80) -> str:
    lines = [ln for ln in (text or "").splitlines()]
    return "\n".join(lines[-max_lines:])


def collect_git_context(cwd: pathlib.Path) -> str:
    """Safely capture `git status --short` and `git diff --stat` when cwd is inside a git repo."""
    parts: list[str] = []
    for label, git_args in (
        ("git status --short", ["git", "-C", str(cwd), "status", "--short"]),
        ("git diff --stat", ["git", "-C", str(cwd), "diff", "--stat"]),
    ):
        try:
            proc = subprocess.run(
                git_args,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                parts.append(f"### {label}\n```\n{tail_text(proc.stdout.strip(), 50)}\n```")
        except Exception:
            continue
    return "\n\n".join(parts)


def count_dirty_files(cwd: pathlib.Path) -> int:
    """Return count of modified/untracked files in cwd when inside a git worktree."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd), "status", "--porcelain"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
    except Exception:
        return 0
    if proc.returncode != 0:
        return 0
    return sum(1 for ln in proc.stdout.splitlines() if ln.strip())


def _git_path(cwd: pathlib.Path, rel: str) -> pathlib.Path | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--git-path", rel],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
    except Exception:
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    p = pathlib.Path(proc.stdout.strip())
    return p if p.is_absolute() else (cwd / p)


def adopt_rescue_git_state(
    cwd: pathlib.Path,
    out_dir: pathlib.Path,
    job_id: str,
    fallback_model: str,
    rescue_start_ts: float,
    is_post_stage: bool,
    auto_commit_rescue: bool = True,
) -> tuple[bool, str]:
    """Adopt a rescue bundle or host-commit uncommitted rescue edits outside sandbox."""
    bundle_path = out_dir / f"{job_id}_rescue.bundle"
    if bundle_path.is_file():
        try:
            bundle_mtime = bundle_path.stat().st_mtime
        except OSError:
            bundle_mtime = -1.0
        if bundle_mtime >= rescue_start_ts:
            fetch_proc = subprocess.run(
                ["git", "-C", str(cwd), "fetch", str(bundle_path), "HEAD"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=30,
                check=False,
            )
            if fetch_proc.returncode == 0:
                reset_proc = subprocess.run(
                    ["git", "-C", str(cwd), "reset", "--hard", "FETCH_HEAD"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=30,
                    check=False,
                )
                if reset_proc.returncode == 0:
                    msg = f"[host-adopt] Applied rescue bundle {bundle_path}"
                    print(msg, flush=True)
                    return True, msg
                err = (reset_proc.stderr or reset_proc.stdout).strip()
                msg = f"[host-adopt] Failed resetting to rescue bundle {bundle_path}: {err}"
                print(msg, file=sys.stderr, flush=True)
                return False, msg
            err = (fetch_proc.stderr or fetch_proc.stdout).strip()
            msg = f"[host-adopt] Failed fetching rescue bundle {bundle_path}: {err}"
            print(msg, file=sys.stderr, flush=True)

    if not auto_commit_rescue:
        return False, ""

    try:
        wt_proc = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--is-inside-work-tree"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
    except Exception:
        return False, ""
    if wt_proc.returncode != 0 or wt_proc.stdout.strip() != "true":
        return False, ""

    for marker in ("rebase-merge", "rebase-apply", "MERGE_HEAD"):
        mpath = _git_path(cwd, marker)
        if mpath is not None and mpath.exists():
            return False, f"skipped host commit: {marker} in progress"

    status_proc = subprocess.run(
        ["git", "-C", str(cwd), "status", "--porcelain"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=10,
        check=False,
    )
    if status_proc.returncode != 0:
        return False, ""
    status_lines = [ln for ln in status_proc.stdout.splitlines() if ln.strip()]
    if not status_lines:
        return False, ""

    has_tracked_changes = any(not ln.startswith("?? ") for ln in status_lines)
    if not (is_post_stage or has_tracked_changes):
        return False, ""

    nm_link = cwd / "node_modules"
    if nm_link.is_symlink():
        nm_link.unlink()

    add_proc = subprocess.run(
        ["git", "-C", str(cwd), "add", "-A"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=20,
        check=False,
    )
    if add_proc.returncode != 0:
        err = (add_proc.stderr or add_proc.stdout).strip()
        msg = f"[host-adopt] git add -A failed: {err}"
        print(msg, file=sys.stderr, flush=True)
        return False, msg

    diff_proc = subprocess.run(
        ["git", "-C", str(cwd), "diff", "--cached", "--quiet"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=10,
        check=False,
    )
    if diff_proc.returncode == 0:
        return False, ""

    commit_msg = f"chore: apply rescue fixes for {job_id} (host commit)\n\nModel: {fallback_model or 'rescue'}"
    commit_proc = subprocess.run(
        ["git", "-C", str(cwd), "commit", "-m", commit_msg],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=30,
        check=False,
    )
    if commit_proc.returncode == 0:
        msg = f"[host-adopt] Host-committed rescue changes for {job_id} ({fallback_model})"
        print(msg, flush=True)
        return True, msg
    err = (commit_proc.stderr or commit_proc.stdout).strip()
    msg = f"[host-adopt] Host commit failed for {job_id}: {err}"
    print(msg, file=sys.stderr, flush=True)
    return False, msg


def build_rescue_prompt(
    original_brief: str,
    stage: str,
    failure_tail: str,
    git_context: str,
    primary_engine: str,
    primary_model: str,
    rescue_bundle_path: pathlib.Path | str = "",
) -> str:
    if stage == "post_cmd_failed":
        stage_instructions = (
            "The primary worker finished and passed initial checks, but `--post-cmd` (e.g. merge/rebase/build) failed. "
            "Inspect the `post.log` failure tail and workspace git state below, fix the merge/rebase conflict or build error "
            "reported in `post.log` inside the worktree without running `git push` (do not run `git commit` either unless "
            "explicitly required to complete an in-progress merge/rebase), and return a concise summary."
        )
    elif stage == "expect_file_missing":
        stage_instructions = (
            "The primary worker exited 0, but one or more required `--expect-file` output artifacts are missing or empty. "
            "Inspect the workspace/logs and failure details below, write every missing expected artifact file to its exact path "
            "(double-check every UUID/directory character; do not run `git push`), and return a concise summary."
        )
    else:
        stage_instructions = (
            "Inspect what the previous model already modified or left behind in the workspace, diagnose and fix the root cause "
            "cleanly, and satisfy all brief requirements below (do not commit or push unless explicitly instructed by the brief)."
        )
    bundle_target = str(rescue_bundle_path) if rescue_bundle_path else "<out_dir>/<job_id>_rescue.bundle"
    sandbox_guidance = (
        f"If sandbox rules (e.g. Codex Seatbelt) block `.git` writes inside a worktree, simply leave verified "
        f"file edits in the working tree (or write a git bundle to `{bundle_target}`).\n"
        "The host dispatcher will automatically commit or apply your edits before retrying verification or merge."
    )
    sections = [
        "# Cross-Model Rescue Assignment",
        (
            f"The primary worker (`{primary_engine}` / `{primary_model}`) failed at stage **`{stage}`** "
            "and escalated this task to you for forensic rescue."
        ),
        stage_instructions,
        sandbox_guidance,
        "## Failure Log Tail (Last 80 Lines)",
        f"```\n{tail_text(failure_tail, 80) or '(no error output captured)'}\n```",
    ]
    if git_context:
        sections.append("## Workspace Git State\n" + git_context)
    sections.append("## Original Task Brief\n" + original_brief)
    return "\n\n".join(sections)


def build_chief_triage_prompt(
    original_brief: str,
    failure_phase: str,
    failure_tail: str,
    rescue_history: list[dict[str, str]],
    git_context: str,
    primary_engine: str,
    primary_model: str,
    rescue_bundle_path: pathlib.Path | str = "",
    tier_label: str = "Tier-3 Chief-of-Staff Auto-Triage",
) -> str:
    bundle_target = str(rescue_bundle_path) if rescue_bundle_path else "<out_dir>/<job_id>_rescue.bundle"
    if rescue_history:
        hist_blocks: list[str] = []
        for idx, item in enumerate(rescue_history, 1):
            hist_blocks.append(
                f"### Attempt {idx}: `{item.get('round', '')}` ({item.get('engine_model', '')}) -> {item.get('outcome', '')}\n"
                f"```\n{tail_text(item.get('tail', ''), 40) or '(no output captured)'}\n```"
            )
        rescue_section = "\n\n".join(hist_blocks)
    else:
        rescue_section = "(no prior cross-model rescue attempts ran)"

    git_section = (
        git_context
        if git_context
        else "### git status --short / git diff --stat\n```\n(clean working tree or non-git directory)\n```"
    )
    sections = [
        f"# {tier_label}",
        (
            "You are the automated Chief-of-Staff Triage Engineer. Do NOT patch only the first error line—"
            "inspect all sibling files in the same target/module to eliminate the entire class of error in ONE sweep, "
            "verify cleanly, and leave changes ready for host commit + retry."
        ),
        (
            f"Primary worker (`{primary_engine}` / `{primary_model}`) and prior rescue attempts exhausted at failure phase: "
            f"**`{failure_phase}`**.\n"
            f"Do NOT run `git push` (and if sandbox blocks `.git` writes, leave verified edits in the working tree or write "
            f"a git bundle to `{bundle_target}`; the host dispatcher will auto-commit/adopt and retry verification + post-cmd)."
        ),
        f"## Failing Phase (`{failure_phase}`) — Last 80 Lines\n```\n{tail_text(failure_tail, 80) or '(no error output captured)'}\n```",
        "## Prior Cross-Model Rescue Attempt(s) (Do NOT Repeat Partial 1-File Fixes)\n" + rescue_section,
        "## Current Workspace Git State (`git status --short` & `git diff --stat`)\n" + git_section,
        "## Original Task Brief\n" + original_brief,
    ]
    return "\n\n".join(sections)


def run_single_engine_turn(
    engine: str,
    model: str,
    effort: str,
    cwd: pathlib.Path,
    prompt: str,
    out_dir: pathlib.Path,
    job_id: str,
    suffix: str,
    timeout: int,
    add_dirs: list[str],
    resume_id: str = "",
) -> tuple[int, str, str, str, pathlib.Path]:
    if engine == "agy":
        err_log = out_dir / f"{job_id}_{suffix}.err.log"
        rc, sid, reason, resp = run_agy(
            cwd=cwd,
            model=model,
            effort=effort,
            prompt=prompt,
            out_json=out_dir / f"{job_id}_{suffix}.json",
            err_log=err_log,
            timeout=timeout,
            add_dirs=add_dirs,
            resume_id=resume_id,
        )
        return rc, sid, reason, resp, err_log
    if engine == "codex":
        log_file = out_dir / f"{job_id}_{suffix}.log"
        rc, sid, reason, resp = run_codex_worker(
            cwd=cwd,
            model=model,
            effort=effort or "high",
            prompt=prompt,
            out_md=out_dir / f"{job_id}_{suffix}.md",
            log_file=log_file,
            timeout=timeout,
            resume_id=resume_id,
            add_dirs=add_dirs,
        )
        return rc, sid, reason, resp, log_file
    if engine == "claude":
        err_log = out_dir / f"{job_id}_{suffix}.err.log"
        rc, sid, reason, resp = run_claude_worker(
            cwd=cwd,
            model=model,
            prompt=prompt,
            out_json=out_dir / f"{job_id}_{suffix}.json",
            err_log=err_log,
            timeout=timeout,
            add_dirs=add_dirs,
            resume_id=resume_id,
        )
        return rc, sid, reason, resp, err_log
    log_file = out_dir / f"{job_id}_{suffix}.log"
    rc, sid, reason, resp = run_opencode_worker(
        cwd=cwd,
        model=model,
        prompt=prompt,
        out_md=out_dir / f"{job_id}_{suffix}.md",
        log_file=log_file,
        timeout=timeout,
        resume_id=resume_id,
    )
    return rc, sid, reason, resp, log_file


def run_worker_with_timeout_resume(args, prompt: str, tag: str, session_id: str) -> tuple[int, str, str, str, str]:
    out_dir = pathlib.Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cwd = pathlib.Path(args.cwd)
    board = pathlib.Path(args.board)
    curr_prompt = prompt
    curr_sid = session_id
    last_reason = ""
    last_log_tail = ""

    for attempt in range(args.max_timeout_resumes + 1):
        suffix = f"{tag}_t{attempt}"
        rc, curr_sid, reason, resp, log_path = run_single_engine_turn(
            engine=args.engine,
            model=args.model,
            effort=args.effort or "",
            cwd=cwd,
            prompt=curr_prompt,
            out_dir=out_dir,
            job_id=args.job_id,
            suffix=suffix,
            timeout=args.timeout,
            add_dirs=args.add_dir,
            resume_id=curr_sid,
        )
        last_reason = reason
        try:
            raw_err = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
        except OSError:
            raw_err = ""
        last_log_tail = tail_text(f"{raw_err}\n{resp}".strip(), 80)

        if rc == 0:
            return 0, curr_sid, resp, reason, last_log_tail
        is_timeout = rc in (3, 124) or reason == "print_timeout"
        if is_timeout and curr_sid and attempt < args.max_timeout_resumes:
            update_board(
                board,
                args.job_id,
                f"TIMEOUT_RESUME({attempt + 1}/{args.max_timeout_resumes})",
                f"Auto-resuming {curr_sid[:8]} after timeout in {tag}",
                html_path=args.html,
                repos=args.repo,
                renderer_path=args.renderer,
            )
            curr_prompt = (
                "Your previous turn timed out while working. Continue right where you left off "
                "using your warm context, finish all remaining edits cleanly, and return a concise summary."
            )
            continue
        return rc, curr_sid, resp, reason, last_log_tail
    return 1, curr_sid, "", last_reason, last_log_tail


def run_shell(cmd: str, cwd: pathlib.Path, log_file: pathlib.Path, timeout: int = 600) -> tuple[int, str]:
    rc, stdout, stderr, timed_out = run_process_group(["bash", "-lc", cmd], cwd, timeout)
    prefix = "TIMEOUT\n" if timed_out else ""
    out = f"{prefix}{stdout}\n{stderr}"
    log_file.write_text(out, encoding="utf-8")
    return rc, out


def _find_sibling_uuid_twin(expected_path: pathlib.Path | str, job_start_ts: float) -> pathlib.Path | None:
    """Locate a unique recent sibling artifact when a worker mis-typed a parent session UUID."""
    expected_path = pathlib.Path(expected_path)
    if len(expected_path.parts) < 4:
        return None
    subdir_name = expected_path.parent.name
    grand_root = expected_path.parent.parent.parent
    if not subdir_name or grand_root == expected_path.parent.parent or not grand_root.is_dir():
        return None

    exp_resolved = expected_path.resolve(strict=False)
    cutoff = job_start_ts - 5.0
    matches: list[pathlib.Path] = []
    for cand in grand_root.glob(f"*/{subdir_name}/{expected_path.name}"):
        try:
            if cand.resolve(strict=False) == exp_resolved:
                continue
            if not cand.is_file():
                continue
            st = cand.stat()
        except OSError:
            continue
        if st.st_size > 0 and st.st_mtime >= cutoff:
            matches.append(cand)
    return matches[0] if len(matches) == 1 else None


def verify_or_recover_expected_files(
    expected_paths: list[pathlib.Path | str],
    job_start_ts: float,
) -> tuple[list[pathlib.Path], list[str]]:
    """Return (missing_paths, recovery_logs), copying unique recent sibling UUID-typo twins atomically."""
    missing: list[pathlib.Path] = []
    recovered: list[str] = []
    for raw_exp in expected_paths:
        exp = pathlib.Path(raw_exp)
        try:
            if exp.is_file() and exp.stat().st_size > 0:
                continue
        except OSError:
            pass
        twin = _find_sibling_uuid_twin(exp, job_start_ts)
        if twin is not None:
            exp.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = exp.parent / f".{exp.name}.{os.getpid()}.tmp"
            shutil.copy2(twin, tmp_path)
            os.replace(tmp_path, exp)
            msg = f"[expect-file] Recovered UUID-typo artifact from {twin} -> {exp}"
            print(msg, flush=True)
            recovered.append(msg)
        else:
            missing.append(exp)
    return missing, recovered


def parse_review_verdict(content: str) -> str:
    m = re.search(r"VERDICT:\s*(PASS WITH NITS|PASS|BLOCKED)", content, re.IGNORECASE)
    if m:
        return m.group(1).upper()
    return "BLOCKED" if ("## P0" in content or "## P1" in content) else "PASS WITH NITS"


def run_codex_review(
    cwd: pathlib.Path,
    out_md: pathlib.Path,
    log_file: pathlib.Path,
    model: str = "gpt-5.4",
) -> tuple[str, str]:
    if out_md.exists():
        out_md.unlink()
    prompt = (
        "You are an independent read-only reviewer auditing `git diff HEAD` (or uncommitted + branch diff vs origin/main) "
        f"in {cwd}. Inspect all changed files and surrounding code. Report ONLY verified real bugs, regressions, "
        "concurrency bugs, or missing requirements grouped as P0 (blocker), P1 (should fix), P2 (nit) with exact file:line. "
        "End your report with a standalone final line: VERDICT: PASS, VERDICT: PASS WITH NITS, or VERDICT: BLOCKED."
    )
    cmd = [
        "codex",
        "exec",
        "--sandbox",
        "read-only",
        "--disable",
        "apps",
        "--disable",
        "plugins",
        "--disable",
        "hooks",
        "--ephemeral",
        "-C",
        str(cwd),
        "-c",
        f'model="{model}"',
        "-c",
        'model_reasoning_effort="high"',
        "-o",
        str(out_md),
        prompt,
    ]
    rc, stdout, stderr, timed_out = run_process_group(cmd, cwd, 420)
    if timed_out:
        log_file.write_text(f"TIMEOUT\n{stdout}\n{stderr}", encoding="utf-8")
        return "ERROR", "Codex review timed out"
    log_file.write_text(f"{stdout}\n{stderr}", encoding="utf-8")

    log_text = log_file.read_text(encoding="utf-8") if log_file.exists() else ""
    content = out_md.read_text(encoding="utf-8") if out_md.exists() else ""
    if rc != 0 and not content.strip():
        if QUOTA_LIMIT_RE.search(log_text):
            return "SKIPPED", "Reviewer hit usage limit; skipping review"
        return "ERROR", f"Codex review failed (rc={rc})"
    return parse_review_verdict(content), content


def run_deepseek_review(
    cwd: pathlib.Path,
    out_md: pathlib.Path,
    log_file: pathlib.Path,
    model: str = "opencode/deepseek-reasoner",
) -> tuple[str, str]:
    """Read-only diff review via OpenCode; skips cleanly on quota limit."""
    if out_md.exists():
        out_md.unlink()
    prompt = (
        "You are an independent strictly READ-ONLY code reviewer auditing `git diff HEAD` (and uncommitted changes) "
        f"in {cwd}. Do NOT edit any files. Inspect changed files and surrounding code carefully. "
        "Report ONLY verified real bugs, crashes, concurrency races, or missing requirements grouped as "
        "P0 (blocker), P1 (should fix), P2 (nit) with exact file:line. "
        "End your report with a standalone final line: VERDICT: PASS, VERDICT: PASS WITH NITS, or VERDICT: BLOCKED."
    )
    cmd = ["opencode", "run", "-m", model, "--", prompt]
    rc, stdout, stderr, timed_out = run_process_group(cmd, cwd, 420)
    if timed_out:
        log_file.write_text(f"TIMEOUT\n{stdout}\n{stderr}", encoding="utf-8")
        return "ERROR", "OpenCode review timed out"
    log_file.write_text(f"{stdout}\n{stderr}", encoding="utf-8")
    if stdout.strip():
        out_md.write_text(stdout, encoding="utf-8")

    log_text = log_file.read_text(encoding="utf-8") if log_file.exists() else ""
    content = out_md.read_text(encoding="utf-8") if out_md.exists() else ""
    if rc != 0 and not content.strip():
        if QUOTA_LIMIT_RE.search(log_text):
            return "SKIPPED", "Reviewer hit usage limit; skipping review"
        return "ERROR", f"OpenCode review failed (rc={rc})"
    if QUOTA_LIMIT_RE.search(content) and "VERDICT:" not in content.upper():
        return "SKIPPED", "Reviewer hit usage limit; skipping review"
    return parse_review_verdict(content), content


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Self-healing, zero-wakeup CLI worker orchestrator with BOARD.md + board.html updates."
    )
    ap.add_argument("--job-id", required=True, help="Worker ID shown in BOARD.md (e.g. W1)")
    ap.add_argument("--task-desc", default="", help="Human-readable task summary for BOARD.md")
    ap.add_argument("--board", required=True, help="Path to BOARD.md")
    ap.add_argument("--html", default="", help="Optional path to board.html passed to render_board.py")
    ap.add_argument("--renderer", default="", help="Optional explicit path to render_board.py")
    ap.add_argument("--repo", action="append", default=[], help="Optional label=path repo spec passed to render_board.py")
    ap.add_argument("--cwd", default="", help="Working directory (worktree or repo) for the worker")
    ap.add_argument(
        "--engine",
        choices=["agy", "codex", "opencode", "claude"],
        default="codex",
        help="CLI worker engine (default: codex)",
    )
    ap.add_argument("--model", default="", help="Model ID for the chosen CLI engine (e.g. gpt-5.4, claude-sonnet-4-6)")
    ap.add_argument("--effort", default="", help="Optional reasoning effort flag")
    ap.add_argument("--brief", default="", help="Path to markdown brief file")
    ap.add_argument("--out-dir", default="", help="Directory for worker logs and JSON outputs")
    ap.add_argument("--resume-id", default="", help="Optional existing conversation/session ID to resume")
    ap.add_argument("--add-dir", action="append", default=[], help="Extra --add-dir passed to agy/codex/claude")
    ap.add_argument("--timeout", type=int, default=580, help="Per-turn timeout in seconds (default: 580)")
    ap.add_argument("--max-timeout-resumes", type=int, default=2, help="Auto-resume attempts on timeout (default: 2)")
    ap.add_argument("--verify-cmd", default="", help="Shell verification command run after worker finishes")
    ap.add_argument("--max-verify-fixes", type=int, default=2, help="Auto-fix rounds on verify failure (default: 2)")
    ap.add_argument(
        "--fallback-engine",
        choices=["", "codex", "agy", "opencode", "claude"],
        default=os.environ.get("COSMOS_FALLBACK_ENGINE", ""),
        help="Optional cross-model rescue CLI engine on failure (or set COSMOS_FALLBACK_ENGINE)",
    )
    ap.add_argument(
        "--fallback-model",
        default="",
        help="Optional rescue model ID (or set COSMOS_FALLBACK_MODEL)",
    )
    ap.add_argument("--fallback-effort", default="high", help="Reasoning effort for rescue worker (default: high)")
    ap.add_argument("--no-fallback", action="store_true", help="Disable cross-model rescue escalation")
    ap.add_argument("--no-rescue-post-cmd", action="store_true", help="Disable automatic cross-model rescue on --post-cmd failure")
    ap.add_argument("--no-auto-commit-rescue", action="store_true", help="Disable host-side auto-commit of uncommitted rescue edits")
    ap.add_argument("--max-rescue-attempts", type=int, default=1, help="Max cross-model rescue attempts (default: 1)")
    ap.add_argument(
        "--max-rescue-timeout-resumes",
        type=int,
        default=1,
        help="Auto-resume attempts when a rescue worker hits per-turn timeout (default: 1)",
    )
    ap.add_argument("--review-codex", action="store_true", help="Enable optional Codex read-only diff review")
    ap.add_argument("--review-deepseek", action="store_true", help="Enable optional OpenCode read-only diff review")
    ap.add_argument("--review-model", default="", help="Model override for optional diff reviewer")
    ap.add_argument("--max-review-fixes", type=int, default=2, help="Auto-fix rounds on review BLOCKED (default: 2)")
    ap.add_argument("--post-cmd", default="", help="Shell command executed after verification (e.g. commit/merge/preview)")
    ap.add_argument(
        "--post-timeout",
        type=int,
        default=1800,
        help="Timeout in seconds for --post-cmd (default: 1800, avoids false timeout while waiting on flock/build locks)",
    )
    ap.add_argument(
        "--max-post-rescues",
        type=int,
        default=2,
        help="Max cross-model rescue rounds for --post-cmd failures (default: 2: e.g. conflict then build error)",
    )
    ap.add_argument(
        "--wait-for-done",
        default="",
        help="Comma-separated upstream job IDs in BOARD.md that must all reach DONE before starting",
    )
    ap.add_argument(
        "--wait-only",
        action="store_true",
        help="Register QUEUED, wait for --wait-for-done upstreams via kqueue, mark DONE, and exit 0 without running a worker",
    )
    ap.add_argument(
        "--wait-poll-timeout",
        type=int,
        default=0,
        help="Max seconds to wait for --wait-for-done (0 = wait indefinitely until DONE or upstream abort)",
    )
    ap.add_argument(
        "--fail-on-upstream-blocked",
        action="store_true",
        help="Exit rc=4 (BLOCKED_UPSTREAM) if any --wait-for-done upstream hits BLOCKED/FAILED instead of waiting",
    )
    ap.add_argument(
        "--no-chief-escalate",
        action="store_true",
        help="Disable built-in Tier-3 Chief-of-Staff auto-triage (ESCALATE(chief)) before marking BLOCKED_NEEDS_HUMAN",
    )
    ap.add_argument(
        "--chief-engine",
        choices=["agy", "codex", "claude", "opencode"],
        default=os.environ.get("COSMOS_CHIEF_ENGINE", "agy").strip() or "agy",
        help="CLI engine for Tier-3 ESCALATE(chief) auto-triage (default: COSMOS_CHIEF_ENGINE or agy)",
    )
    ap.add_argument(
        "--chief-model",
        default=os.environ.get("COSMOS_CHIEF_MODEL", "").strip(),
        help="Model ID for Tier-3 ESCALATE(chief) auto-triage (defaults to engine fallback model)",
    )
    ap.add_argument("--chief-effort", default="", help="Optional reasoning effort for Tier-3 ESCALATE(chief)")
    ap.add_argument(
        "--chief-timeout",
        type=int,
        default=720,
        help="Timeout in seconds for Tier-3/4 escalation turns (default: 720)",
    )
    ap.add_argument(
        "--hard-blocker-model",
        default="",
        help="Optional Tier-4 deadlock model invoked ONLY if Tier-3 chief triage fails",
    )
    ap.add_argument(
        "--hard-blocker-engine",
        choices=["agy", "codex", "claude", "opencode"],
        default="agy",
        help="CLI engine for optional Tier-4 --hard-blocker-model (default: agy)",
    )
    ap.add_argument(
        "--expect-file",
        action="append",
        default=[],
        help="Expected non-empty output file path; auto-recovers sibling UUID typos or retries before DONE",
    )
    ap.add_argument(
        "--supersede-key",
        default="",
        help="Optional latest-wins singleton key (e.g. ota:my-app) to supersede older QUEUED/RUNNING jobs",
    )
    args = ap.parse_args()

    wait_ids = _parse_wait_ids(args.wait_for_done)
    if args.wait_only:
        if not wait_ids:
            ap.error("--wait-for-done is required when --wait-only is set")
    else:
        missing_req = [
            flag
            for flag, val in (
                ("--cwd", args.cwd),
                ("--model", args.model),
                ("--brief", args.brief),
                ("--out-dir", args.out_dir),
            )
            if not str(val or "").strip()
        ]
        if missing_req:
            ap.error(f"the following arguments are required: {', '.join(missing_req)}")

    board = pathlib.Path(args.board)
    cwd = pathlib.Path(args.cwd) if args.cwd else board.parent
    target_label = cwd.name if args.cwd else "-"
    model_label = args.model or "-"
    out_dir = pathlib.Path(args.out_dir) if args.out_dir else board.parent
    prompt = ""
    expected_files: list[pathlib.Path] = []
    if not args.wait_only:
        out_dir.mkdir(parents=True, exist_ok=True)
        prompt = pathlib.Path(args.brief).read_text(encoding="utf-8")
        expected_files = [
            (p if p.is_absolute() else (cwd / p))
            for p in (pathlib.Path(raw).expanduser() for raw in args.expect_file if raw.strip())
        ]
    job_start_ts = time.time()
    supersede_key = (args.supersede_key or "").strip()

    def board_sync(status: str, note: str, init_meta: bool = False) -> None:
        if supersede_key and _is_job_superseded(board, supersede_key, args.job_id):
            raise _SupersededAbort()
        update_board(
            board,
            args.job_id,
            status,
            note,
            task_desc=(args.task_desc or args.job_id) if init_meta else "",
            model=model_label if init_meta else "",
            target=target_label if init_meta else "",
            html_path=args.html,
            repos=args.repo,
            renderer_path=args.renderer,
        )

    is_main_thread = threading.current_thread() is threading.main_thread()
    prev_main_handlers: dict[int, object] = {}

    def _main_signal_handler(signum: int, _frame) -> None:
        raise _SignalInterrupt(signum)

    if is_main_thread:
        for sig in (signal.SIGINT, signal.SIGTERM):
            prev_main_handlers[sig] = signal.signal(sig, _main_signal_handler)

    try:
        if supersede_key:
            wait_ids, superseded_old = _supersede_phase1_register(
                board_path=board,
                supersede_key=supersede_key,
                job_id=args.job_id,
                self_wait=wait_ids,
                task_desc=args.task_desc or args.job_id,
                model=model_label,
                target=target_label,
            )
            if superseded_old is not None:
                old_id = superseded_old["job_id"]
                _append_board_archived(board, old_id, args.renderer)
                update_board(
                    board,
                    old_id,
                    "SUPERSEDED",
                    f"已由 {args.job_id} 顶替（合并等待）",
                    task_desc=superseded_old["task_desc"] or old_id,
                    model=superseded_old["model"],
                    target=superseded_old["target"],
                    html_path=args.html,
                    repos=args.repo,
                    renderer_path=args.renderer,
                )
                _terminate_process_cleanly(superseded_old["pid"], 0, wait_secs=0.0)

        if wait_ids:
            ok_wait, _wait_err = wait_for_upstream_done(
                board_path=board,
                wait_ids=wait_ids,
                poll_timeout=args.wait_poll_timeout,
                fail_on_upstream_blocked=args.fail_on_upstream_blocked,
                board_sync=board_sync,
                job_id=args.job_id,
                supersede_key=supersede_key,
            )
            if not ok_wait:
                return 4

        if args.wait_only:
            board_sync("DONE", f"Upstream ready ({' + '.join(wait_ids)})")
            return 0

        if supersede_key:
            is_sup, evict_old = _supersede_phase2_enter_running(
                board_path=board,
                supersede_key=supersede_key,
                job_id=args.job_id,
                task_desc=args.task_desc or args.job_id,
                model=args.model,
                target=cwd.name,
            )
            if is_sup:
                raise _SupersededAbort()
            if evict_old is not None:
                old_id = evict_old["job_id"]
                _append_board_archived(board, old_id, args.renderer)
                update_board(
                    board,
                    old_id,
                    "SUPERSEDED",
                    f"运行中已由 {args.job_id} 顶替",
                    task_desc=evict_old["task_desc"] or old_id,
                    model=evict_old["model"],
                    target=evict_old["target"],
                    html_path=args.html,
                    repos=args.repo,
                    renderer_path=args.renderer,
                )
                _terminate_process_cleanly(evict_old["pid"], evict_old["pgid"], wait_secs=4.0)

        board_sync("RUNNING", "Started detached self-healing worker", init_meta=True)
        return _execute_worker_job(args, board, cwd, out_dir, prompt, expected_files, job_start_ts, board_sync)
    except _SupersededAbort:
        if is_main_thread:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        print(f"[{args.job_id}] Superseded by newer --supersede-key job; exiting cleanly (rc=0)", flush=True)
        return 0
    except _SignalInterrupt as exc:
        if is_main_thread:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if supersede_key and _is_job_superseded(board, supersede_key, args.job_id):
            print(f"[{args.job_id}] Superseded on signal {exc.signum}; exiting cleanly (rc=0)", flush=True)
            return 0
        return 128 + exc.signum
    finally:
        if supersede_key:
            _release_supersede_slots(board, supersede_key, args.job_id)
        if is_main_thread:
            for sig, handler in prev_main_handlers.items():
                signal.signal(sig, handler)


def _execute_worker_job(
    args,
    board: pathlib.Path,
    cwd: pathlib.Path,
    out_dir: pathlib.Path,
    prompt: str,
    expected_files: list[pathlib.Path],
    job_start_ts: float,
    board_sync,
) -> int:

    rescued_note = ""
    rescue_used = False
    post_rescue_count = 0
    rescue_history: list[dict[str, str]] = []
    last_rescue_meta: dict[str, str] | None = None

    def attempt_cross_model_rescue(stage: str, failure_tail: str, primary_summary: str) -> tuple[bool, str, str]:
        nonlocal sid, rescued_note, rescue_used, post_rescue_count, last_rescue_meta
        is_post_stage = stage == "post_cmd_failed"
        if is_post_stage:
            if post_rescue_count >= max(0, args.max_post_rescues):
                return False, sid, primary_summary
        elif rescue_used:
            return False, sid, primary_summary
        fb_engine, fb_model, fb_effort = resolve_fallback_config(args)
        if not fb_engine:
            return False, sid, primary_summary
        if shutil.which(fb_engine) is None:
            skip_msg = f"Cross-model rescue skipped: fallback CLI '{fb_engine}' not found on PATH"
            (out_dir / f"{args.job_id}_rescue_skipped.log").write_text(skip_msg + "\n", encoding="utf-8")
            print(f"[{args.job_id}] {skip_msg}", file=sys.stderr, flush=True)
            return False, sid, f"{primary_summary} ({skip_msg})"

        if is_post_stage:
            post_rescue_count += 1
            post_round = post_rescue_count
        else:
            rescue_used = True
            post_round = 0
        curr_tail = failure_tail
        rescue_sid = ""
        last_rescue_log_name = ""
        suffix_prefix = "post_rescue" if is_post_stage else "rescue"
        bundle_path = out_dir / f"{args.job_id}_rescue.bundle"
        max_resumes = max(0, args.max_rescue_timeout_resumes)
        timed_out_or_resumed = False

        for r_attempt in range(1, max(1, args.max_rescue_attempts) + 1):
            round_tag = f"post#{post_round}.{r_attempt}" if is_post_stage else f"#{r_attempt}"
            board_sync(
                f"RESCUE({fb_engine})",
                f"Auto-escalated after {stage} ({args.engine}/{args.model}) -> {fb_engine}/{fb_model} ({round_tag})",
            )
            git_ctx = collect_git_context(cwd)
            rescue_prompt = build_rescue_prompt(
                original_brief=prompt,
                stage=stage,
                failure_tail=curr_tail,
                git_context=git_ctx,
                primary_engine=args.engine,
                primary_model=args.model,
                rescue_bundle_path=bundle_path,
            )
            if bundle_path.is_file():
                try:
                    bundle_path.unlink()
                except OSError:
                    pass
            rescue_start_ts = time.time()
            if is_post_stage:
                base_suffix = f"{suffix_prefix}_{post_round}" if args.max_rescue_attempts <= 1 else f"{suffix_prefix}_{post_round}_{r_attempt}"
            else:
                base_suffix = f"{suffix_prefix}_{r_attempt}"

            curr_r_prompt = rescue_prompt
            curr_r_sid = ""
            r_rc = 1
            r_resp = ""
            r_log_path = out_dir / f"{args.job_id}_{base_suffix}.log"

            for r_resume_try in range(max_resumes + 1):
                turn_suffix = base_suffix if r_resume_try == 0 else f"{base_suffix}_t{r_resume_try}"
                if r_resume_try > 0:
                    board_sync(
                        f"RESCUE_RESUME({r_resume_try}/{max_resumes})",
                        f"Auto-resuming {fb_engine} {curr_r_sid[:8]} after rescue timeout",
                    )
                    curr_r_prompt = (
                        "Your previous rescue turn timed out while working. Continue right where you left off "
                        "using your warm context: complete all remaining edits/verification "
                        f"(or export a git bundle to `{bundle_path}` if `.git` writes are blocked) "
                        "and return a concise summary."
                    )
                r_rc, new_r_sid, r_reason, r_resp, r_log_path = run_single_engine_turn(
                    engine=fb_engine,
                    model=fb_model,
                    effort=fb_effort,
                    cwd=cwd,
                    prompt=curr_r_prompt,
                    out_dir=out_dir,
                    job_id=args.job_id,
                    suffix=turn_suffix,
                    timeout=args.timeout,
                    add_dirs=args.add_dir,
                    resume_id=curr_r_sid,
                )
                if new_r_sid:
                    curr_r_sid = new_r_sid
                    rescue_sid = new_r_sid
                last_rescue_log_name = r_log_path.name
                if r_rc == 0:
                    break
                r_is_timeout = r_rc in (3, 124) or r_reason == "print_timeout"
                if r_is_timeout:
                    timed_out_or_resumed = True
                if r_is_timeout and curr_r_sid and r_resume_try < max_resumes:
                    continue
                break

            if r_rc == 0:
                adopt_rescue_git_state(
                    cwd=cwd,
                    out_dir=out_dir,
                    job_id=args.job_id,
                    fallback_model=fb_model,
                    rescue_start_ts=rescue_start_ts,
                    is_post_stage=is_post_stage,
                    auto_commit_rescue=not args.no_auto_commit_rescue,
                )
                if args.verify_cmd:
                    board_sync("VERIFYING", f"Verifying rescue by {fb_engine}/{fb_model} ({round_tag})")
                    v_log = out_dir / f"{args.job_id}_{base_suffix}_verify.log"
                    vrc, vout = run_shell(args.verify_cmd, cwd, v_log)
                    if vrc == 0:
                        if stage == "expect_file_missing" and expected_files:
                            miss_after, _ = verify_or_recover_expected_files(expected_files, job_start_ts)
                            if miss_after:
                                curr_tail = "Missing expected file(s) after rescue: " + ", ".join(str(p) for p in miss_after)
                                rescue_history.append(
                                    {
                                        "round": round_tag,
                                        "engine_model": f"{fb_engine}/{fb_model}",
                                        "outcome": "expect_file still missing",
                                        "tail": curr_tail,
                                    }
                                )
                                continue
                        sid = rescue_sid or sid
                        rescued_note = f"Rescued by {fb_engine}/{fb_model}"
                        last_rescue_meta = {
                            "round": round_tag,
                            "engine_model": f"{fb_engine}/{fb_model}",
                            "resp": tail_text(r_resp, 25),
                        }
                        return True, sid, rescued_note
                    last_rescue_log_name = v_log.name
                    curr_tail = tail_text(vout, 80)
                    rescue_history.append(
                        {
                            "round": round_tag,
                            "engine_model": f"{fb_engine}/{fb_model}",
                            "outcome": f"verify failed rc={vrc}",
                            "tail": f"{tail_text(r_resp, 20)}\n[verify]\n{tail_text(vout, 30)}".strip(),
                        }
                    )
                    continue
                if stage == "expect_file_missing" and expected_files:
                    miss_after, _ = verify_or_recover_expected_files(expected_files, job_start_ts)
                    if miss_after:
                        curr_tail = "Missing expected file(s) after rescue: " + ", ".join(str(p) for p in miss_after)
                        rescue_history.append(
                            {
                                "round": round_tag,
                                "engine_model": f"{fb_engine}/{fb_model}",
                                "outcome": "expect_file still missing",
                                "tail": curr_tail,
                            }
                        )
                        continue
                sid = rescue_sid or sid
                rescued_note = f"Rescued by {fb_engine}/{fb_model}"
                last_rescue_meta = {
                    "round": round_tag,
                    "engine_model": f"{fb_engine}/{fb_model}",
                    "resp": tail_text(r_resp, 25),
                }
                return True, sid, rescued_note

            try:
                r_raw = r_log_path.read_text(encoding="utf-8", errors="replace") if r_log_path.exists() else ""
            except OSError:
                r_raw = ""
            curr_tail = tail_text(f"{r_raw}\n{r_resp}".strip(), 80)
            rescue_history.append(
                {
                    "round": round_tag,
                    "engine_model": f"{fb_engine}/{fb_model}",
                    "outcome": f"worker failed rc={r_rc}",
                    "tail": curr_tail,
                }
            )

        dirty_count = count_dirty_files(cwd)
        dirty_hint = f", {dirty_count} uncommitted file(s) in worktree" if dirty_count > 0 else ""
        resume_hint = " after timeout-resume" if timed_out_or_resumed else ""
        return (
            False,
            rescue_sid or sid,
            f"{primary_summary}; rescue {fb_engine}/{fb_model} failed{resume_hint}{dirty_hint} (see {last_rescue_log_name})",
        )

    def attempt_chief_escalation(failure_phase: str, failure_tail: str, prior_summary: str) -> tuple[bool, str]:
        nonlocal sid
        if args.no_chief_escalate:
            return False, prior_summary

        chief_engine = args.chief_engine
        chief_model = (args.chief_model or "").strip() or FALLBACK_DEFAULT_MODELS.get(chief_engine, "")

        def run_escalation_tier(
            tier_status: str,
            tier_note: str,
            eng: str,
            mdl: str,
            eff: str,
            suffix: str,
            tier_label: str,
            cur_tail: str,
        ) -> tuple[bool, str, str]:
            nonlocal sid
            if shutil.which(eng) is None:
                skip_msg = f"{tier_status} skipped: CLI '{eng}' not found on PATH"
                (out_dir / f"{args.job_id}_{suffix}_skipped.log").write_text(skip_msg + "\n", encoding="utf-8")
                return False, skip_msg, cur_tail

            board_sync(tier_status, tier_note)
            bundle_path = out_dir / f"{args.job_id}_rescue.bundle"
            if bundle_path.is_file():
                try:
                    bundle_path.unlink()
                except OSError:
                    pass
            triage_start_ts = time.time()
            triage_prompt = build_chief_triage_prompt(
                original_brief=prompt,
                failure_phase=failure_phase,
                failure_tail=cur_tail,
                rescue_history=rescue_history,
                git_context=collect_git_context(cwd),
                primary_engine=args.engine,
                primary_model=args.model,
                rescue_bundle_path=bundle_path,
                tier_label=tier_label,
            )
            c_rc, c_sid, _c_reason, c_resp, c_log_path = run_single_engine_turn(
                engine=eng,
                model=mdl,
                effort=eff,
                cwd=cwd,
                prompt=triage_prompt,
                out_dir=out_dir,
                job_id=args.job_id,
                suffix=suffix,
                timeout=args.chief_timeout,
                add_dirs=args.add_dir,
                resume_id="",
            )
            try:
                c_raw = c_log_path.read_text(encoding="utf-8", errors="replace") if c_log_path.exists() else ""
            except OSError:
                c_raw = ""
            c_tail = tail_text(f"{c_raw}\n{c_resp}".strip(), 80)
            if c_rc != 0:
                return False, f"{tier_status} failed rc={c_rc} (see {c_log_path.name})", c_tail

            adopt_rescue_git_state(
                cwd=cwd,
                out_dir=out_dir,
                job_id=args.job_id,
                fallback_model=mdl or eng,
                rescue_start_ts=triage_start_ts,
                is_post_stage=True,
                auto_commit_rescue=not args.no_auto_commit_rescue,
            )

            if args.verify_cmd:
                board_sync("VERIFYING", f"Verifying {tier_status} ({eng}/{mdl})")
                v_log = out_dir / f"{args.job_id}_{suffix}_verify.log"
                vrc, vout = run_shell(args.verify_cmd, cwd, v_log)
                if vrc != 0:
                    return False, f"{tier_status} verify failed rc={vrc} (see {v_log.name})", tail_text(vout, 80)

            if expected_files:
                miss_esc, _ = verify_or_recover_expected_files(expected_files, job_start_ts)
                if miss_esc:
                    miss_list = ", ".join(str(p) for p in miss_esc)
                    return False, f"{tier_status} missing expected artifact(s): {miss_list}", c_tail

            if args.post_cmd:
                board_sync("FINALIZING", f"Retrying post-cmd after {tier_status}")
                p_log = out_dir / f"{args.job_id}_{suffix}_post.log"
                prc, pout = run_shell(args.post_cmd, cwd, p_log, timeout=args.post_timeout)
                if prc != 0:
                    return False, f"{tier_status} post-cmd failed rc={prc} (see {p_log.name})", tail_text(pout, 80)

            sid = c_sid or sid
            return True, sid, ""

        ok_t3, t3_info, t3_tail = run_escalation_tier(
            tier_status="ESCALATE(chief)",
            tier_note=f"Tier-3 auto-triage ({chief_engine}/{chief_model}) after {failure_phase}",
            eng=chief_engine,
            mdl=chief_model,
            eff=args.chief_effort,
            suffix="chief_triage",
            tier_label="Tier-3 Chief-of-Staff Auto-Triage",
            cur_tail=failure_tail,
        )
        if ok_t3:
            board_sync("DONE", f"Healed by ESCALATE(chief) (sid={t3_info[:8]})")
            return True, "Healed by ESCALATE(chief)"

        rescue_history.append(
            {
                "round": "ESCALATE(chief)",
                "engine_model": f"{chief_engine}/{chief_model}",
                "outcome": t3_info,
                "tail": t3_tail,
            }
        )

        hb_model = (args.hard_blocker_model or "").strip()
        if hb_model:
            hb_engine = args.hard_blocker_engine
            ok_t4, t4_info, _t4_tail = run_escalation_tier(
                tier_status="ESCALATE(hard-blocker)",
                tier_note=f"Tier-4 deadlock rescue ({hb_engine}/{hb_model}) after ESCALATE(chief) failed",
                eng=hb_engine,
                mdl=hb_model,
                eff="",
                suffix="hard_blocker",
                tier_label="Tier-4 Hard-Blocker Deadlock Rescue",
                cur_tail=t3_tail or failure_tail,
            )
            if ok_t4:
                board_sync("DONE", f"Healed by ESCALATE(hard-blocker) ({hb_model}, sid={t4_info[:8]})")
                return True, "Healed by ESCALATE(hard-blocker)"
            final_err = t4_info
        else:
            final_err = t3_info

        dirty_count = count_dirty_files(cwd)
        dirty_hint = f", {dirty_count} uncommitted file(s) in worktree" if dirty_count > 0 else ""
        return False, f"{prior_summary}; {final_err}{dirty_hint}"

    rc, sid, _, main_reason, main_tail = run_worker_with_timeout_resume(args, prompt, "main", args.resume_id)
    skip_initial_verify = False
    healed_via_escalation = False
    if rc != 0:
        is_timeout = rc in (3, 124) or main_reason == "print_timeout"
        stage = "timeout" if is_timeout else "worker_error"
        ok_rescue, sid, rescue_detail = attempt_cross_model_rescue(
            stage=stage,
            failure_tail=main_tail,
            primary_summary=f"Worker failed rc={rc} (sid={sid[:8]})",
        )
        if not ok_rescue:
            ok_esc, esc_detail = attempt_chief_escalation("primary_failed", main_tail, rescue_detail)
            if ok_esc:
                return 0
            board_sync(f"BLOCKED_NEEDS_HUMAN(rc={rc})", esc_detail)
            return rc
        skip_initial_verify = True

    def verify_loop(round_prefix: str, allow_rescue: bool = True) -> bool:
        nonlocal sid
        if not args.verify_cmd:
            return True
        last_vout = ""
        for v_attempt in range(args.max_verify_fixes + 1):
            board_sync("VERIFYING", f"Running verify ({round_prefix}#{v_attempt})")
            vrc, vout = run_shell(args.verify_cmd, cwd, out_dir / f"{args.job_id}_{round_prefix}_verify_{v_attempt}.log")
            last_vout = vout
            if vrc == 0:
                return True
            harness_reason = detect_verify_harness_error(vout, args.verify_cmd)
            if harness_reason:
                board_sync("BLOCKED_NEEDS_HUMAN", f"VERIFY_HARNESS_ERROR ({harness_reason})")
                return False
            if v_attempt >= args.max_verify_fixes:
                if allow_rescue:
                    ok_rescue, sid, rescue_detail = attempt_cross_model_rescue(
                        stage="verify_failed",
                        failure_tail=last_vout,
                        primary_summary=f"Verify failed after {args.max_verify_fixes} auto-fixes ({round_prefix})",
                    )
                    if ok_rescue:
                        return True
                    ok_esc, esc_detail = attempt_chief_escalation("verify_cmd", last_vout, rescue_detail)
                    if ok_esc:
                        healed_via_escalation = True
                        return True
                    board_sync("BLOCKED_NEEDS_HUMAN", esc_detail)
                else:
                    board_sync(
                        "BLOCKED_NEEDS_HUMAN",
                        f"Verify failed after {args.max_verify_fixes} auto-fixes ({round_prefix})",
                    )
                return False
            err_lines = [ln for ln in vout.splitlines() if re.search(r"error:|BUILD FAILED|FAILED|fatal:", ln, re.I)]
            snippet = "\n".join((err_lines or vout.splitlines())[-60:])
            board_sync(
                f"FIXING_BUILD({v_attempt + 1}/{args.max_verify_fixes})",
                f"Auto-feeding verify errors to {sid[:8]}",
            )
            fix_prompt = (
                "The verification command failed with these errors. Fix ONLY these errors minimally in your Owned Paths "
                "(do not commit or push) and return a concise summary:\n\n" + snippet
            )
            frc, sid, _, _freason, ftail = run_worker_with_timeout_resume(args, fix_prompt, f"{round_prefix}_bfix{v_attempt}", sid)
            if frc != 0:
                if allow_rescue:
                    ok_rescue, sid, rescue_detail = attempt_cross_model_rescue(
                        stage="verify_failed",
                        failure_tail=f"{last_vout}\n\n[auto-fix worker rc={frc}]\n{ftail}",
                        primary_summary=f"Auto-fix worker failed (rc={frc})",
                    )
                    if ok_rescue:
                        return True
                    combined_vfail = f"{last_vout}\n\n[auto-fix worker rc={frc}]\n{ftail}"
                    ok_esc, esc_detail = attempt_chief_escalation("verify_cmd", combined_vfail, rescue_detail)
                    if ok_esc:
                        healed_via_escalation = True
                        return True
                    board_sync("BLOCKED_NEEDS_HUMAN", esc_detail)
                else:
                    board_sync("BLOCKED_NEEDS_HUMAN", f"Auto-fix worker failed (rc={frc})")
                return False
        return False

    if not skip_initial_verify and not verify_loop("r0", allow_rescue=True):
        return 1
    if healed_via_escalation:
        return 0

    review_mode = "deepseek" if args.review_deepseek else ("codex" if args.review_codex else "")
    if review_mode:
        reviewer_label = "OpenCode" if review_mode == "deepseek" else "Codex"
        for r_round in range(args.max_review_fixes + 1):
            board_sync(f"REVIEWING({r_round + 1})", f"Running {reviewer_label} independent diff review")
            out_md = out_dir / f"{args.job_id}_review_{r_round}.md"
            log_md = out_dir / f"{args.job_id}_review_{r_round}.log"
            if review_mode == "deepseek":
                verdict, rev_text = run_deepseek_review(
                    cwd,
                    out_md,
                    log_md,
                    model=args.review_model or "opencode/deepseek-reasoner",
                )
            else:
                verdict, rev_text = run_codex_review(
                    cwd,
                    out_md,
                    log_md,
                    model=args.review_model or "gpt-5.4",
                )
            if verdict in ("PASS", "PASS WITH NITS", "SKIPPED"):
                break
            if r_round >= args.max_review_fixes:
                board_sync(
                    "BLOCKED_NEEDS_HUMAN",
                    f"{reviewer_label} review still {verdict} after {args.max_review_fixes} auto-fix rounds (see {out_md.name})",
                )
                return 2
            board_sync(
                f"FIXING_REVIEW({r_round + 1}/{args.max_review_fixes})",
                f"Auto-feeding {reviewer_label} P0/P1 findings to {sid[:8]}",
            )
            fix_prompt = (
                f"Independent {reviewer_label} read-only review returned BLOCKED with the findings below. "
                "Verify every cited file:line, apply minimal clean fixes for all valid P0 and P1 findings "
                "(ignore P2 nits unless trivial, do not commit or push), and return a brief summary:\n\n"
                + rev_text
            )
            frc, sid, _, _, _ = run_worker_with_timeout_resume(args, fix_prompt, f"rfix{r_round}", sid)
            if frc != 0:
                board_sync("BLOCKED_NEEDS_HUMAN", f"Review fix worker failed (rc={frc})")
                return 2
            if not verify_loop(f"r{r_round + 1}", allow_rescue=False):
                return 2

    if expected_files:
        missing_files, rec_logs = verify_or_recover_expected_files(expected_files, job_start_ts)
        if rec_logs and not rescued_note:
            rescued_note = f"Recovered {len(rec_logs)} UUID-typo artifact(s)"
        if missing_files:
            fix_rounds = max(0, args.max_verify_fixes)
            for f_attempt in range(fix_rounds):
                miss_str = "\n".join(f"- {p}" for p in missing_files)
                board_sync(
                    f"FIXING_ARTIFACT({f_attempt + 1}/{fix_rounds})",
                    f"Missing expected artifact(s): {', '.join(p.name for p in missing_files)}",
                )
                fix_prompt = (
                    "Your previous turn exited 0, but required `--expect-file` artifact(s) are missing or empty:\n"
                    f"{miss_str}\n\n"
                    "Write every missing file to the exact path above (double-check every UUID/folder character; "
                    "do not commit or push) and return a concise summary."
                )
                frc, sid, _, _freason, ftail = run_worker_with_timeout_resume(
                    args, fix_prompt, f"efix{f_attempt}", sid
                )
                missing_files, rec_logs2 = verify_or_recover_expected_files(expected_files, job_start_ts)
                if rec_logs2 and not rescued_note:
                    rescued_note = f"Recovered {len(rec_logs2)} UUID-typo artifact(s)"
                if not missing_files:
                    break
                if frc != 0:
                    break

        if missing_files:
            miss_tail = "Missing required expected artifact(s):\n" + "\n".join(f"- {p}" for p in missing_files)
            ok_rescue, sid, rescue_detail = attempt_cross_model_rescue(
                stage="expect_file_missing",
                failure_tail=miss_tail,
                primary_summary=f"Missing expected artifact(s): {', '.join(p.name for p in missing_files)}",
            )
            if ok_rescue:
                missing_files, rec_logs3 = verify_or_recover_expected_files(expected_files, job_start_ts)
                if rec_logs3 and not rescued_note:
                    rescued_note = f"Recovered {len(rec_logs3)} UUID-typo artifact(s)"
            if missing_files:
                ok_esc, esc_detail = attempt_chief_escalation(
                    "expect_file_missing",
                    miss_tail,
                    rescue_detail if not ok_rescue else miss_tail,
                )
                if ok_esc:
                    return 0
                board_sync("BLOCKED_NEEDS_HUMAN", esc_detail)
                return 1

    rescue_prefix = f"{rescued_note} · " if rescued_note else ""
    if args.post_cmd:
        board_sync("FINALIZING", "Running post-cmd (commit/merge/preview)")
        post_log = out_dir / f"{args.job_id}_post.log"
        prc, pout = run_shell(args.post_cmd, cwd, post_log, timeout=args.post_timeout)
        while prc != 0:
            fail_summary = f"post-cmd failed rc={prc} (see {post_log.name})"
            if last_rescue_meta is not None:
                rescue_history.append(
                    {
                        "round": last_rescue_meta["round"],
                        "engine_model": last_rescue_meta["engine_model"],
                        "outcome": f"post_cmd failed rc={prc}",
                        "tail": f"{last_rescue_meta['resp']}\n[post_cmd]\n{tail_text(pout, 40)}".strip(),
                    }
                )
                last_rescue_meta = None
            can_rescue_post = (
                not args.no_fallback
                and not args.no_rescue_post_cmd
                and post_rescue_count < max(0, args.max_post_rescues)
            )
            if not can_rescue_post:
                ok_esc, esc_detail = attempt_chief_escalation("post_cmd", tail_text(pout, 80), f"{rescue_prefix}{fail_summary}")
                if ok_esc:
                    return 0
                dirty_count = count_dirty_files(cwd)
                dirty_hint = f" ({dirty_count} uncommitted file(s) in worktree)" if dirty_count > 0 and "uncommitted file(s)" not in esc_detail else ""
                board_sync("BLOCKED_NEEDS_HUMAN", f"{esc_detail}{dirty_hint}")
                return prc
            ok_rescue, sid, rescue_detail = attempt_cross_model_rescue(
                stage="post_cmd_failed",
                failure_tail=tail_text(pout, 80),
                primary_summary=fail_summary,
            )
            if not ok_rescue:
                ok_esc, esc_detail = attempt_chief_escalation("post_cmd", tail_text(pout, 80), f"{rescue_prefix}{rescue_detail}")
                if ok_esc:
                    return 0
                board_sync("BLOCKED_NEEDS_HUMAN", esc_detail)
                return prc
            post_log = out_dir / f"{args.job_id}_post_retry_{post_rescue_count}.log"
            board_sync("FINALIZING", f"Retrying post-cmd (#{post_rescue_count}) after {rescued_note}")
            prc, pout = run_shell(args.post_cmd, cwd, post_log, timeout=args.post_timeout)
            rescue_prefix = f"{rescued_note} · " if rescued_note else ""

        last_line = next((ln.strip() for ln in reversed(pout.splitlines()) if ln.strip()), "Completed")
        board_sync("DONE", f"{rescue_prefix}{last_line} (sid={sid[:8]})")
    else:
        done_note = f"{rescued_note} (sid={sid[:8]})" if rescued_note else f"Verified clean (sid={sid[:8]})"
        board_sync("DONE", done_note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
