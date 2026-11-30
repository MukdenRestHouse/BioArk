
"""
Global Brain - 619项资源链接可访问性批量审计

功能：
1. 从 PostgreSQL 读取现有资源。
2. 批量检查 source_url 是否能够访问。
3. 记录 HTTP 状态码、最终跳转地址、Content-Type。
4. 区分正常访问、认证拦截、404、超时、服务器错误等。
5. 更新 PostgreSQL 并导出 CSV / JSON。

注意：
- 不下载大型文件。
- 不调用 API 的业务接口。
- 不提交 API Key。
- 不修改原始 source_url。
- 使用有限并发，避免给网站造成过大压力。
"""

import os
import csv
import json
import time
import threading

from pathlib import Path
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

import requests
import psycopg2
from psycopg2.extras import RealDictCursor


# ============================================================
# 1. 配置
# ============================================================

DB_CONFIG = {
    "host": os.getenv("PGHOST", "localhost"),
    "port": int(os.getenv("PGPORT", "5432")),
    "dbname": os.getenv("PGDATABASE", "globalbrain"),
    "user": os.getenv("PGUSER", "globalbrain"),
    "password": os.getenv("PGPASSWORD", ""),
}

PROJECT_ROOT = Path(__file__).resolve().parent
REPORT_DIR = PROJECT_ROOT / "reports"
REPORT_DIR.mkdir(parents=True, exist_ok=True)

MAX_WORKERS = 4
TIMEOUT = 15
RETRY_COUNT = 1

USER_AGENT = (
    "GlobalBrainResourceAuditor/1.0 "
    "(public resource availability check)"
)

# 控制请求发起频率
REQUEST_INTERVAL = 0.25
request_lock = threading.Lock()
last_request_time = 0.0


# ============================================================
# 2. 数据库字段
# ============================================================

def ensure_columns(conn):
    sql = """
    ALTER TABLE source_registry
        ADD COLUMN IF NOT EXISTS url_status TEXT,
        ADD COLUMN IF NOT EXISTS http_status INTEGER,
        ADD COLUMN IF NOT EXISTS final_url TEXT,
        ADD COLUMN IF NOT EXISTS content_type TEXT,
        ADD COLUMN IF NOT EXISTS check_method TEXT,
        ADD COLUMN IF NOT EXISTS check_error TEXT,
        ADD COLUMN IF NOT EXISTS url_checked_at TIMESTAMPTZ;
    """

    with conn.cursor() as cur:
        cur.execute(sql)

    conn.commit()


def load_resources(conn):
    sql = """
    SELECT
        resource_id,
        resource_name,
        source_url,
        adapter_type,
        resource_category
    FROM source_registry
    ORDER BY resource_name;
    """

    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(sql)
        return cur.fetchall()


# ============================================================
# 3. 请求频率控制
# ============================================================

def wait_before_request():
    global last_request_time

    with request_lock:
        now = time.monotonic()
        wait = REQUEST_INTERVAL - (now - last_request_time)

        if wait > 0:
            time.sleep(wait)

        last_request_time = time.monotonic()


# ============================================================
# 4. URL 基础检查
# ============================================================

def normalize_url(value):
    if value is None:
        return ""

    url = str(value).strip()

    if url.lower() in ("", "-", "—", "none", "nan", "无"):
        return ""

    if url.startswith("//"):
        url = "https:" + url
    elif not url.startswith(("http://", "https://")):
        url = "https://" + url

    parsed = urlparse(url)

    if not parsed.scheme or not parsed.netloc:
        return ""

    return url


# ============================================================
# 5. HTTP 状态判断
# ============================================================

def classify_http_status(status, history):
    if status is None:
        return "unknown"

    if status == 429:
        return "rate_limited"

    if status in (401, 403):
        return "auth_required"

    if status in (404, 410):
        return "not_found"

    if 500 <= status <= 599:
        return "server_error"

    if 200 <= status <= 299:
        if history:
            return "redirected"
        return "reachable"

    if 300 <= status <= 399:
        return "redirected"

    if 400 <= status <= 499:
        return "http_error"

    return "unknown"


# ============================================================
# 6. 单条资源链接审计
# ============================================================

def audit_one(row):
    resource_id = row["resource_id"]
    resource_name = row["resource_name"]

    original_url = row.get("source_url") or ""
    url = normalize_url(original_url)

    result = {
        "resource_id": resource_id,
        "resource_name": resource_name,
        "original_url": original_url,
        "adapter_type": row.get("adapter_type") or "",
        "resource_category": row.get("resource_category") or "",
        "url_status": "",
        "http_status": None,
        "final_url": "",
        "content_type": "",
        "check_method": "",
        "check_error": "",
        "url_checked_at": datetime.now(timezone.utc).isoformat(),
    }

    if not url:
        result["url_status"] = "missing_link"
        result["check_error"] = "没有有效的 HTTP/HTTPS 链接"
        return result

    parsed = urlparse(url)

    if parsed.scheme not in ("http", "https"):
        result["url_status"] = "unsupported_scheme"
        result["check_error"] = "暂不支持该链接协议"
        return result

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/json,*/*",
    }

    last_error = ""

    for attempt in range(RETRY_COUNT + 1):

        # 优先 HEAD，减少下载内容
        try:
            wait_before_request()

            response = requests.head(
                url,
                headers=headers,
                timeout=TIMEOUT,
                allow_redirects=True,
            )

            method = "HEAD"

            # 某些网站不支持 HEAD，或屏蔽 HEAD。
            # 这时使用 GET，但只读取响应头，不下载完整文件。
            if response.status_code in (400, 403, 405, 501):
                response.close()

                wait_before_request()

                response = requests.get(
                    url,
                    headers=headers,
                    timeout=TIMEOUT,
                    allow_redirects=True,
                    stream=True,
                )

                method = "GET"

            result["check_method"] = method
            result["http_status"] = response.status_code
            result["final_url"] = response.url
            result["content_type"] = response.headers.get(
                "Content-Type", ""
            )

            result["url_status"] = classify_http_status(
                response.status_code,
                response.history,
            )

            response.close()

            return result

        except requests.exceptions.Timeout as exc:
            last_error = f"请求超时：{str(exc)}"

        except requests.exceptions.SSLError as exc:
            last_error = f"SSL 证书错误：{str(exc)}"

        except requests.exceptions.ConnectionError as exc:
            last_error = f"连接失败：{str(exc)}"

        except requests.exceptions.RequestException as exc:
            last_error = f"请求异常：{str(exc)}"

        if attempt < RETRY_COUNT:
            time.sleep(1)

    if "超时" in last_error:
        result["url_status"] = "timeout"
    elif "SSL" in last_error:
        result["url_status"] = "ssl_error"
    elif "连接失败" in last_error:
        result["url_status"] = "connection_error"
    else:
        result["url_status"] = "request_error"

    result["check_error"] = last_error

    return result


# ============================================================
# 7. 更新数据库
# ============================================================

def update_database(conn, results):

    sql = """
    UPDATE source_registry
    SET
        url_status = %(url_status)s,
        http_status = %(http_status)s,
        final_url = %(final_url)s,
        content_type = %(content_type)s,
        check_method = %(check_method)s,
        check_error = %(check_error)s,
        url_checked_at = %(url_checked_at)s
    WHERE resource_id = %(resource_id)s;
    """

    with conn.cursor() as cur:
        cur.executemany(sql, results)

    conn.commit()


# ============================================================
# 8. 输出报告
# ============================================================

def export_reports(results):

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    csv_path = REPORT_DIR / f"url_audit_{timestamp}.csv"
    json_path = REPORT_DIR / f"url_audit_{timestamp}.json"

    if not results:
        return csv_path, json_path

    with open(
        csv_path,
        "w",
        newline="",
        encoding="utf-8-sig",
    ) as f:

        writer = csv.DictWriter(
            f,
            fieldnames=list(results[0].keys()),
        )

        writer.writeheader()
        writer.writerows(results)

    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(
            results,
            f,
            ensure_ascii=False,
            indent=2,
        )

    return csv_path, json_path


# ============================================================
# 9. 主流程
# ============================================================

def main():

    if not DB_CONFIG["password"]:
        raise RuntimeError(
            "未设置 PGPASSWORD，请先设置数据库密码。"
        )

    print("=" * 60)
    print("Global Brain - 619项资源链接审计")
    print("=" * 60)

    conn = psycopg2.connect(**DB_CONFIG)

    try:
        ensure_columns(conn)

        rows = load_resources(conn)

        print(f"\n读取资源：{len(rows)} 条")
        print(f"并发线程：{MAX_WORKERS}")
        print(f"单次请求超时：{TIMEOUT} 秒")
        print("\n开始审计...\n")

        results = []

        with ThreadPoolExecutor(
            max_workers=MAX_WORKERS
        ) as executor:

            futures = {
                executor.submit(audit_one, row): row
                for row in rows
            }

            completed = 0

            for future in as_completed(futures):

                result = future.result()
                results.append(result)

                completed += 1

                if completed % 25 == 0 or completed == len(rows):
                    print(
                        f"审计进度：{completed}/{len(rows)}"
                    )

        # 保持报告顺序
        results.sort(
            key=lambda x: x["resource_name"].lower()
        )

        print("\n正在更新 PostgreSQL...")

        update_database(conn, results)

        csv_path, json_path = export_reports(results)

        # 统计结果
        counts = {}

        for item in results:
            status = item["url_status"]
            counts[status] = counts.get(status, 0) + 1

        print("\n" + "=" * 55)
        print("URL 审计结果统计")
        print("=" * 55)

        for status, count in sorted(
            counts.items(),
            key=lambda x: -x[1],
        ):
            print(f"{status:24s} {count:4d}")

        print("\n" + "=" * 55)
        print("执行完成")
        print("=" * 55)

        print(f"总资源数：{len(results)}")
        print("数据库更新：成功")
        print(f"CSV 报告：{csv_path}")
        print(f"JSON 报告：{json_path}")

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


if __name__ == "__main__":
    main()
