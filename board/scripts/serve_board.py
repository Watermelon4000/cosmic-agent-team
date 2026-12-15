#!/usr/bin/env python3
"""Zero-dependency local HTTP + Server-Sent Events (SSE) live server for Cosmic Board."""

from __future__ import annotations

import argparse
import http.server
import json
import pathlib
import queue
import signal
import sys
import threading
import time
import urllib.parse

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import render_board  # noqa: E402


class BoardHub:
    """Watches BOARD.md + OTA/release JSON and broadcasts JSON snapshots to SSE subscribers."""

    def __init__(
        self,
        board_path: pathlib.Path,
        ota_arg: str | None = None,
        repo_specs: list[str] | None = None,
        title: str = "",
        poll_interval: float = 0.7,
    ) -> None:
        self.board_path = board_path
        self.ota_arg = ota_arg or None
        self.repo_specs = list(repo_specs or [])
        self.title = title
        self.poll_interval = max(0.25, poll_interval)
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._subscribers: set[queue.Queue[str]] = set()
        self._last_sig: tuple | None = None
        self._state: dict = {}
        self._state_json: str = "{}"
        self.refresh(force=True)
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
        ota_path = render_board.resolve_ota_path(self.ota_arg, self.board_path, None)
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
            self._file_sig(ota_path),
            self._file_sig(qr_path),
        )

    def refresh(self, force: bool = False) -> bool:
        sig = self._current_sig()
        if not force and sig == self._last_sig:
            return False
        state = render_board.build_board_state(
            board_path=self.board_path,
            html_path=None,
            repo_specs=self.repo_specs,
            sort_md=False,
            ota_path=self.ota_arg,
            title=self.title,
        )
        payload_json = json.dumps(state, ensure_ascii=False)
        changed = False
        with self._lock:
            prev_hash = self._state.get("hash")
            self._last_sig = sig
            self._state = state
            self._state_json = payload_json
            changed = force or (state.get("hash") != prev_hash)
            subs = list(self._subscribers) if (not force and changed) else []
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

    def _watch_loop(self) -> None:
        while not self._stop_event.wait(self.poll_interval):
            try:
                self.refresh(force=False)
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
        self.refresh(force=False)
        with self._lock:
            return self._state, self._state_json

    def render_index_html(self) -> str:
        state, _ = self.snapshot()
        tpl = render_board.template_path()
        html = tpl.read_text(encoding="utf-8")
        return render_board.inject_html(html, state, live_mode=True)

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

        if path == "/health":
            state, _ = hub.snapshot()
            host, port = self.server.server_address[:2]
            body = json.dumps(
                {
                    "ok": True,
                    "host": host,
                    "port": port,
                    "board": str(hub.board_path),
                    "hash": state.get("hash", ""),
                    "clients": hub.client_count(),
                },
                ensure_ascii=False,
            ).encode("utf-8")
            self._send_bytes(200, "application/json; charset=utf-8", body)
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

        self._send_bytes(404, "application/json; charset=utf-8", b'{"error":"not_found"}')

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
    ap.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    ap.add_argument("--port", type=int, default=4177, help="Bind port (default: 4177)")
    ap.add_argument("--title", default="", help="Optional custom board title")
    ap.add_argument("--repo", action="append", default=[], help="Optional label=path git repo HEAD summary")
    ap.add_argument("--interval", type=float, default=0.7, help="File watch poll interval in seconds (default: 0.7)")
    args = ap.parse_args()

    board_path = pathlib.Path(args.board).expanduser().resolve()
    hub = BoardHub(
        board_path=board_path,
        ota_arg=args.ota or None,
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
