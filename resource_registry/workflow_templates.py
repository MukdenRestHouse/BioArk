"""Load and match professional workflow templates stored under ``workflows/``."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any


WORKFLOW_DIR = Path(__file__).resolve().parent.parent / "workflows"


def _parse_scalar(value: str) -> Any:
    value = value.strip()
    if not value:
        return ""
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part) for part in inner.split(",")]
    if value.lower() in {"true", "false"}:
        return value.lower() == "true"
    if re.fullmatch(r"-?\d+", value):
        return int(value)
    return value.strip("\"'")


def load_template(path: str | Path) -> dict[str, Any]:
    """Parse the small YAML subset used by workflow templates."""
    text = Path(path).read_text(encoding="utf-8")
    data: dict[str, Any] = {}
    current_list: list[Any] | None = None
    current_key: str | None = None
    current_item: dict[str, Any] | None = None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        line = raw.strip()
        if indent == 0:
            current_item = None
            if ":" in line:
                key, _, rest = line.partition(":")
                current_key = key.strip()
                rest = rest.strip()
                if rest:
                    data[current_key] = _parse_scalar(rest)
                    current_list = None
                else:
                    data[current_key] = []
                    current_list = data[current_key]
            continue
        if current_key is None:
            continue
        if line.startswith("- "):
            item = line[2:].strip()
            if ":" in item and current_list is not None:
                k, _, v = item.partition(":")
                current_item = {k.strip(): _parse_scalar(v)}
                current_list.append(current_item)
            else:
                current_list.append(_parse_scalar(item))
                current_item = None
        elif ":" in line:
            k, _, v = line.partition(":")
            target = current_item if current_item is not None else None
            if target is not None:
                target[k.strip()] = _parse_scalar(v)
            elif isinstance(data.get(current_key), list) and not data[current_key]:
                data[current_key] = {k.strip(): _parse_scalar(v)}
            elif isinstance(data.get(current_key), dict):
                data[current_key][k.strip()] = _parse_scalar(v)
    return data


def list_templates(directory: str | Path | None = None) -> list[dict[str, Any]]:
    base = Path(directory) if directory else WORKFLOW_DIR
    if not base.exists():
        return []
    templates = []
    for path in sorted(base.glob("*.yaml")):
        try:
            template = load_template(path)
        except (OSError, ValueError):
            continue
        template.setdefault("path", str(path))
        templates.append(template)
    return templates


def match_template(user_text: str, templates: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    text = (user_text or "").lower()
    if not text:
        return None
    for template in templates if templates is not None else list_templates():
        triggers = template.get("triggers") or {}
        keywords = triggers.get("keywords") if isinstance(triggers, dict) else None
        if not keywords:
            continue
        if any(str(keyword).lower() in text for keyword in keywords):
            return template
    return None
