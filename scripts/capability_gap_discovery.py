"""Propose public resource candidates from a capability gap or hard question.

The local Qwen model proposes candidate resources; this module validates the
structured response and every URL before anything is persisted. Proposals are
review material, not verified APIs and not connected resources.
"""

from __future__ import annotations

import ipaddress
import json
from typing import Any
from urllib.parse import urlsplit

import httpx

DISCOVERY_SCHEMA = {
    "type": "object",
    "required": ["candidates"],
    "properties": {
        "candidates": {
            "type": "array",
            "maxItems": 5,
            "items": {
                "type": "object",
                "required": [
                    "resource_name",
                    "source_url",
                    "domain_name",
                    "description",
                    "rationale",
                ],
                "properties": {
                    "resource_name": {"type": "string", "minLength": 2, "maxLength": 240},
                    "source_url": {"type": "string", "maxLength": 2048},
                    "domain_name": {"type": "string", "minLength": 2, "maxLength": 160},
                    "description": {"type": "string", "maxLength": 2000},
                    "license": {"type": "string", "maxLength": 500},
                    "access_method": {"type": "string", "maxLength": 500},
                    "rationale": {"type": "string", "minLength": 1, "maxLength": 1000},
                },
            },
        }
    },
}


def _public_https_url(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("source_url must be a public HTTPS URL no longer than 2048 characters")
    parsed = urlsplit(value.strip())
    host = parsed.hostname
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or host.casefold() == "localhost"
        or host.casefold().endswith(".localhost")
    ):
        raise ValueError("Only public HTTPS URLs without embedded credentials are accepted")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return value.strip()
    if not address.is_global:
        raise ValueError("Private, reserved, and local IP addresses are not accepted")
    raise ValueError("Use a public HTTPS hostname instead of an IP literal")


def validate_candidates(value: Any, max_candidates: int) -> list[dict[str, str]]:
    """Validate a structured model response before any candidate is persisted."""
    if not isinstance(value, dict) or not isinstance(value.get("candidates"), list):
        raise ValueError("Discovery response must contain a candidates array")
    rows = value["candidates"]
    if len(rows) > min(max_candidates, 5):
        raise ValueError(f"Too many candidates: at most {min(max_candidates, 5)} allowed")
    validated: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Each candidate must be an object")
        name = row.get("resource_name")
        domain = row.get("domain_name")
        rationale = row.get("rationale")
        for label, item, maximum in (
            ("resource_name", name, 240),
            ("domain_name", domain, 160),
            ("rationale", rationale, 1000),
        ):
            if not isinstance(item, str) or not item.strip() or len(item) > maximum:
                raise ValueError(f"{label} must contain 1–{maximum} characters")
        url = _public_https_url(row.get("source_url"))
        if url.casefold() in seen_urls:
            raise ValueError("Duplicate candidate source_url")
        seen_urls.add(url.casefold())
        validated.append(
            {
                "resource_name": name.strip(),
                "source_url": url,
                "domain_name": domain.strip(),
                "description": (row.get("description") or "").strip(),
                "license": (row.get("license") or "").strip(),
                "access_method": (row.get("access_method") or "").strip(),
                "rationale": rationale.strip(),
            }
        )
    return validated


async def discover_candidates(
    gap: str,
    *,
    model: str,
    ollama_url: str,
    max_candidates: int = 3,
) -> list[dict[str, str]]:
    """Ask the configured local Ollama model for candidate public resources."""
    if not isinstance(gap, str) or not gap.strip() or len(gap) > 4000:
        raise ValueError("gap must contain 1–4000 characters")
    if not isinstance(max_candidates, int) or isinstance(max_candidates, bool) or not 1 <= max_candidates <= 5:
        raise ValueError("max_candidates must be an integer between 1 and 5")
    system_prompt = (
        "你是资源发现 Agent。用户会遇到超出当前资源目录、难以回答或需要最新数据的问题。"
        "请根据给出的问题或能力缺口，提出少量可能补足该能力的公开资源候选。"
        "每条候选必须给出官方 HTTPS 首页或官方文档地址；只使用你知道确实存在的公开服务，"
        "不得编造域名、API 路径、许可或认证方式。不能确认时宁可返回空数组。"
        "description 描述资源实际提供什么；rationale 说明它为何能补足缺口；"
        "domain_name 填写业务领域名称（例如 科研证据与药物发现、公共卫生），不要填写域名；"
        "license 和 access_method 不确定时留空，不要猜测。"
        "你的输出只是待人工核实的候选，不表示接口可用、许可允许或已经接入。"
    )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps({"gap": gap.strip(), "max_candidates": max_candidates}, ensure_ascii=False)},
    ]
    async with httpx.AsyncClient(timeout=180, trust_env=False) as client:
        for attempt in range(2):
            request = {
                "model": model,
                "stream": False,
                "think": False,
                "format": DISCOVERY_SCHEMA,
                "options": {"temperature": 0},
                "messages": messages,
            }
            try:
                response = await client.post(
                    f"{ollama_url.rstrip('/')}/api/chat", json=request
                )
                response.raise_for_status()
                content = response.json()["message"]["content"]
                result = json.loads(content)
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                raise RuntimeError(f"Ollama resource discovery failed: {exc}") from exc
            try:
                return validate_candidates(result, max_candidates)
            except ValueError as exc:
                if attempt:
                    raise RuntimeError(
                        f"Ollama discovery remained invalid after one correction: {exc}"
                    ) from exc
                messages.extend(
                    [
                        {"role": "assistant", "content": content},
                        {
                            "role": "user",
                            "content": (
                                f"结果未通过校验：{exc}。请只返回符合原 JSON Schema 的完整 JSON，"
                                "确保所有 source_url 是真实存在的公开 HTTPS 官方地址；不确定则返回空数组。"
                            ),
                        },
                    ]
                )
    raise RuntimeError("Ollama discovery retry did not return a result.")
