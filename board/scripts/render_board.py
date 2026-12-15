#!/usr/bin/env python3
"""Sort BOARD.md (Blocked -> Active -> Waiting -> Done), manage companion board_archived.json,
parse dependencies & OTA/release JSON, and inject into board.html."""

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
    "RESCUE",
    "ESCALATE",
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
DONE_PREFIXES = ("DONE", "COMPLETED", "MERGED", "SKIPPED", "ARCHIVED", "SUPERSEDED")

WORKER_ID_RE = r"(?:[A-Z]{1,3}-)?[A-Z]\d+(?:-[A-Za-z0-9]+)?"
DEP_TRIGGER_RE = re.compile(
    rf"(?:等待|依赖|前置|after|queued\s+behind|waiting\s+(?:on|for)|blocked\s+(?:by|on)|depends(?:\s+on)?)"
    rf"\s*[:：=]?\s*"
    rf"((?:`?{WORKER_ID_RE}`?)(?:\s*(?:\+|,|，|、|/|&|\band\b|和|与)\s*`?{WORKER_ID_RE}`?)*)",
    re.IGNORECASE,
)
DEP_TOKEN_RE = re.compile(rf"\b({WORKER_ID_RE})\b")

# Generic, 100% open-source-safe concise label heuristics (ordered by specificity; zero private brand names)
LABEL_HEURISTICS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"markdown\s+report|report\s+viewer|/api/report|codex\s+rescue|cross-model\s+rescue|报告救援", re.I), "报告救援"),
    (re.compile(r"terminal\s+log|/api/logs|log\s+viewer|弹窗日志", re.I), "弹窗日志"),
    (re.compile(r"concurrenc|parallel.*cap|worker.*cap|并发上限", re.I), "并发上限"),
    (re.compile(r"absorp|manual.?archive|black.?hole.*anim|归档.*黑洞|吸入黑洞|黑洞动效", re.I), "黑洞动效"),
    (re.compile(r"auto.?ota|remote.?install|ota.*qr|testflight.?free|装机|扫码", re.I), "远程装机"),
    (re.compile(r"onboarding|pre-?download|preload|引导预载", re.I), "引导预载"),
    (re.compile(r"\br2\b|bucket|upload.*model|model.*cdn|model.*host|模型托管", re.I), "模型托管"),
    (re.compile(r"multilang|pan-?european|ja,\s*ko|多语.*标点", re.I), "多语标点"),
    (re.compile(r"coreml.*punctuat|zh.?punc|chinese\s+punctuat|ct-punc|中文标点", re.I), "中文标点"),
    (re.compile(r"punctuat|标点", re.I), "标点恢复"),
    (re.compile(r"3d.*layer|explode|multi-layer|分层", re.I), "3D 分层"),
    (re.compile(r"3d.*stamp|postage\s+stamp.*card|stamp\s+card|3d.*card|3d邮票", re.I), "3D 邮票"),
    (re.compile(r"vintage\s+stamp|curation\s+gallery|stamp.*gallery|古票画廊", re.I), "古票画廊"),
    (re.compile(r"3d.*showcase|rotatable|展台", re.I), "3D 展台"),
    (re.compile(r"profile\s+readme|github\s+profile|主页简介", re.I), "主页简介"),
    (re.compile(r"home.?discover|discovery\s+section|discover\s+feed|发现页|首页发现|推荐流", re.I), "首页发现"),
    (re.compile(r"copy\s*truth|copywriting|copy\s+audit|landing\s+copy|文案", re.I), "文案校对"),
    (re.compile(r"internal\s+test|testing\s+hub|内测", re.I), "内测入口"),
    (re.compile(r"open-source|publish.*github|package.*publish|开源", re.I), "开源发布"),
    (re.compile(r"webgl|shader|cosmos|black.?hole|starfield|宇宙|黑洞", re.I), "WebGL 星域"),
    (re.compile(r"\bsse\b|zero-reload|live\s+(?:server|hub)|本地服务器", re.I), "实时服务"),
    (re.compile(r"queued|queue_board|排队", re.I), "排队调度"),
    (re.compile(r"rebase|conflict|merge|合流", re.I), "分支合流"),
    (re.compile(r"copyright|license|librar|版权|开源调研", re.I), "开源调研"),
    (re.compile(r"app\s+language|interface\s+language|language\s+setting|locale|i18n|界面语言", re.I), "界面语言"),
    (re.compile(r"tablet|portrait|responsive|layout|适配", re.I), "界面适配"),
    (re.compile(r"player|playback|audio|播放", re.I), "播放优化"),
    (re.compile(r"search|fts5|搜索", re.I), "搜索体验"),
    (re.compile(r"chunker|segment|断句", re.I), "文本断句"),
    (re.compile(r"ssd|ram\s+disk|swap|内存|写盘|护盘", re.I), "护盘优化"),
    (re.compile(r"pitfall|/learn|skill|规范", re.I), "规范沉淀"),
    (re.compile(r"dispatch|orchestr|调度", re.I), "调度引擎"),
    (re.compile(r"ios-lock|xcodebuild|swift\s+package|spm\s+cache|build\s+(?:check|fix|verify|cache)|编译", re.I), "编译验证"),
    (re.compile(r"paywall|subscription|订阅", re.I), "订阅优化"),
    (re.compile(r"chapter|timestamp|章节", re.I), "章节解析"),
    (re.compile(r"pinyin|拼音", re.I), "拼音渲染"),
    (re.compile(r"transcri|转录", re.I), "转录性能"),
    (re.compile(r"oauth|token\s+refresh|auth|鉴权", re.I), "鉴权修复"),
    (re.compile(r"websocket|reconnect|backoff|重连", re.I), "断线重连"),
    (re.compile(r"sqlite|wal|database|数据库", re.I), "存储并发"),
    (re.compile(r"release\s+notes|changelog|发布说明", re.I), "发布说明"),
    (re.compile(r"opentelemetry|trace|telemetry|链路", re.I), "链路追踪"),
    (re.compile(r"rate.?limit|token\s+bucket|限流", re.I), "限流防护"),
    (re.compile(r"etag|cdn|prefetch|缓存", re.I), "缓存加速"),
    (re.compile(r"kqueue|timeout\s+reaper|process.?group|进程", re.I), "进程守护"),
    (re.compile(r"accessibility|contrast|glassmorphism|主题|样式", re.I), "视觉体验"),
    (re.compile(r"push\s+notif|payload|推送", re.I), "消息推送"),
    (re.compile(r"\bci\b|lint|bootstrap|脚手架", re.I), "工程基建"),
    (re.compile(r"research|audit|调研|审计", re.I), "技术调研"),
]

_STOP_WORDS = {
    "fix", "add", "update", "upgrade", "build", "research", "audit",
    "refactor", "implement", "create", "persist", "redesign", "fetch",
    "resolve", "package", "publish", "bump", "lightweight", "simple",
    "basic", "fast", "quick", "small", "auto", "silent", "trigger",
    "evaluate", "integrate", "support", "enable", "disable", "improve",
    "enhance", "clean", "cleanup", "sync", "verify", "check", "make",
    "use", "set", "get", "allow", "ensure", "move", "show", "hide",
    "via", "into", "from", "by", "as", "at", "or", "all", "up", "out",
    "over", "only", "full", "live", "real", "more", "most", "best",
    "generic", "custom", "the", "for", "and", "with", "free", "new",
    "to", "in", "of", "on", "a", "page", "not", "copy", "inside",
}


def auto_short_label(job_id: str, task: str, target: str, project: str = "") -> str:
    raw = str(task or "").strip()
    blob = f"{raw} {target or ''}"
    for pat, zh in LABEL_HEURISTICS:
        if pat.search(blob):
            return zh
    cjk = re.search(r"[\u4e00-\u9fa5]{2,6}", raw)
    if cjk:
        return cjk.group(0)
    cleaned = re.sub(r"[^A-Za-z0-9\s.-]", " ", raw).strip()
    tokens = [w for w in cleaned.split() if len(w) > 1 and w.lower() not in _STOP_WORDS]
    if tokens:
        picked = " ".join(tokens[:2])
        return picked if len(picked) <= 13 else tokens[0][:12]
    return project if (project and project != "General") else job_id


def classify_status(raw_status: str) -> tuple[str, str, str]:
    """Return (group, badge_label, time_str)."""
    s = raw_status.strip()
    m_time = re.findall(r"\((\d{2}:\d{2})\)", s)
    time_str = m_time[-1] if m_time else ""
    m_rescue = re.match(r"^RESCUE\(([A-Za-z0-9._-]+)\)", s, re.IGNORECASE)
    if m_rescue:
        return ("active", f"RESCUE({m_rescue.group(1).lower()})", time_str)
    m_escalate = re.match(r"^ESCALATE\(([A-Za-z0-9._-]+)\)", s, re.IGNORECASE)
    if m_escalate:
        return ("active", f"ESCALATE({m_escalate.group(1).lower()})", time_str)
    m_code = re.match(r"^([A-Za-z0-9_-]+)", s)
    code = (m_code.group(1) if m_code else s).upper()
    if any(code.startswith(p) for p in BLOCKED_PREFIXES):
        return ("blocked", code, time_str)
    if any(code.startswith(p) for p in ACTIVE_PREFIXES):
        return ("active", code, time_str)
    if any(code.startswith(p) for p in WAITING_PREFIXES):
        return ("waiting", code, time_str)
    if any(code.startswith(p) for p in DONE_PREFIXES):
        if code.startswith("SUPERSEDED"):
            return ("done", "SUPERSEDED", time_str)
        return ("done", "ARCHIVED" if code.startswith("ARCHIVED") else "DONE", time_str)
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
                project = infer_project(job_id, clean_task, clean_target)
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
                        "project": project,
                        "short_label": auto_short_label(job_id, clean_task, clean_target, project),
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


# ---------------------------------------------------------------------------
# Companion Archive Store (board_archived.json — never conflicts with BOARD.md)
# ---------------------------------------------------------------------------
def resolve_archive_path(board_path: pathlib.Path) -> pathlib.Path:
    return board_path.parent / "board_archived.json"


def _archive_lock_path(archive_path: pathlib.Path) -> pathlib.Path:
    return archive_path.with_name(archive_path.name + ".lock")


def load_archived_store(board_path: pathlib.Path) -> tuple[bool, list[str]]:
    """Return (file_exists, ordered_unique_archived_ids)."""
    archive_path = resolve_archive_path(board_path)
    if not archive_path.is_file():
        return False, []
    try:
        raw_text = archive_path.read_text(encoding="utf-8").strip()
        if not raw_text:
            return True, []
        raw = json.loads(raw_text)
        items = raw.get("archived", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        out: list[str] = []
        seen: set[str] = set()
        for x in items:
            s = str(x).strip()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
        return True, out
    except Exception:
        return True, []


def _done_recency_key(row: dict, idx: int) -> tuple[int, int]:
    """Deterministic recency rank for DONE rows when board_archived.json does not exist yet."""
    m = re.search(r"(\d+)(?!.*\d)", str(row.get("id", "")))
    num = int(m.group(1)) if m else -1
    return (num, idx)


def compute_default_ready_ids(done_rows: list[dict], keep_recent: int = 2) -> set[str]:
    """When board_archived.json is absent, keep the 2 most recent DONE nodes visible as ready_archive."""
    eligible = [
        (idx, r)
        for idx, r in enumerate(done_rows)
        if not any(tag in str(r.get("status_raw", "")).upper() for tag in ("ARCHIVED", "SUPERSEDED"))
    ]
    if not eligible:
        return set()
    ranked = sorted(eligible, key=lambda pair: _done_recency_key(pair[1], pair[0]))
    return {r["id"] for _, r in ranked[-keep_recent:]}


def mutate_archived_store(
    board_path: pathlib.Path,
    add_ids: list[str] | None = None,
    remove_ids: list[str] | None = None,
    all_ready: bool = False,
) -> dict:
    """Atomically update <dir>/board_archived.json under fcntl.flock."""
    archive_path = resolve_archive_path(board_path)
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = _archive_lock_path(archive_path)

    with open(lock_path, "w", encoding="utf-8") as lockf:
        fcntl.flock(lockf, fcntl.LOCK_EX)
        try:
            exists, current_list = load_archived_store(board_path)
            text = board_path.read_text(encoding="utf-8") if board_path.exists() else ""
            _, rows = parse_board_rows(text)
            done_rows = [r for r in rows if r["group"] == "done"]

            if not exists:
                # Seed baseline from default rule (all DONE except 2 most recent) so first click doesn't unarchive older history
                default_ready = compute_default_ready_ids(done_rows, keep_recent=2)
                current_list = [
                    r["id"]
                    for r in done_rows
                    if (r["id"] not in default_ready)
                    or ("ARCHIVED" in str(r.get("status_raw", "")).upper())
                    or ("SUPERSEDED" in str(r.get("status_raw", "")).upper())
                ]

            current_set = set(current_list)
            added: list[str] = []
            removed: list[str] = []

            if all_ready:
                for r in done_rows:
                    rid = r["id"]
                    if rid not in current_set:
                        current_list.append(rid)
                        current_set.add(rid)
                        added.append(rid)

            for raw_id in add_ids or []:
                rid = str(raw_id).strip()
                if rid and rid not in current_set:
                    current_list.append(rid)
                    current_set.add(rid)
                    added.append(rid)

            remove_set = {str(x).strip() for x in (remove_ids or []) if str(x).strip()}
            if remove_set:
                new_list: list[str] = []
                for rid in current_list:
                    if rid in remove_set:
                        removed.append(rid)
                    else:
                        new_list.append(rid)
                current_list = new_list

            payload_text = json.dumps({"archived": current_list}, ensure_ascii=False, indent=2) + "\n"
            tmp = archive_path.with_name(f".{archive_path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
            try:
                tmp.write_text(payload_text, encoding="utf-8")
                os.replace(tmp, archive_path)
            finally:
                tmp.unlink(missing_ok=True)

            return {
                "archived_ids": current_list,
                "added": added,
                "removed": removed,
                "archive_path": str(archive_path),
            }
        finally:
            fcntl.flock(lockf, fcntl.LOCK_UN)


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


def _compute_state_hash(
    tasks: list[dict],
    edges: list[dict],
    ota: dict | None,
    repos: dict[str, str],
    title: str,
) -> str:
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

    archive_exists, archived_list = load_archived_store(board_path)
    archived_set = set(archived_list)
    done_rows = [r for r in sorted_rows if r["group"] == "done"]
    default_ready_ids = set() if archive_exists else compute_default_ready_ids(done_rows, keep_recent=2)

    tasks: list[dict] = []
    for r in sorted_rows:
        group = r["group"]
        raw_upper = str(r["status_raw"] or "").upper()
        badge_upper = str(r["badge"] or "").upper()
        explicit_archived = "ARCHIVED" in raw_upper
        is_superseded = badge_upper.startswith("SUPERSEDED") or "SUPERSEDED" in raw_upper
        if group == "blocked":
            task_state = "blocked"
        elif group == "active":
            task_state = "running"
        elif group == "waiting":
            task_state = "queued"
        else:
            if explicit_archived or is_superseded:
                task_state = "archived"
            elif archive_exists:
                task_state = "archived" if r["id"] in archived_set else "ready_archive"
            else:
                task_state = "ready_archive" if r["id"] in default_ready_ids else "archived"

        is_rescue = badge_upper.startswith("RESCUE")
        is_escalate = badge_upper.startswith("ESCALATE")
        tasks.append(
            {
                "id": r["id"],
                "task": r["task"],
                "shortLabel": r["short_label"],
                "model": r["model"],
                "target": r["target"],
                "statusRaw": r["status_raw"],
                "group": group,
                "state": task_state,
                "isRescue": is_rescue,
                "isEscalate": is_escalate,
                "isSuperseded": is_superseded,
                "archived": task_state == "archived",
                "readyArchive": task_state == "ready_archive",
                "badge": "SUPERSEDED"
                if is_superseded
                else ("ARCHIVED" if task_state == "archived" else ("DONE" if task_state == "ready_archive" else r["badge"])),
                "time": r["time"],
                "notes": r["notes"],
                "project": r["project"],
                "dependsOn": r["dependsOn"],
            }
        )

    known_ids = {t["id"] for t in tasks}
    superseded_ids = {t["id"] for t in tasks if t.get("isSuperseded")}
    edges: list[dict] = []
    seen_edges: set[tuple[str, str]] = set()
    for t in tasks:
        if t.get("isSuperseded"):
            continue
        for dep in t["dependsOn"]:
            if dep in known_ids and dep not in superseded_ids and (dep, t["id"]) not in seen_edges:
                seen_edges.add((dep, t["id"]))
                edges.append(
                    {
                        "from": dep,
                        "to": t["id"],
                        "kind": "queue" if t["state"] == "queued" else "dep",
                    }
                )

    c_blocked = sum(1 for t in tasks if t["state"] == "blocked")
    c_running = sum(1 for t in tasks if t["state"] == "running")
    c_queued = sum(1 for t in tasks if t["state"] == "queued")
    c_ready = sum(1 for t in tasks if t["state"] == "ready_archive")
    c_archived = sum(1 for t in tasks if t["state"] == "archived")
    c_done_total = c_ready + c_archived

    counts = {
        "total": len(tasks),
        "blocked": c_blocked,
        "running": c_running,
        "active": c_running,
        "queued": c_queued,
        "waiting": c_queued,
        "ready_archive": c_ready,
        "archived": c_archived,
        "done_total": c_done_total,
        "done": c_done_total,
    }

    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    state_hash = _compute_state_hash(tasks, edges, ota_payload, repos, title)

    return {
        "title": title,
        "updatedAt": now_str,
        "updated_at": now_str,
        "hash": state_hash,
        "counts": counts,
        "archiveStoreExists": archive_exists,
        "archivedIds": [t["id"] for t in tasks if t["state"] == "archived"],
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


def main(argv: list[str] | None = None) -> int:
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
    ap.add_argument(
        "--archive-id",
        action="append",
        default=[],
        help="Optional job ID(s) to record into board_archived.json before syncing",
    )
    ap.add_argument(
        "--archive-only",
        action="store_true",
        help="Only mutate board_archived.json for --archive-id and exit without rendering HTML",
    )
    ap.add_argument("--print-json", action="store_true", help="Print JSON payload to stdout")
    args = ap.parse_args(argv)

    board_path = pathlib.Path(args.board).resolve()
    archive_ids = [x.strip() for x in args.archive_id if x and x.strip()]
    if archive_ids:
        res = mutate_archived_store(board_path, add_ids=archive_ids)
        if args.archive_only:
            if args.print_json:
                print(json.dumps(res, ensure_ascii=False))
            else:
                print(f"ARCHIVED {len(archive_ids)} id(s) (total={len(res.get('archived', []))})")
            return 0
    elif args.archive_only:
        return 0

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
        c = data["counts"]
        print(
            f"SYNCED {c['total']} tasks (running={c['running']}, queued={c['queued']}, "
            f"ready_archive={c['ready_archive']}, archived={c['archived']}) at {data['updatedAt']}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
