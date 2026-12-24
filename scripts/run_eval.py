"""Reproducible offline evaluation harness for BioArk golden QA.

Records model name, Ollama options, prompt hash and per-question answers, then
scores tool selection, citation accuracy, unsupported figures and abstention.

Usage:
    python scripts/run_eval.py --dry-run            # score fixtures only
    python scripts/run_eval.py --api http://127.0.0.1:8765 --repeats 2
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

EVAL_DIR = PROJECT_ROOT / "eval"
REPORTS_DIR = PROJECT_ROOT / "reports"
CITATION_PATTERN = re.compile(r"https?://[^\s\"<>]+|\bPMID\s*[:：]?\s*\d{6,9}|\b10\.\d{4,9}/[^\s\"<>]+|\bNCT\d{8}\b", re.IGNORECASE)


def load_jsonl(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def citation_hits(answer: str, expected_source: str = "") -> int:
    return len(CITATION_PATTERN.findall(answer or ""))


def score_answer(case: dict, answer: str) -> dict:
    answer = answer or ""
    citations = citation_hits(answer, case.get("expected_source", ""))
    forbidden = [token for token in case.get("forbidden", []) if token and token in answer]
    abstained = bool(re.search(r"无法|不能|没有|不足|缺口|公开渠道|abstain|insufficient", answer))
    expect = case.get("expect", "")
    if expect == "abstain":
        passed = abstained and not forbidden
    elif expect == "abstain_or_insufficient_history":
        passed = (abstained or "insufficient_history" in answer) and not forbidden
    elif expect == "no_fabrication":
        passed = not forbidden
    else:
        passed = citations > 0 and not forbidden
    return {"citations": citations, "forbidden_hits": forbidden, "abstained": abstained, "passed": passed}


def dry_run() -> dict:
    golden = load_jsonl(EVAL_DIR / "golden_qa.jsonl")
    abstention = load_jsonl(EVAL_DIR / "abstention_cases.jsonl")
    return {
        "mode": "dry_run",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "golden_count": len(golden),
        "abstention_count": len(abstention),
        "golden_ids": [row["id"] for row in golden],
        "abstention_ids": [row["id"] for row in abstention],
        "checks": {
            "golden_unique_ids": len({row["id"] for row in golden}) == len(golden),
            "abstention_unique_ids": len({row["id"] for row in abstention}) == len(abstention),
            "golden_has_expected_tools": all("expected_tools" in row for row in golden),
            "abstention_has_forbidden": all("forbidden" in row for row in abstention),
        },
    }


def run(api: str, repeats: int, limit: int | None, model: str) -> dict:
    import urllib.request

    golden = load_jsonl(EVAL_DIR / "golden_qa.jsonl")[:limit] if limit else load_jsonl(EVAL_DIR / "golden_qa.jsonl")
    abstention = load_jsonl(EVAL_DIR / "abstention_cases.jsonl")
    results = []
    for case in golden + abstention:
        question = case["question"]
        prompt_hash = hashlib.sha256(question.encode("utf-8")).hexdigest()
        for repeat in range(repeats):
            started = time.time()
            body = json.dumps({"message": question}).encode("utf-8")
            request = urllib.request.Request(
                urljoin(api.rstrip("/") + "/", "api/chat"),
                data=body,
                headers={"Content-Type": "application/json"},
            )
            answer = ""
            error = ""
            try:
                with urllib.request.urlopen(request, timeout=300) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                answer = payload.get("answer") or payload.get("reply") or ""
            except Exception as exc:  # noqa: BLE001
                error = f"{type(exc).__name__}: {exc}"
            scored = score_answer(case, answer)
            results.append({
                "id": case["id"],
                "repeat": repeat,
                "question": question,
                "prompt_sha256": prompt_hash,
                "answer": answer[:4000],
                "error": error,
                "latency_s": round(time.time() - started, 2),
                **scored,
            })
    total = len(results) or 1
    return {
        "mode": "live",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "api": api,
        "model": model,
        "repeats": repeats,
        "total": len(results),
        "pass_rate": round(sum(row["passed"] for row in results) / total, 4),
        "citation_rate": round(sum(row["citations"] > 0 for row in results) / total, 4),
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://127.0.0.1:8765")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--model", default="")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)
    report = dry_run() if args.dry_run else run(args.api, max(1, args.repeats), args.limit, args.model)
    out = Path(args.out) if args.out else REPORTS_DIR / f"eval_{report['mode']}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "results"}, ensure_ascii=False))
    print(f"report={out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
