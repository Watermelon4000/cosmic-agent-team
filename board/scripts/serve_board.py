#!/usr/bin/env python3
"""Zero-dependency local HTTP + Server-Sent Events (SSE) live server for Cosmic Board."""

from __future__ import annotations

import argparse
import datetime
import http.server
import json
import os
import pathlib
import queue
import re
import signal
import sys
import threading
import time
import urllib.parse

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import render_board  # noqa: E402

TASK_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
MD_PATH_MENTION_RE = re.compile(r"([A-Za-z0-9_./-]+\.md)\b", re.IGNORECASE)
LOG_TAIL_BYTES = 16384
DEFAULT_TAIL_LINES = 120
MAX_TAIL_LINES = 300
MAX_JSON_PARSE_BYTES = 65536
MAX_REPORT_BYTES = 262144


def _strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text).replace("\r\n", "\n").replace("\r", "\n")


def _tail_text_lines(raw_bytes: bytes, read_start: int, tail: int) -> tuple[list[str], bool]:
    truncated = read_start > 0
    if read_start > 0:
        nl_idx = raw_bytes.find(b"\n")
        if nl_idx != -1 and nl_idx < len(raw_bytes) - 1:
            raw_bytes = raw_bytes[nl_idx + 1 :]
    text = _strip_ansi(raw_bytes.decode("utf-8", errors="replace"))
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if len(lines) > tail:
        truncated = True
        lines = lines[-tail:]
    return lines, truncated


def _read_log_tail(path: pathlib.Path, tail: int) -> tuple[list[str], bool]:
    is_json = path.suffix.lower() == ".json"
    with path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        file_size = fh.tell()
        if is_json and file_size <= MAX_JSON_PARSE_BYTES:
            fh.seek(0)
            raw_all = fh.read(MAX_JSON_PARSE_BYTES)
            try:
                parsed = json.loads(raw_all.decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    summary_parts: list[str] = []
                    meta_bits: list[str] = []
                    for key in ("status", "exit_code", "duration_seconds", "num_turns"):
                        if key in parsed and parsed[key] is not None:
                            val = parsed[key]
                            if key == "duration_seconds" and isinstance(val, (int, float)):
                                meta_bits.append(f"{key}={val:.1f}s")
                            else:
                                meta_bits.append(f"{key}={val}")
                    if meta_bits:
                        summary_parts.append(f"[json] {' | '.join(meta_bits)}")
                    if parsed.get("error"):
                        summary_parts.append(f"[error] {_strip_ansi(str(parsed['error']))}")
                    body_val = None
                    for key in ("response", "message", "result", "summary", "output"):
                        if parsed.get(key):
                            body_val = parsed[key]
                            break
                    if body_val is not None:
                        if isinstance(body_val, str):
                            summary_parts.append(_strip_ansi(body_val))
                        else:
                            summary_parts.append(json.dumps(body_val, ensure_ascii=False, indent=2))
                    if not summary_parts:
                        summary_parts.append(json.dumps(parsed, ensure_ascii=False, indent=2))
                    combined = "\n".join(summary_parts)
                    encoded = combined.encode("utf-8", errors="replace")
                    truncated = False
                    if len(encoded) > LOG_TAIL_BYTES:
                        truncated = True
                        encoded = encoded[-LOG_TAIL_BYTES:]
                        nl_idx = encoded.find(b"\n")
                        if nl_idx != -1 and nl_idx < len(encoded) - 1:
                            encoded = encoded[nl_idx + 1 :]
                        combined = encoded.decode("utf-8", errors="replace")
                    lines = combined.split("\n")
                    if lines and lines[-1] == "":
                        lines.pop()
                    if len(lines) > tail:
                        truncated = True
                        lines = lines[-tail:]
                    return lines, truncated
            except Exception:
                pass
        read_start = max(0, file_size - LOG_TAIL_BYTES)
        fh.seek(read_start)
        raw_bytes = fh.read(LOG_TAIL_BYTES)
    return _tail_text_lines(raw_bytes, read_start, tail)


def _discover_task_logs(board_dir: pathlib.Path, task_id: str) -> list[tuple[str, pathlib.Path, os.stat_result]]:
    root = board_dir.resolve()
    id_lower = task_id.lower()
    candidates: dict[str, tuple[pathlib.Path, os.stat_result]] = {}

    def _consider(p: pathlib.Path) -> None:
        try:
            resolved = p.resolve()
            if not resolved.is_relative_to(root) or not resolved.is_file():
                return
            st = resolved.stat()
        except OSError:
            return
        prev = candidates.get(p.name)
        if prev is None or st.st_mtime_ns > prev[1].st_mtime_ns:
            candidates[p.name] = (resolved, st)

    # 1. <board_dir>/pipeline_<id_lower>.log
    if root.is_dir():
        target_pipeline = f"pipeline_{id_lower}.log"
        try:
            for entry in root.iterdir():
                if entry.name.lower() == target_pipeline:
                    _consider(entry)
        except OSError:
            pass

    # 2. <board_dir>/loop_logs/<ID>_*.log and <ID>_*.json
    loop_logs_dir = root / "loop_logs"
    if loop_logs_dir.is_dir():
        prefix = f"{id_lower}_"
        try:
            for entry in loop_logs_dir.iterdir():
                nl = entry.name.lower()
                if nl.startswith(prefix) and (nl.endswith(".log") or nl.endswith(".json")):
                    _consider(entry)
        except OSError:
            pass

    # 3. <board_dir>/logs/<ID>*.log (token-boundary safe)
    logs_dir = root / "logs"
    if logs_dir.is_dir():
        try:
            for entry in logs_dir.iterdir():
                nl = entry.name.lower()
                if not nl.endswith(".log"):
                    continue
                stem = nl[:-4]
                if (
                    stem == id_lower
                    or stem.startswith(f"{id_lower}_")
                    or stem.startswith(f"{id_lower}-")
                    or stem.startswith(f"{id_lower}.")
                ):
                    _consider(entry)
        except OSError:
            pass

    items = [(name, path_st[0], path_st[1]) for name, path_st in candidates.items()]
    items.sort(key=lambda item: (item[2].st_mtime_ns, item[0]), reverse=True)
    return items


def query_task_logs(board_dir: pathlib.Path, task_id: str, file_name: str = "", tail: int = DEFAULT_TAIL_LINES) -> tuple[int, dict]:
    if not task_id or not TASK_ID_RE.match(task_id) or ".." in task_id or task_id in (".", ".."):
        return 400, {"ok": False, "error": "invalid_id"}

    if file_name and ("/" in file_name or "\\" in file_name or ".." in file_name):
        return 400, {"ok": False, "error": "invalid_file"}

    tail = max(1, min(MAX_TAIL_LINES, tail))
    discovered = _discover_task_logs(board_dir, task_id)
    by_name = {name: (path, st) for name, path, st in discovered}

    files_meta = [
        {
            "name": name,
            "size_bytes": st.st_size,
            "mtime": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%H:%M:%S"),
        }
        for name, _, st in discovered[:24]
    ]

    if file_name:
        if file_name not in by_name:
            return 400, {"ok": False, "error": "invalid_file"}
        active_name = file_name
    elif discovered:
        nonempty_logs = [n for n, _, s in discovered if n.lower().endswith(".log") and s.st_size > 0]
        nonempty_jsons = [n for n, _, s in discovered if n.lower().endswith(".json") and s.st_size > 0]
        any_logs = [n for n, _, _ in discovered if n.lower().endswith(".log")]
        if nonempty_logs:
            active_name = nonempty_logs[0]
        elif nonempty_jsons:
            active_name = nonempty_jsons[0]
        elif any_logs:
            active_name = any_logs[0]
        else:
            active_name = discovered[0][0]
    else:
        return 200, {
            "ok": True,
            "id": task_id,
            "files": [],
            "active_file": None,
            "truncated": False,
            "lines": [],
            "updated_at": datetime.datetime.now().strftime("%H:%M:%S"),
        }

    target_path, _ = by_name[active_name]
    try:
        lines, truncated = _read_log_tail(target_path, tail)
    except OSError as exc:
        return 500, {"ok": False, "error": str(exc)}

    return 200, {
        "ok": True,
        "id": task_id,
        "files": files_meta,
        "active_file": active_name,
        "truncated": truncated,
        "lines": lines,
        "updated_at": datetime.datetime.now().strftime("%H:%M:%S"),
    }


def _stem_matches_task_id(stem_lower: str, prefix: str, id_lower: str) -> bool:
    if prefix:
        if not stem_lower.startswith(prefix):
            return False
        rest = stem_lower[len(prefix) :]
    else:
        rest = stem_lower
    return (
        rest == id_lower
        or rest.startswith(f"{id_lower}_")
        or rest.startswith(f"{id_lower}-")
        or rest.startswith(f"{id_lower}.")
    )


def _discover_task_report(
    board_path: pathlib.Path,
    task_id: str,
) -> tuple[str | None, pathlib.Path | None, os.stat_result | None]:
    """Safely discover the best .md report (or fallback brief) strictly inside <board_dir>."""
    root = board_path.parent.resolve()
    board_resolved = board_path.resolve() if board_path.exists() else None
    id_lower = task_id.lower()

    def _safe_md_file(cand: pathlib.Path) -> tuple[pathlib.Path, os.stat_result] | None:
        try:
            resolved = cand.resolve()
            if not resolved.is_relative_to(root):
                return None
            if resolved.suffix.lower() != ".md" or not resolved.is_file():
                return None
            if board_resolved is not None and resolved == board_resolved:
                return None
            return resolved, resolved.stat()
        except OSError:
            return None

    # 1. Explicit .md path mentioned in that row's Output / Notes column in BOARD.md
    note_report_hits: list[tuple[pathlib.Path, os.stat_result]] = []
    note_brief_hits: list[tuple[pathlib.Path, os.stat_result]] = []
    try:
        if board_path.is_file():
            md_text = board_path.read_text(encoding="utf-8", errors="replace")
            _, rows = render_board.parse_board_rows(md_text)
            for row in rows:
                if str(row.get("id", "")).strip().lower() != id_lower:
                    continue
                notes_blob = f"{row.get('notes', '')} {row.get('notes_raw', '')}"
                for m in MD_PATH_MENTION_RE.finditer(notes_blob):
                    raw_ref = m.group(1).strip()
                    if not raw_ref or ".." in raw_ref or raw_ref.startswith("/"):
                        continue
                    rel_candidates = [root / raw_ref]
                    parts = pathlib.Path(raw_ref).parts
                    if len(parts) > 1 and parts[0].lower() == root.name.lower():
                        rel_candidates.append(root / pathlib.Path(*parts[1:]))
                    rel_candidates.append(root / pathlib.Path(raw_ref).name)
                    for cand in rel_candidates:
                        hit = _safe_md_file(cand)
                        if hit is not None:
                            if hit[0].name.lower().startswith("brief_"):
                                note_brief_hits.append(hit)
                            else:
                                note_report_hits.append(hit)
                            break
                break
    except OSError:
        pass

    if note_report_hits:
        note_report_hits.sort(key=lambda item: (item[1].st_mtime_ns, item[0].name), reverse=True)
        return "report", note_report_hits[0][0], note_report_hits[0][1]

    # 2. Generic report files in <board_dir> and <board_dir>/reports/
    report_hits: dict[str, tuple[pathlib.Path, os.stat_result]] = {}
    brief_hits: dict[str, tuple[pathlib.Path, os.stat_result]] = {}

    def _collect(bucket: dict[str, tuple[pathlib.Path, os.stat_result]], cand: pathlib.Path) -> None:
        hit = _safe_md_file(cand)
        if hit is None:
            return
        key = str(hit[0])
        prev = bucket.get(key)
        if prev is None or hit[1].st_mtime_ns > prev[1].st_mtime_ns:
            bucket[key] = hit

    if root.is_dir():
        try:
            for entry in root.iterdir():
                nl = entry.name.lower()
                if not nl.endswith(".md"):
                    continue
                stem = nl[:-3]
                if _stem_matches_task_id(stem, "report_", id_lower) or _stem_matches_task_id(stem, "out_", id_lower):
                    _collect(report_hits, entry)
                elif _stem_matches_task_id(stem, "brief_", id_lower):
                    _collect(brief_hits, entry)
        except OSError:
            pass

    reports_dir = root / "reports"
    if reports_dir.is_dir():
        try:
            for entry in reports_dir.iterdir():
                nl = entry.name.lower()
                if not nl.endswith(".md"):
                    continue
                stem = nl[:-3]
                if (
                    _stem_matches_task_id(stem, "", id_lower)
                    or _stem_matches_task_id(stem, "report_", id_lower)
                    or _stem_matches_task_id(stem, "out_", id_lower)
                ):
                    _collect(report_hits, entry)
        except OSError:
            pass

    if report_hits:
        best = max(report_hits.values(), key=lambda item: (item[1].st_mtime_ns, item[0].name))
        return "report", best[0], best[1]

    # 3. Fallback to brief_<id_lower>*.md (or notes-referenced brief / briefs/<id>*.md)
    for hit in note_brief_hits:
        brief_hits[str(hit[0])] = hit
    briefs_dir = root / "briefs"
    if briefs_dir.is_dir():
        try:
            for entry in briefs_dir.iterdir():
                nl = entry.name.lower()
                if not nl.endswith(".md"):
                    continue
                stem = nl[:-3]
                if _stem_matches_task_id(stem, "", id_lower) or _stem_matches_task_id(stem, "brief_", id_lower):
                    _collect(brief_hits, entry)
        except OSError:
            pass

    if brief_hits:
        best = max(brief_hits.values(), key=lambda item: (item[1].st_mtime_ns, item[0].name))
        return "brief", best[0], best[1]

    return None, None, None


def query_task_report(board_path: pathlib.Path, task_id: str) -> tuple[int, dict]:
    if not task_id or not TASK_ID_RE.match(task_id) or ".." in task_id or task_id in (".", ".."):
        return 400, {"ok": False, "error": "invalid_id"}

    kind, target_path, st = _discover_task_report(board_path, task_id)
    if target_path is None or st is None:
        return 200, {
            "ok": True,
            "id": task_id,
            "kind": None,
            "filename": None,
            "size_bytes": 0,
            "truncated": False,
            "markdown": "",
            "updated_at": datetime.datetime.now().strftime("%H:%M:%S"),
        }

    try:
        with target_path.open("rb") as fh:
            raw = fh.read(MAX_REPORT_BYTES + 1)
    except OSError as exc:
        return 500, {"ok": False, "error": str(exc)}

    truncated = len(raw) > MAX_REPORT_BYTES
    if truncated:
        raw = raw[:MAX_REPORT_BYTES]
    markdown_text = raw.decode("utf-8", errors="replace")

    return 200, {
        "ok": True,
        "id": task_id,
        "kind": kind,
        "filename": target_path.name,
        "size_bytes": st.st_size,
        "truncated": truncated,
        "markdown": markdown_text,
        "updated_at": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%H:%M:%S"),
    }


class BoardHub:
    """Watches BOARD.md + board_archived.json + OTA/release JSON and broadcasts JSON snapshots to SSE subscribers."""

    def __init__(
        self,
        board_path: pathlib.Path,
        ota_arg: str | None = None,
        out_html: pathlib.Path | None = None,
        repo_specs: list[str] | None = None,
        title: str = "",
        poll_interval: float = 0.7,
    ) -> None:
        self.board_path = board_path
        self.archive_path = render_board.resolve_archive_path(board_path)
        self.ota_arg = ota_arg or None
        self.out_html = out_html
        self.repo_specs = list(repo_specs or [])
        self.title = title
        self.poll_interval = max(0.25, poll_interval)
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._subscribers: set[queue.Queue[str]] = set()
        self._last_sig: tuple | None = None
        self._state: dict = {}
        self._state_json: str = "{}"
        # Cache HTML template in memory at startup so active worker edits never cause mid-edit flicker;
        # restart serve_board.py explicitly to pick up updated templates.
        self._template_path = render_board.template_path()
        self._template_html = self._template_path.read_text(encoding="utf-8")
        self._template_loaded_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.refresh(force=True, broadcast=False)
        self._watcher = threading.Thread(target=self._watch_loop, name="board-watcher", daemon=True)
        self._watcher.start()

    def _file_sig(self, p: pathlib.Path | None) -> tuple | None:
        if p is None:
            return None
        try:
            st = p.stat()
            return (str(p), st.st_mtime_ns, st.st_size)
        except OSError:
            return (str(p), None, None)

    def _current_sig(self) -> tuple:
        ota_path = render_board.resolve_ota_path(self.ota_arg, self.board_path, self.out_html)
        qr_path: pathlib.Path | None = None
        if ota_path and ota_path.is_file():
            try:
                raw = json.loads(ota_path.read_text(encoding="utf-8"))
                qr_spec = str(raw.get("qr_png") or raw.get("qrPng") or raw.get("qr_path") or "").strip()
                if qr_spec and not qr_spec.startswith("data:image/"):
                    cand = pathlib.Path(qr_spec).expanduser()
                    if not cand.is_absolute():
                        cand = ota_path.parent / cand
                    qr_path = cand
            except Exception:
                pass
        return (
            self._file_sig(self.board_path),
            self._file_sig(self.archive_path),
            self._file_sig(ota_path),
            self._file_sig(qr_path),
        )

    def _sync_optional_static_html(self) -> None:
        if not self.out_html:
            return
        try:
            render_board.sync_board(
                board_path=self.board_path,
                html_path=self.out_html,
                repo_specs=self.repo_specs,
                sort_md=False,
                ota_path=self.ota_arg,
                refresh_template=False,
                title=self.title,
            )
        except Exception:
            pass

    def refresh(self, force: bool = False, broadcast: bool = True) -> bool:
        sig = self._current_sig()
        if not force and sig == self._last_sig:
            return False
        state = render_board.build_board_state(
            board_path=self.board_path,
            html_path=self.out_html,
            repo_specs=self.repo_specs,
            sort_md=False,
            ota_path=self.ota_arg,
            title=self.title,
        )
        payload_json = json.dumps(state, ensure_ascii=False)
        with self._lock:
            prev_hash = self._state.get("hash")
            self._last_sig = sig
            self._state = state
            self._state_json = payload_json
            changed = (state.get("hash") != prev_hash)
            subs = list(self._subscribers) if (broadcast and (changed or force)) else []
        for q in subs:
            try:
                q.put_nowait(payload_json)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(payload_json)
                except Exception:
                    pass
        return changed

    def archive(self, ids: list[str] | None = None, all_ready: bool = False) -> dict:
        res = render_board.mutate_archived_store(
            self.board_path,
            add_ids=ids,
            all_ready=all_ready,
        )
        self.refresh(force=True, broadcast=True)
        self._sync_optional_static_html()
        state, _ = self.snapshot()
        return {
            "ok": True,
            "archived_ids": res["archived_ids"],
            "added": res["added"],
            "counts": state.get("counts", {}),
            "hash": state.get("hash", ""),
        }

    def unarchive(self, ids: list[str]) -> dict:
        res = render_board.mutate_archived_store(
            self.board_path,
            remove_ids=ids,
        )
        self.refresh(force=True, broadcast=True)
        self._sync_optional_static_html()
        state, _ = self.snapshot()
        return {
            "ok": True,
            "archived_ids": res["archived_ids"],
            "removed": res["removed"],
            "counts": state.get("counts", {}),
            "hash": state.get("hash", ""),
        }

    def _watch_loop(self) -> None:
        while not self._stop_event.wait(self.poll_interval):
            try:
                self.refresh(force=False, broadcast=True)
            except Exception:
                pass

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait("")
            except Exception:
                pass

    def snapshot(self) -> tuple[dict, str]:
        self.refresh(force=False, broadcast=True)
        with self._lock:
            return self._state, self._state_json

    def render_index_html(self) -> str:
        state, _ = self.snapshot()
        return render_board.inject_html(self._template_html, state, live_mode=True)

    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=8)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def client_count(self) -> int:
        with self._lock:
            return len(self._subscribers)


class CosmicBoardHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[http.server.BaseHTTPRequestHandler],
        hub: BoardHub,
    ) -> None:
        self.hub = hub
        super().__init__(server_address, handler_cls)


class CosmicBoardHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _send_bytes(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, data: dict) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", body)

    def _read_json_body(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if length <= 0:
            return {}
        if length > 262144:
            return None
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        hub: BoardHub = self.server.hub  # type: ignore[attr-defined]

        if path in ("/", "/index.html", "/board.html"):
            try:
                html = hub.render_index_html().encode("utf-8")
                self._send_bytes(200, "text/html; charset=utf-8", html)
            except Exception as exc:
                self._send_bytes(500, "text/plain; charset=utf-8", f"Render error: {exc}\n".encode("utf-8"))
            return

        if path == "/api/state":
            _, payload_json = hub.snapshot()
            self._send_bytes(200, "application/json; charset=utf-8", payload_json.encode("utf-8"))
            return

        if path == "/api/logs":
            qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
            task_id = (qs.get("id") or [""])[0].strip()
            file_name = (qs.get("file") or [""])[0].strip()
            tail_raw = (qs.get("tail") or [str(DEFAULT_TAIL_LINES)])[0].strip()
            try:
                tail_n = int(tail_raw)
            except ValueError:
                tail_n = DEFAULT_TAIL_LINES
            status, payload = query_task_logs(hub.board_path.parent, task_id, file_name=file_name, tail=tail_n)
            self._send_json(status, payload)
            return

        if path == "/api/report":
            qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
            task_id = (qs.get("id") or [""])[0].strip()
            status, payload = query_task_report(hub.board_path, task_id)
            self._send_json(status, payload)
            return

        if path == "/health":
            state, _ = hub.snapshot()
            host, port = self.server.server_address[:2]
            self._send_json(
                200,
                {
                    "ok": True,
                    "host": host,
                    "port": port,
                    "board": str(hub.board_path),
                    "archive": str(hub.archive_path),
                    "hash": state.get("hash", ""),
                    "counts": state.get("counts", {}),
                    "clients": hub.client_count(),
                    "template_cached": True,
                    "template_loaded_at": hub._template_loaded_at,
                },
            )
            return

        if path == "/events":
            self._handle_sse(hub)
            return

        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            return

        self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        hub: BoardHub = self.server.hub  # type: ignore[attr-defined]

        if path == "/api/archive":
            body = self._read_json_body()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid_json"})
                return
            ids = body.get("ids")
            all_ready = bool(body.get("all_ready") or body.get("allReady"))
            if ids is not None and not isinstance(ids, list):
                self._send_json(400, {"ok": False, "error": "ids_must_be_list"})
                return
            if not all_ready and not ids:
                self._send_json(400, {"ok": False, "error": "missing_ids_or_all_ready"})
                return
            try:
                res = hub.archive(ids=[str(x) for x in (ids or [])], all_ready=all_ready)
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        if path == "/api/unarchive":
            body = self._read_json_body()
            if body is None:
                self._send_json(400, {"ok": False, "error": "invalid_json"})
                return
            ids = body.get("ids")
            if not isinstance(ids, list) or not ids:
                self._send_json(400, {"ok": False, "error": "missing_ids"})
                return
            try:
                res = hub.unarchive(ids=[str(x) for x in ids])
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        self._send_json(404, {"error": "not_found"})

    def _handle_sse(self, hub: BoardHub) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        sub_q = hub.subscribe()
        try:
            _, initial_json = hub.snapshot()
            self.wfile.write(f"retry: 2000\nevent: state\ndata: {initial_json}\n\n".encode("utf-8"))
            self.wfile.flush()

            while not hub._stop_event.is_set():
                try:
                    msg = sub_q.get(timeout=20.0)
                except queue.Empty:
                    self.wfile.write(f": heartbeat {int(time.time())}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    continue
                if not msg:
                    break
                self.wfile.write(f"event: state\ndata: {msg}\n\n".encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            hub.unsubscribe(sub_q)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Zero-dependency local HTTP + SSE zero-reload live server for Cosmic Board."
    )
    ap.add_argument("--board", required=True, help="Path to BOARD.md")
    ap.add_argument("--ota", default="", help="Optional path to ota_latest.json or release_latest.json")
    ap.add_argument("--out", "--html", dest="out", default="", help="Optional static board.html to refresh on archive")
    ap.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    ap.add_argument("--port", type=int, default=4177, help="Bind port (default: 4177)")
    ap.add_argument("--title", default="", help="Optional custom board title")
    ap.add_argument("--repo", action="append", default=[], help="Optional label=path git repo HEAD summary")
    ap.add_argument("--interval", type=float, default=0.7, help="File watch poll interval in seconds (default: 0.7)")
    args = ap.parse_args()

    board_path = pathlib.Path(args.board).expanduser().resolve()
    out_html = pathlib.Path(args.out).expanduser().resolve() if args.out else None
    hub = BoardHub(
        board_path=board_path,
        ota_arg=args.ota or None,
        out_html=out_html,
        repo_specs=args.repo,
        title=args.title.strip(),
        poll_interval=args.interval,
    )
    httpd = CosmicBoardHTTPServer((args.host, args.port), CosmicBoardHandler, hub)

    def _shutdown(_signum: int, _frame: object) -> None:
        hub.stop()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    actual_port = httpd.server_address[1]
    print(f"COSMIC_BOARD_LIVE http://{args.host}:{actual_port} (board={board_path})", flush=True)
    try:
        httpd.serve_forever()
    finally:
        hub.stop()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
