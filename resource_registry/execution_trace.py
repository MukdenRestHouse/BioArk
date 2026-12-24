"""Persistent, privacy-filtered execution evidence records."""

import contextvars
import hashlib
import ipaddress
import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from resource_registry import db


DB_PATH: Path | None = None
_ACTIVE_TASK = contextvars.ContextVar("bioark_execution_task", default=None)
_ACTIVE_SOURCE = contextvars.ContextVar("bioark_execution_source", default="mcp")
_TASK_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_URL_PATTERN = re.compile(r"https://[^\s\"'<>]+", re.IGNORECASE)
_EMAIL_PATTERN = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_PHONE_PATTERN = re.compile(r"(?<!\d)(?:\+?\d[\d ().-]{7,}\d)(?!\d)")
_SECRET_PATTERN = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|token|password|secret|authorization)"
    r"(\s*[:=]\s*)([^\s,;]+)"
)
_SENSITIVE_KEYS = (
    "api_key",
    "apikey",
    "token",
    "secret",
    "password",
    "authorization",
    "cookie",
    "patient",
    "mrn",
    "ssn",
    "email",
    "phone",
    "mobile",
    "address",
    "birth",
    "dob",
    "user_name",
    "full_name",
)
_FREE_TEXT_KEYS = (
    "query",
    "prompt",
    "message",
    "content",
    "text",
    "task",
    "sequence",
    "abstract",
    "description",
    "input",
)

@dataclass
class _TaskContext:
    task_id: str
    step_count: int = 0


@contextmanager
def _connect():
    if DB_PATH is None:
        with db.connect() as conn:
            yield conn
        return
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def initialize_schema() -> None:
    with _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS execution_tasks (
                task_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                task_summary TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT
            );
            CREATE TABLE IF NOT EXISTS execution_events (
                event_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES execution_tasks(task_id),
                step_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                server_id TEXT NOT NULL,
                server_name TEXT NOT NULL,
                server_version TEXT NOT NULL,
                source TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                duration_ms INTEGER,
                input_summary TEXT NOT NULL,
                parameters_json TEXT NOT NULL,
                output_summary TEXT NOT NULL DEFAULT '',
                error_summary TEXT NOT NULL DEFAULT '',
                permission_info TEXT NOT NULL,
                evidence_ids_json TEXT NOT NULL DEFAULT '[]',
                UNIQUE(task_id, step_id)
            );
            CREATE INDEX IF NOT EXISTS idx_execution_events_task
                ON execution_events(task_id, started_at);
            CREATE TABLE IF NOT EXISTS execution_model_events (
                event_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES execution_tasks(task_id),
                step_id TEXT NOT NULL,
                model_id TEXT NOT NULL,
                prompt_sha256 TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL,
                duration_ms INTEGER NOT NULL,
                prompt_tokens INTEGER,
                completion_tokens INTEGER,
                error_type TEXT NOT NULL DEFAULT '',
                UNIQUE(task_id, step_id)
            );
            CREATE INDEX IF NOT EXISTS idx_execution_model_events_task
                ON execution_model_events(task_id, started_at);
            CREATE TABLE IF NOT EXISTS execution_evidence (
                evidence_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES execution_tasks(task_id),
                source_url TEXT NOT NULL,
                source_host TEXT NOT NULL,
                source_tool TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                UNIQUE(task_id, source_url)
            );
            CREATE TABLE IF NOT EXISTS claim_evidence (
                claim_id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL REFERENCES execution_tasks(task_id),
                claim_text TEXT NOT NULL,
                evidence_id TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_claim_evidence_task
                ON claim_evidence(task_id);
            CREATE TABLE IF NOT EXISTS artifact (
                sha256 TEXT PRIMARY KEY,
                tool TEXT NOT NULL,
                content_excerpt TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )


def current_task_id() -> str | None:
    context = _ACTIVE_TASK.get()
    return context.task_id if context else None


def current_source() -> str:
    return _ACTIVE_SOURCE.get()


def record_model_call(
    model_id: str,
    prompt: dict | list,
    duration_ms: int,
    token_usage: dict | None = None,
    error: Exception | None = None,
) -> str | None:
    context = _ACTIVE_TASK.get()
    if context is None:
        return None
    initialize_schema()
    context.step_count += 1
    step_id = f"step_{context.step_count:03d}"
    event_id = str(uuid.uuid4())
    serialized_messages = json.dumps(
        prompt, ensure_ascii=False, sort_keys=True, default=str
    )
    prompt_sha256 = hashlib.sha256(serialized_messages.encode("utf-8")).hexdigest()

    def safe_count(key):
        value = (token_usage or {}).get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None

    started_at = datetime.fromtimestamp(
        datetime.now(timezone.utc).timestamp() - max(0, duration_ms) / 1000,
        timezone.utc,
    ).isoformat()
    with _connect() as conn:
        conn.execute(
            """INSERT INTO execution_model_events
               (event_id, task_id, step_id, model_id, prompt_sha256, status,
                started_at, finished_at, duration_ms, prompt_tokens,
                completion_tokens, error_type)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                event_id,
                context.task_id,
                step_id,
                redact_text(str(model_id), 120),
                prompt_sha256,
                "failed" if error is not None else "success",
                started_at,
                _now(),
                max(0, int(duration_ms)),
                safe_count("prompt_eval_count"),
                safe_count("eval_count"),
                type(error).__name__ if error is not None else "",
            ),
        )
    return event_id


@contextmanager
def execution_source(source: str):
    token = _ACTIVE_SOURCE.set(source)
    try:
        yield
    finally:
        _ACTIVE_SOURCE.reset(token)


def _task_exists(task_id: str) -> bool:
    initialize_schema()
    with _connect() as conn:
        return conn.execute(
            "SELECT 1 FROM execution_tasks WHERE task_id = ?", (task_id,)
        ).fetchone() is not None


@contextmanager
def execution_task(task_id: str | None = None, summary: str = "BioArk task"):
    """Create a task scope, reusing an existing scope for nested agent/MCP work."""
    active = _ACTIVE_TASK.get()
    if active is not None:
        yield active.task_id
        return

    candidate = task_id if isinstance(task_id, str) and _TASK_ID_PATTERN.fullmatch(task_id) else ""
    if not candidate or _task_exists(candidate):
        candidate = str(uuid.uuid4())
    initialize_schema()
    with _connect() as conn:
        conn.execute(
            """INSERT INTO execution_tasks (task_id, status, task_summary, started_at)
               VALUES (?, 'running', ?, ?)""",
            (candidate, redact_text(summary, 160), _now()),
        )
    context = _TaskContext(candidate)
    token = _ACTIVE_TASK.set(context)
    status = "failed"
    try:
        yield candidate
        status = "completed"
    finally:
        try:
            with _connect() as conn:
                conn.execute(
                    "UPDATE execution_tasks SET status = ?, finished_at = ? WHERE task_id = ?",
                    (status, _now(), candidate),
                )
        finally:
            _ACTIVE_TASK.reset(token)


def redact_text(value: str, limit: int = 500) -> str:
    text = _SECRET_PATTERN.sub(r"\1\2[REDACTED]", str(value))
    text = _EMAIL_PATTERN.sub("[REDACTED_EMAIL]", text)
    text = _PHONE_PATTERN.sub("[REDACTED_PHONE]", text)
    return text[:limit]


def _safe_url(value: str) -> str | None:
    try:
        parts = urlsplit(value.rstrip(".,;:!?)]}"))
        if parts.scheme.lower() != "https" or not parts.hostname or parts.username or parts.password:
            return None
        if parts.port not in (None, 443):
            return None
        hostname = parts.hostname.lower().rstrip(".")
        if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(
            (".local", ".internal", ".localhost")
        ):
            return None
        path_segments = {segment.lower() for segment in parts.path.split("/") if segment}
        if path_segments.intersection(
            {"patient", "patients", "mrn", "user", "users", "medical-records"}
        ):
            return None
        if _EMAIL_PATTERN.search(parts.path) or _PHONE_PATTERN.search(parts.path):
            return None
        try:
            if not ipaddress.ip_address(hostname).is_global:
                return None
        except ValueError:
            pass
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, "", ""))
    except ValueError:
        return None


def _is_sensitive_key(key: str) -> bool:
    normalized = key.lower().replace("-", "_")
    return any(term in normalized for term in _SENSITIVE_KEYS)


def _safe_parameter_value(key: str, value, depth: int = 0):
    if _is_sensitive_key(key):
        return "[REDACTED]"
    if depth >= 4:
        return "[NESTING_LIMIT]"
    if isinstance(value, dict):
        return {
            str(child_key)[:80]: _safe_parameter_value(str(child_key), child_value, depth + 1)
            for child_key, child_value in list(value.items())[:30]
        }
    if isinstance(value, (list, tuple)):
        return [
            _safe_parameter_value(key, item, depth + 1)
            for item in list(value)[:20]
        ]
    if isinstance(value, str):
        if any(term in key.lower() for term in _FREE_TEXT_KEYS):
            return {"omitted": True, "character_count": len(value)}
        if value.lower().startswith("https://"):
            return _safe_url(value) or "[REDACTED_URL]"
        return redact_text(value, 200)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return f"[{type(value).__name__}]"


def _safe_parameters(arguments: dict) -> str:
    safe = {
        str(key)[:80]: _safe_parameter_value(str(key), value)
        for key, value in list(arguments.items())[:40]
    }
    return json.dumps(safe, ensure_ascii=False, sort_keys=True)[:5000]


def _collect_urls(value, collected: set[str], depth: int = 0) -> None:
    if depth > 12 or len(collected) >= 100:
        return
    if isinstance(value, dict):
        for child in list(value.values())[:500]:
            _collect_urls(child, collected, depth + 1)
    elif isinstance(value, (list, tuple)):
        for child in list(value)[:500]:
            _collect_urls(child, collected, depth + 1)
    elif isinstance(value, str):
        for match in _URL_PATTERN.findall(value):
            safe_url = _safe_url(match)
            if safe_url:
                collected.add(safe_url)
                if len(collected) >= 100:
                    return


def _output_summary(result: dict) -> str:
    if result.get("isError"):
        return "MCP 服务报告了工具错误。"
    for block in result.get("content", []):
        value = block.get("value") if isinstance(block, dict) else None
        if isinstance(value, dict):
            for key in ("results", "records", "items", "data"):
                rows = value.get(key)
                if isinstance(rows, list):
                    return f"工具返回 {len(rows)} 条记录。"
        if isinstance(value, list):
            return f"工具返回 {len(value)} 条记录。"
    return "工具已返回结果。"


def start_tool_event(
    server: dict,
    tool_name: str,
    arguments: dict,
    server_version: str = "unknown",
    source: str = "mcp",
) -> str:
    context = _ACTIVE_TASK.get()
    if context is None:
        raise RuntimeError("Tool execution must run inside an execution task.")
    initialize_schema()
    context.step_count += 1
    step_id = f"step_{context.step_count:03d}"
    event_id = str(uuid.uuid4())
    parameters_json = _safe_parameters(arguments)
    parameter_names = ", ".join(sorted(str(key)[:80] for key in arguments))
    input_summary = (
        f"调用 {tool_name}"
        + (f"；参数字段：{parameter_names}" if parameter_names else "；无参数")
    )
    with _connect() as conn:
        conn.execute(
            """INSERT INTO execution_events
               (event_id, task_id, step_id, event_type, tool_name, server_id, server_name,
                server_version, source, status, started_at, input_summary, parameters_json,
                permission_info)
               VALUES (?, ?, ?, 'tool_call', ?, ?, ?, ?, ?, 'running', ?, ?, ?, ?)""",
            (
                event_id,
                context.task_id,
                step_id,
                tool_name,
                str(server.get("id", "unknown")),
                redact_text(str(server.get("name", server.get("id", "MCP server"))), 120),
                redact_text(server_version or "unknown", 80),
                source,
                _now(),
                redact_text(input_summary, 300),
                parameters_json,
                "通过本地网关配置的 MCP 服务白名单；凭据不入日志。",
            ),
        )
    return event_id


def finish_tool_event(
    event_id: str,
    result: dict | None = None,
    error: Exception | None = None,
    duration_ms: int = 0,
    server_version: str | None = None,
) -> None:
    initialize_schema()
    with _connect() as conn:
        event = conn.execute(
            "SELECT task_id, tool_name FROM execution_events WHERE event_id = ?",
            (event_id,),
        ).fetchone()
        if event is None:
            raise ValueError(f"Unknown execution event: {event_id}")

        evidence_ids = []
        if result is not None and not result.get("isError"):
            urls: set[str] = set()
            _collect_urls(result, urls)
            for source_url in sorted(urls):
                parts = urlsplit(source_url)
                evidence_id = "ev_" + hashlib.sha256(
                    f"{event['task_id']}\0{source_url}".encode("utf-8")
                ).hexdigest()[:20]
                conn.execute(
                    """INSERT OR IGNORE INTO execution_evidence
                       (evidence_id, task_id, source_url, source_host, source_tool, first_seen_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        evidence_id,
                        event["task_id"],
                        source_url,
                        (parts.hostname or "").lower(),
                        event["tool_name"],
                        _now(),
                    ),
                )
                evidence_ids.append(evidence_id)
        failed = error is not None or bool(result and result.get("isError"))
        error_summary = (
            f"{type(error).__name__}: MCP operation failed."
            if error is not None
            else "MCP 服务报告了工具错误。"
            if result and result.get("isError")
            else ""
        )
        conn.execute(
            """UPDATE execution_events
               SET status = ?, finished_at = ?, duration_ms = ?, output_summary = ?,
                   error_summary = ?, evidence_ids_json = ?,
                   server_version = CASE WHEN ? IS NULL OR ? = 'unknown'
                                          THEN server_version ELSE ? END
               WHERE event_id = ?""",
            (
                "failed" if failed else "success",
                _now(),
                max(0, int(duration_ms)),
                _output_summary(result or {}),
                redact_text(error_summary, 400),
                json.dumps(evidence_ids),
                server_version,
                server_version,
                redact_text(server_version or "unknown", 80),
                event_id,
            ),
        )


def _event_payload(row, admin: bool = False) -> dict:
    event = {
        "event_id": row["event_id"],
        "step_id": row["step_id"],
        "event_type": row["event_type"],
        "tool_name": row["tool_name"],
        "status": row["status"],
        "started_at": row["started_at"],
        "duration_ms": row["duration_ms"],
        "input_summary": row["input_summary"],
        "parameters": json.loads(row["parameters_json"]),
        "output_summary": row["output_summary"],
        "error_summary": row["error_summary"],
        "evidence_ids": json.loads(row["evidence_ids_json"]),
    }
    if admin:
        event.update(
            {
                "task_id": row["task_id"],
                "server_id": row["server_id"],
                "server_name": row["server_name"],
                "server_version": row["server_version"],
                "source": row["source"],
                "finished_at": row["finished_at"],
                "permission_info": row["permission_info"],
            }
        )
    return event


def _model_event_payload(row, admin: bool = False) -> dict:
    event = {
        "event_id": row["event_id"],
        "step_id": row["step_id"],
        "event_type": "model_call",
        "tool_name": f"本地模型 · {row['model_id']}",
        "model_id": row["model_id"],
        "status": row["status"],
        "started_at": row["started_at"],
        "duration_ms": row["duration_ms"],
        "input_summary": "本地模型请求；未保存提示词正文。",
        "parameters": {
            "prompt_sha256": row["prompt_sha256"],
            "prompt_tokens": row["prompt_tokens"],
            "completion_tokens": row["completion_tokens"],
        },
        "output_summary": (
            f"模型生成 {row['completion_tokens']} 个 token。"
            if row["completion_tokens"] is not None
            else "本地模型调用已完成。"
            if row["status"] == "success"
            else "本地模型调用失败。"
        ),
        "error_summary": (
            f"本地模型调用失败（{row['error_type']}）。"
            if row["status"] == "failed"
            else ""
        ),
        "evidence_ids": [],
    }
    if admin:
        event.update(
            {
                "server_id": "ollama-local",
                "server_name": "本地 Ollama",
                "server_version": "unknown",
                "source": "qwen",
                "finished_at": row["finished_at"],
                "permission_info": "仅调用本机配置的 Ollama 模型；提示词正文不入日志。",
                "error_type": row["error_type"],
            }
        )
    return event


_EVENT_COLUMNS = """
    task_id, event_id, step_id, event_type, tool_name, server_id, server_name,
    server_version, source, status, started_at, finished_at, duration_ms,
    input_summary, parameters_json, output_summary, error_summary,
    permission_info, evidence_ids_json
"""


def get_task_execution(task_id: str, admin: bool = False) -> dict | None:
    initialize_schema()
    with _connect() as conn:
        task = conn.execute(
            """SELECT task_id, status, task_summary, started_at, finished_at
               FROM execution_tasks WHERE task_id = ?""",
            (task_id,),
        ).fetchone()
        if task is None:
            return None
        rows = conn.execute(
            f"""SELECT {_EVENT_COLUMNS} FROM execution_events
                WHERE task_id = ? ORDER BY started_at, step_id""",
            (task_id,),
        ).fetchall()
        model_rows = conn.execute(
            """SELECT event_id, task_id, step_id, model_id, prompt_sha256, status,
                      started_at, finished_at, duration_ms, prompt_tokens,
                      completion_tokens, error_type
               FROM execution_model_events WHERE task_id = ?
               ORDER BY started_at, step_id""",
            (task_id,),
        ).fetchall()
    events = [_event_payload(row, admin=admin) for row in rows]
    events.extend(_model_event_payload(row, admin=admin) for row in model_rows)
    events.sort(key=lambda event: (event["started_at"], event["step_id"]))
    return {
        "task": dict(task),
        "events": events,
        "evidence": get_task_evidence(task_id),
        "claims": get_task_claims(task_id),
        "counts": {
            "total": len(events),
            "success": sum(event["status"] == "success" for event in events),
            "failed": sum(event["status"] == "failed" for event in events),
        },
    }


def record_claim_evidence(task_id: str, claim_text: str, evidence_id: str | None = None) -> int:
    """Persist one answer claim and the evidence id it relies on (if any)."""
    initialize_schema()
    with _connect() as conn:
        cursor = conn.execute(
            """INSERT INTO claim_evidence (task_id, claim_text, evidence_id, created_at)
               VALUES (?, ?, ?, ?)""",
            (task_id, redact_text(claim_text, 500), evidence_id, _now()),
        )
        return int(cursor.lastrowid)


def record_artifact(tool: str, content: str, limit: int = 2000) -> str:
    """Store a truncated, hashed excerpt of a tool result for replay."""
    initialize_schema()
    excerpt = (content or "")[:limit]
    digest = hashlib.sha256((content or "").encode("utf-8")).hexdigest()
    with _connect() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO artifact (sha256, tool, content_excerpt, created_at)
               VALUES (?, ?, ?, ?)""",
            (digest, redact_text(tool or "unknown", 120), redact_text(excerpt, limit), _now()),
        )
    return digest


def get_task_claims(task_id: str) -> list[dict]:
    initialize_schema()
    with _connect() as conn:
        rows = conn.execute(
            """SELECT claim_id, claim_text, evidence_id, created_at FROM claim_evidence
               WHERE task_id = ? ORDER BY claim_id""",
            (task_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_task_evidence(task_id: str) -> list[dict]:
    initialize_schema()
    with _connect() as conn:
        rows = conn.execute(
            """SELECT evidence_id, source_url, source_host, source_tool, first_seen_at
               FROM execution_evidence WHERE task_id = ? ORDER BY first_seen_at""",
            (task_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_task_sources(task_id: str) -> list[dict]:
    initialize_schema()
    with _connect() as conn:
        rows = conn.execute(
            """SELECT source_url, source_tool FROM execution_evidence
               WHERE task_id = ? ORDER BY source_host, source_url LIMIT 30""",
            (task_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_admin_execution_events(task_id: str | None = None, limit: int = 500) -> list[dict]:
    initialize_schema()
    safe_limit = min(max(int(limit), 1), 1000)
    with _connect() as conn:
        if task_id:
            rows = conn.execute(
                f"""SELECT {_EVENT_COLUMNS} FROM execution_events
                    WHERE task_id = ? ORDER BY started_at DESC LIMIT ?""",
                (task_id, safe_limit),
            ).fetchall()
        else:
            rows = conn.execute(
                f"""SELECT {_EVENT_COLUMNS} FROM execution_events
                    ORDER BY started_at DESC LIMIT ?""",
                (safe_limit,),
            ).fetchall()
        if task_id:
            model_rows = conn.execute(
                """SELECT event_id, task_id, step_id, model_id, prompt_sha256, status,
                          started_at, finished_at, duration_ms, prompt_tokens,
                          completion_tokens, error_type
                   FROM execution_model_events WHERE task_id = ?
                   ORDER BY started_at DESC LIMIT ?""",
                (task_id, safe_limit),
            ).fetchall()
        else:
            model_rows = conn.execute(
                """SELECT event_id, task_id, step_id, model_id, prompt_sha256, status,
                          started_at, finished_at, duration_ms, prompt_tokens,
                          completion_tokens, error_type
                   FROM execution_model_events
                   ORDER BY started_at DESC LIMIT ?""",
                (safe_limit,),
            ).fetchall()
    events = [_event_payload(row, admin=True) for row in rows]
    events.extend(_model_event_payload(row, admin=True) for row in model_rows)
    events.sort(key=lambda event: event["started_at"], reverse=True)
    return events[:safe_limit]


