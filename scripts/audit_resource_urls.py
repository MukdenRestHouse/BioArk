"""Read-only, rate-limited URL reachability audit for the SQLite registry.

Checks only the registered landing/API URL with HEAD; falls back to streamed GET
for servers that reject HEAD. This does not validate API semantics, licenses, or
the accuracy/completeness of returned data.
"""
import csv
import os
import sys
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests

# Support both `python -m scripts.audit_resource_urls` and direct execution
# via `python path/to/scripts/audit_resource_urls.py` from any working folder.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from resource_registry.db import connect

TIMEOUT = 12
WORKERS = 4
REPORT = PROJECT_ROOT / "reports" / "resource_url_audit.csv"
PROGRESS_REPORT = REPORT.with_name(f"{REPORT.stem}.progress{REPORT.suffix}")
PROGRESS_INTERVAL = 5
CHECKPOINT_INTERVAL = 25


def check(row):
    rid, name, raw_url = row
    url = (raw_url or "").strip()
    if url and not url.startswith(("http://", "https://")):
        url = "https://" + url
    result = {"resource_id": rid, "resource_name": name, "original_url": raw_url or "",
              "url_status": "", "http_status": "", "final_url": "", "content_type": "",
              "method": "", "error": "", "checked_at": datetime.now(timezone.utc).isoformat()}
    if not url or not urlparse(url).netloc:
        result["url_status"] = "missing_or_invalid_url"
        return result
    try:
        with requests.Session() as session:
            headers = {"User-Agent": "GlobalBrainResourceAuditor/1.0", "Accept": "*/*"}
            response = session.head(url, headers=headers, timeout=TIMEOUT, allow_redirects=True)
            method = "HEAD"
            if response.status_code in (400, 403, 405, 501):
                response.close()
                response = session.get(url, headers=headers, timeout=TIMEOUT,
                                       allow_redirects=True, stream=True)
                method = "GET(stream)"
            result.update(http_status=response.status_code, final_url=response.url,
                          content_type=response.headers.get("Content-Type", ""), method=method)
            code = response.status_code
            result["url_status"] = ("reachable" if 200 <= code < 300 else "redirected" if 300 <= code < 400
                                    else "auth_required" if code in (401, 403) else "rate_limited" if code == 429
                                    else "not_found" if code in (404, 410) else "server_error" if code >= 500
                                    else "http_error")
            response.close()
    except requests.RequestException as exc:
        result["url_status"] = "request_error"
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def write_report(path, results):
    """Atomically write completed results so an interrupted run keeps its checkpoint."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = list(results[0]) if results else [
        "resource_id", "resource_name", "original_url", "url_status",
        "http_status", "final_url", "content_type", "error", "checked_at",
    ]
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            newline="",
            encoding="utf-8-sig",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as file:
            temporary_path = Path(file.name)
            writer = csv.DictWriter(file, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(results)
        os.replace(temporary_path, path)
    finally:
        if temporary_path and temporary_path.exists():
            temporary_path.unlink()


def _progress_message(completed, total, started, active, last_result=None):
    elapsed = time.monotonic() - started
    percent = completed / total * 100 if total else 100
    rate = completed / elapsed if elapsed else 0
    eta = (total - completed) / rate if rate else None
    eta_text = _format_duration(eta) if eta is not None else "计算中"
    queued = max(0, total - completed - active)
    latest = ""
    if last_result:
        latest = (
            f"；最近完成：{last_result['resource_name']} "
            f"[{last_result['url_status']}]"
        )
    return (
        f"[PROGRESS] 进度 {completed}/{total} ({percent:.1f}%)"
        f" | 已用 {_format_duration(elapsed)} | 预计剩余 {eta_text}"
        f" | 活跃请求 {active} | 排队 {queued}{latest}"
    )


def _format_duration(seconds):
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes:02}m {seconds:02}s"
    return f"{minutes}m {seconds:02}s"


def run_audit(rows, report=REPORT, workers=WORKERS, progress_interval=PROGRESS_INTERVAL,
              output=None, progress_report=None):
    """Check all rows while reporting heartbeats and preserving partial results."""
    output = output or sys.stdout
    progress_report = progress_report or report.with_name(
        f"{report.stem}.progress{report.suffix}"
    )
    total = len(rows)
    results = []
    started = time.monotonic()
    last_progress = started
    last_checkpoint = 0
    future_rows = {}
    pending = set()

    def report_progress(active, last_result=None):
        nonlocal last_progress
        print(
            _progress_message(len(results), total, started, active, last_result),
            file=output,
            flush=True,
        )
        last_progress = time.monotonic()

    print(
        f"[AUDIT] 开始资源链接检查：{total} 条；并发 {workers}；"
        f"单次请求超时 {TIMEOUT}s；每 {progress_interval}s 输出进度。",
        file=output,
        flush=True,
    )
    pool = ThreadPoolExecutor(max_workers=workers)
    cancel_pending = False
    try:
        future_rows = {pool.submit(check, row): row for row in rows}
        pending = set(future_rows)
        while pending:
            finished, unfinished = wait(
                pending,
                timeout=progress_interval,
                return_when=FIRST_COMPLETED,
            )
            last_result = None
            for future in finished:
                row = future_rows[future]
                try:
                    result = future.result()
                except Exception as exc:
                    result = {
                        "resource_id": row[0],
                        "resource_name": row[1],
                        "original_url": row[2] or "",
                        "url_status": "audit_error",
                        "http_status": "",
                        "final_url": "",
                        "content_type": "",
                        "method": "",
                        "error": f"{type(exc).__name__}: {exc}",
                        "checked_at": datetime.now(timezone.utc).isoformat(),
                    }
                results.append(result)
                last_result = result

            now = time.monotonic()
            if (
                len(results) == total
                or now - last_progress >= progress_interval
                or len(results) % CHECKPOINT_INTERVAL == 0
            ):
                report_progress(
                    active=sum(future.running() for future in unfinished),
                    last_result=last_result,
                )
            if len(results) - last_checkpoint >= CHECKPOINT_INTERVAL:
                write_report(progress_report, results)
                last_checkpoint = len(results)
            pending = unfinished
    except KeyboardInterrupt:
        cancel_pending = True
        for future in pending:
            future.cancel()
        results.sort(key=lambda result: result["resource_id"])
        write_report(progress_report, results)
        print(
            f"\n已中断；保留 {len(results)}/{total} 条已完成结果：{progress_report}",
            file=output,
            flush=True,
        )
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=cancel_pending)

    results.sort(key=lambda r: r["resource_id"])
    write_report(report, results)
    if progress_report.exists():
        progress_report.unlink()
    counts = {}
    for row in results:
        counts[row["url_status"]] = counts.get(row["url_status"], 0) + 1
    print(
        f"[DONE] 审计完成：{len(results)}/{total}；分类：{counts}；报告：{report}",
        file=output,
        flush=True,
    )
    return results


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print("正在从 SQLite 读取资源目录…", flush=True)
    with connect() as conn:
        rows = [
            tuple(row)
            for row in conn.execute(
                "SELECT resource_id,resource_name,source_url FROM resources ORDER BY resource_id"
            )
        ]
    run_audit(rows)


if __name__ == "__main__":
    main()
