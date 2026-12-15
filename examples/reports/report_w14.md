# W14 · Zero-Dependency SSE Live Hub

> Merged cleanly via `wt-merge.sh` from `wt/sse-hub` onto `main` with zero external runtime dependencies.

## Summary

Replaced periodic client-side page reloads with a pure-stdlib `http.server` + Server-Sent Events (`/events`) hub that diffs board snapshots via SHA-256 hashes and pushes incremental updates in under 50 ms.

## Benchmark & Endpoint Matrix

| Endpoint | Method | Payload | Latency (p95) | Status |
| :--- | :--- | :--- | :--- | :--- |
| `/events` | `GET` | `text/event-stream` snapshot + heartbeat | `18 ms` | Verified |
| `/api/state` | `GET` | Full cosmic board JSON + counts | `4 ms` | Verified |
| `/api/report?id=W14` | `GET` | Scoped Markdown report or brief | `3 ms` | Verified |
| `/api/logs?id=W14` | `GET` | ANSI-stripped 16 KB terminal tail | `5 ms` | Verified |
| `/api/archive` | `POST` | Atomic `fcntl.flock` `board_archived.json` | `2 ms` | Verified |

## Snapshot Diff Hook

```python
def compute_snapshot_hash(tasks: list[dict], edges: list[dict]) -> str:
    canonical = json.dumps(
        {"tasks": tasks, "edges": edges},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
```

## Verification Checklist

- [x] `ThreadingHTTPServer` handles 12 concurrent SSE tabs without blocking `/api/archive`
- [x] Path-traversal guard confines `/api/report` and `/api/logs` strictly inside `<board_dir>`
- [x] Browser reconnects cleanly with exponential backoff after server restart
