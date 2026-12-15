#!/usr/bin/env python3
"""Sort BOARD.md (Blocked -> Active -> Waiting -> Done), parse dependencies & OTA/release JSON, and inject into board.html."""

from __future__ import annotations

import argparse
import base64
import datetime
import fcntl
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import uuid

START_MARKER = "/*__BOARD_DATA_START__*/"
END_MARKER = "/*__BOARD_DATA_END__*/"
LIVE_START_MARKER = "/*__COSMOS_LIVE_MODE_START__*/"
LIVE_END_MARKER = "/*__COSMOS_LIVE_MODE_END__*/"

ACTIVE_PREFIXES = (
    "RUNNING",
    "VERIFYING",
    "REVIEWING",
    "MERGING",
    "FIXING",
    "FINALIZING",
    "TIMEOUT_RESUME",
    "IN_PROGRESS",
)
BLOCKED_PREFIXES = ("BLOCKED", "FAILED", "ERROR", "PARTIAL")
WAITING_PREFIXES = ("WAITING", "QUEUED", "PENDING", "WAIT")
DONE_PREFIXES = ("DONE", "COMPLETED", "MERGED", "SKIPPED")

WORKER_ID_RE = r"(?:[A-Z]{1,3}-)?[A-Z]\d+(?:-[A-Za-z0-9]+)?"
DEP_TRIGGER_RE = re.compile(
    rf"(?:等待|依赖|前置|after|queued\s+behind|waiting\s+(?:on|for)|blocked\s+(?:by|on)|depends(?:\s+on)?)"
    rf"\s*[:：=]?\s*"
    rf"((?:`?{WORKER_ID_RE}`?)(?:\s*(?:\+|,|，|、|/|&|\band\b|和|与)\s*`?{WORKER_ID_RE}`?)*)",
    re.IGNORECASE,
)
DEP_TOKEN_RE = re.compile(rf"\b({WORKER_ID_RE})\b")


def classify_status(raw_status: str) -> tuple[str, str, str]:
    """Return (group, badge_label, time_str)."""
    s = raw_status.strip()
    m_code = re.match(r"^([A-Za-z0-9_-]+)", s)
    code = (m_code.group(1) if m_code else s).upper()
    m_time = re.findall(r"\((\d{2}:\d{2})\)", s)
    time_str = m_time[-1] if m_time else ""
    if any(code.startswith(p) for p in BLOCKED_PREFIXES):
        return ("blocked", code, time_str)
    if any(code.startswith(p) for p in ACTIVE_PREFIXES):
        return ("active", code, time_str)
    if any(code.startswith(p) for p in WAITING_PREFIXES):
        return ("waiting", code, time_str)
    if any(code.startswith(p) for p in DONE_PREFIXES):
        return ("done", "DONE", time_str)
    return ("active", code or "ACTIVE", time_str)


def strip_backticks(s: str) -> str:
    return re.sub(r"`([^`]+)`", r"\1", s).strip()


def infer_project(job_id: str, task: str, target: str) -> str:
    """Infer a concise generic project label from target or task without private hardcoding."""
    clean_target = strip_backticks(target)
    if clean_target and clean_target != "-":
        first = clean_target.split()[0]
        first = first.split("@", 1)[0]
        leaf = first.rstrip("/").split("/")[-1]
        if leaf and leaf not in (".", "..", "-"):
            return leaf[:24]
    blob = f"{job_id} {task}".lower()
    if any(k in blob for k in ("xcode", "ios", "swift", "iphone", "ipad")):
        return "iOS"
    if any(k in blob for k in ("web", "html", "css", "webgl", "frontend", "site")):
        return "Web"
    if any(k in blob for k in ("skill", "dispatch", "board", "server", "sse", "infra", "ci")):
        return "Infra"
    if any(k in blob for k in ("docs", "readme", "guide", "research", "audit")):
        return "Research"
    return "General"


def extract_dependencies(row_id: str, *texts: str) -> list[str]:
    """Parse predecessor worker IDs from dependency hints like '等待 W31 + W34', 'after W32', 'queued behind W32'."""
    deps: list[str] = []
    seen: set[str] = set()
    self_upper = row_id.strip().upper()
    for text in texts:
        if not text:
            continue
        clean = strip_backticks(text)
        for m in DEP_TRIGGER_RE.finditer(clean):
            clause = m.group(1)
            for tok in DEP_TOKEN_RE.findall(clause):
                if tok.upper() == self_upper:
                    continue
                if tok not in seen:
                    seen.add(tok)
                    deps.append(tok)
    return deps


def parse_board_rows(md_text: str) -> tuple[list[str], list[dict]]:
    lines = md_text.splitlines()
    header_lines: list[str] = []
    rows: list[dict] = []
    in_table = False
    for line in lines:
        if line.startswith("| ID |"):
            in_table = True
            header_lines.append(line)
            continue
        if in_table and line.startswith("| :---"):
            header_lines.append(line)
            continue
        if in_table and line.startswith("|"):
            parts = [p.strip() for p in line.split("|")]
            if len(parts) >= 7:
                job_id, task, model, target, status, notes = parts[1:7]
                group, badge, time_str = classify_status(status)
                clean_task = strip_backticks(task)
                clean_target = strip_backticks(target)
                clean_notes = strip_backticks(notes)
                depends_on = extract_dependencies(job_id, clean_notes, clean_target, clean_task)
                rows.append(
                    {
                        "id": job_id,
                        "task": clean_task,
                        "task_raw": task,
                        "model": strip_backticks(model),
                        "model_raw": model,
                        "target": clean_target,
                        "target_raw": target,
                        "status_raw": status,
                        "group": group,
                        "badge": badge,
                        "time": time_str,
                        "notes": clean_notes,
                        "notes_raw": notes,
                        "project": infer_project(job_id, clean_task, clean_target),
                        "dependsOn": depends_on,
                    }
                )
        elif not in_table:
            header_lines.append(line)
    return header_lines, rows


def sort_rows(rows: list[dict]) -> list[dict]:
    order = {"blocked": 0, "active": 1, "waiting": 2, "done": 3}
    indexed = list(enumerate(rows))
    indexed.sort(key=lambda pair: (order.get(pair[1]["group"], 1), pair[0]))
    return [r for _, r in indexed]


def get_git_head(repo_path: str) -> str:
    try:
        out = subprocess.check_output(
            ["git", "-C", repo_path, "log", "-1", "--format=%h · %s"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
        ).strip()
        return out[:90]
    except Exception:
        return ""


def default_html_path(board_path: pathlib.Path) -> pathlib.Path:
    if board_path.parent.name == "scratch":
        return board_path.parent.parent / "board.html"
    return board_path.parent / "board.html"


def resolve_ota_path(
    ota_arg: str | pathlib.Path | None,
    board_path: pathlib.Path,
    html_path: pathlib.Path | None = None,
) -> pathlib.Path | None:
    if ota_arg:
        p = pathlib.Path(ota_arg).expanduser().resolve()
        return p if p.is_file() else None
    search_dirs: list[pathlib.Path] = [board_path.parent]
    if html_path is not None and html_path.parent not in search_dirs:
        search_dirs.append(html_path.parent)
    if board_path.parent.name == "scratch" and board_path.parent.parent not in search_dirs:
        search_dirs.append(board_path.parent.parent)
    for d in search_dirs:
        for fname in ("ota_latest.json", "release_latest.json"):
            cand = d / fname
            if cand.is_file():
                return cand
    return None


def _encode_qr_data_uri(
    qr_spec: str,
    search_dirs: list[pathlib.Path],
) -> str:
    spec = qr_spec.strip()
    if not spec:
        return ""
    if spec.startswith("data:image/"):
        return spec
    raw_path = pathlib.Path(spec).expanduser()
    candidates = [raw_path] if raw_path.is_absolute() else [d / raw_path for d in search_dirs]
    for cand in candidates:
        if cand.is_file():
            b64 = base64.b64encode(cand.read_bytes()).decode("ascii")
            suffix = cand.suffix.lower()
            mime = "image/svg+xml" if suffix == ".svg" else ("image/jpeg" if suffix in (".jpg", ".jpeg") else "image/png")
            return f"data:{mime};base64,{b64}"
    return ""


def _format_size_mb(raw_size: object) -> str:
    if raw_size is None:
        return ""
    s = str(raw_size).strip()
    if not s:
        return ""
    if any(u in s.lower() for u in ("mb", "gb", "kb")):
        return s
    return f"{s} MB"


def load_ota_payload(
    ota_arg: str | pathlib.Path | None,
    board_path: pathlib.Path,
    html_path: pathlib.Path | None = None,
) -> dict | None:
    ota_path = resolve_ota_path(ota_arg, board_path, html_path)
    if not ota_path:
        return None
    try:
        raw_text = ota_path.read_text(encoding="utf-8").strip()
        if not raw_text:
            return None
        raw = json.loads(raw_text)
    except Exception:
        return None
    if not isinstance(raw, dict) or not raw:
        return None

    page_url = str(raw.get("page_url") or raw.get("pageUrl") or raw.get("install_url") or raw.get("url") or "").strip()
    qr_data_uri = str(raw.get("qr_data_uri") or raw.get("qrDataUri") or "").strip()
    if not qr_data_uri:
        qr_spec = str(raw.get("qr_png") or raw.get("qrPng") or raw.get("qr_path") or "").strip()
        search_dirs = [ota_path.parent, board_path.parent]
        if html_path is not None:
            search_dirs.append(html_path.parent)
        qr_data_uri = _encode_qr_data_uri(qr_spec, search_dirs)
    if not page_url and not qr_data_uri:
        return None

    app_name = str(raw.get("app_name") or raw.get("appName") or raw.get("app") or "").strip()
    title = str(raw.get("title") or "").strip()
    version = str(raw.get("version") or "").strip()
    build = str(raw.get("build") or "").strip()
    if not title:
        ver_part = f"{version}" if version else ""
        bld_part = f" ({build})" if build else ""
        prefix = f"{app_name} " if app_name else ""
        title = f"{prefix}{ver_part}{bld_part}".strip()

    raw_sha = str(
        raw.get("sha256_prefix")
        or raw.get("sha256Prefix")
        or raw.get("sha256")
        or raw.get("ipa_sha256")
        or ""
    ).strip()
    sha256_prefix = raw_sha[:12] if raw_sha else ""

    return {
        "title": title or "Remote Install Build",
        "appName": app_name,
        "version": version,
        "build": build,
        "commit": str(raw.get("commit") or "").strip(),
        "sizeMb": _format_size_mb(raw.get("size_mb") or raw.get("sizeMb") or raw.get("size")),
        "sha256Prefix": sha256_prefix,
        "pageUrl": page_url,
        "manifestUrl": str(raw.get("manifest_url") or raw.get("manifestUrl") or "").strip(),
        "expiresAt": str(raw.get("expires_at") or raw.get("expiresAt") or "").strip(),
        "publishedAt": str(raw.get("published_at") or raw.get("publishedAt") or "").strip(),
        "notes": str(raw.get("notes") or "").strip(),
        "verified": bool(raw.get("verified", True)),
        "qrDataUri": qr_data_uri,
    }


def _compute_state_hash(tasks: list[dict], edges: list[dict], ota: dict | None, repos: dict[str, str], title: str) -> str:
    canonical = json.dumps(
        {"title": title, "tasks": tasks, "edges": edges, "ota": ota, "repos": repos},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def build_board_state(
    board_path: pathlib.Path,
    html_path: pathlib.Path | None = None,
    repo_specs: list[str] | None = None,
    sort_md: bool = False,
    ota_path: str | pathlib.Path | None = None,
    title: str = "",
) -> dict:
    """Shared parser used by both render_board.py (static HTML) and serve_board.py (live SSE)."""
    if sort_md:
        board_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = board_path.with_suffix(board_path.suffix + ".lock")
        with open(lock_path, "w", encoding="utf-8") as lockf:
            fcntl.flock(lockf, fcntl.LOCK_EX)
            try:
                text = board_path.read_text(encoding="utf-8") if board_path.exists() else ""
                header_lines, rows = parse_board_rows(text)
                sorted_rows = sort_rows(rows)
                if header_lines and sorted_rows:
                    rebuilt = list(header_lines)
                    for r in sorted_rows:
                        rebuilt.append(
                            f"| {r['id']} | {r['task_raw']} | {r['model_raw']} | {r['target_raw']} | {r['status_raw']} | {r['notes_raw']} |"
                        )
                    new_md = "\n".join(rebuilt) + "\n"
                    if new_md != text:
                        board_path.write_text(new_md, encoding="utf-8")
            finally:
                fcntl.flock(lockf, fcntl.LOCK_UN)
    else:
        text = board_path.read_text(encoding="utf-8") if board_path.exists() else ""
        _, rows = parse_board_rows(text)
        sorted_rows = sort_rows(rows)

    repos: dict[str, str] = {}
    for spec in repo_specs or []:
        if "=" not in spec:
            continue
        label, path = spec.split("=", 1)
        label = label.strip()
        path = path.strip()
        if label and path:
            head = get_git_head(path)
            if head:
                repos[label] = head

    ota_payload = load_ota_payload(ota_path, board_path, html_path)

    tasks = [
        {
            "id": r["id"],
            "task": r["task"],
            "model": r["model"],
            "target": r["target"],
            "statusRaw": r["status_raw"],
            "group": r["group"],
            "badge": r["badge"],
            "time": r["time"],
            "notes": r["notes"],
            "project": r["project"],
            "dependsOn": r["dependsOn"],
        }
        for r in sorted_rows
    ]

    known_ids = {t["id"] for t in tasks}
    edges: list[dict] = []
    seen_edges: set[tuple[str, str]] = set()
    for t in tasks:
        for dep in t["dependsOn"]:
            if dep in known_ids and (dep, t["id"]) not in seen_edges:
                seen_edges.add((dep, t["id"]))
                edges.append(
                    {
                        "from": dep,
                        "to": t["id"],
                        "kind": "queue" if t["group"] == "waiting" else "dep",
                    }
                )

    counts = {
        "total": len(tasks),
        "blocked": sum(1 for t in tasks if t["group"] == "blocked"),
        "active": sum(1 for t in tasks if t["group"] == "active"),
        "waiting": sum(1 for t in tasks if t["group"] == "waiting"),
        "done": sum(1 for t in tasks if t["group"] == "done"),
    }

    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    state_hash = _compute_state_hash(tasks, edges, ota_payload, repos, title)

    return {
        "title": title,
        "updatedAt": now_str,
        "updated_at": now_str,
        "hash": state_hash,
        "counts": counts,
        "repos": repos,
        "ota": ota_payload,
        "tasks": tasks,
        "nodes": tasks,
        "edges": edges,
    }


def template_path() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parent.parent / "templates" / "board_template.html"


def inject_html(html: str, payload: dict, live_mode: bool = False) -> str:
    out = html
    if START_MARKER in out and END_MARKER in out:
        pre = out.split(START_MARKER, 1)[0]
        post = out.split(END_MARKER, 1)[1]
        data_js = json.dumps(payload, ensure_ascii=False)
        out = f"{pre}{START_MARKER}{data_js}{END_MARKER}{post}"
    if LIVE_START_MARKER in out and LIVE_END_MARKER in out:
        pre = out.split(LIVE_START_MARKER, 1)[0]
        post = out.split(LIVE_END_MARKER, 1)[1]
        out = f"{pre}{LIVE_START_MARKER}{'true' if live_mode else 'false'}{LIVE_END_MARKER}{post}"
    return out


def sync_board(
    board_path: pathlib.Path,
    html_path: pathlib.Path,
    repo_specs: list[str],
    sort_md: bool = True,
    ota_path: str | pathlib.Path | None = None,
    refresh_template: bool = False,
    title: str = "",
) -> dict:
    payload = build_board_state(
        board_path=board_path,
        html_path=html_path,
        repo_specs=repo_specs,
        sort_md=sort_md,
        ota_path=ota_path,
        title=title,
    )

    tpl = template_path()
    html = ""
    if (refresh_template or not html_path.exists()) and tpl.is_file():
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html = tpl.read_text(encoding="utf-8")
    elif html_path.exists():
        html = html_path.read_text(encoding="utf-8")

    if html and START_MARKER in html and END_MARKER in html:
        new_html = inject_html(html, payload, live_mode=False)
        tmp = html_path.with_name(f".{html_path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
        try:
            tmp.write_text(new_html, encoding="utf-8")
            tmp.replace(html_path)
        finally:
            tmp.unlink(missing_ok=True)
    return payload


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Sort BOARD.md (Blocked -> Active -> Waiting -> Done) and inject JSON into board.html."
    )
    ap.add_argument("--board", default="BOARD.md", help="Path to BOARD.md (default: ./BOARD.md)")
    ap.add_argument(
        "--html",
        "--out",
        dest="html",
        default="",
        help="Path to board.html (default: ../board.html if inside scratch/ else ./board.html)",
    )
    ap.add_argument("--repo", action="append", default=[], help="Optional label=path git repo to embed HEAD summary")
    ap.add_argument(
        "--ota",
        default="",
        help="Optional path to ota_latest.json / release_latest.json (auto-detected next to BOARD.md/board.html if omitted)",
    )
    ap.add_argument("--title", default="", help="Optional custom board title displayed in header")
    ap.add_argument("--no-sort", action="store_true", help="Do not rewrite BOARD.md row order")
    ap.add_argument(
        "--refresh-template",
        action="store_true",
        help="Overwrite board.html from board_template.html before injecting JSON",
    )
    ap.add_argument("--print-json", action="store_true", help="Print JSON payload to stdout")
    args = ap.parse_args()

    board_path = pathlib.Path(args.board).resolve()
    html_path = pathlib.Path(args.html).resolve() if args.html else default_html_path(board_path)
    data = sync_board(
        board_path,
        html_path,
        args.repo,
        sort_md=not args.no_sort,
        ota_path=args.ota or None,
        refresh_template=args.refresh_template,
        title=args.title.strip(),
    )
    if args.print_json:
        print(json.dumps(data, ensure_ascii=False))
    else:
        print(f"SYNCED {len(data['tasks'])} tasks at {data['updatedAt']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
