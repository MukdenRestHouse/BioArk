"""Export read-only JSONL snapshots + manifest for the local SQLite archives.

Usage:
    python -m scripts.export_snapshot [--out snapshots/2026-12-24]
    python -m scripts.export_snapshot --only registry

The .db files are git-ignored; this produces a reproducible, diffable snapshot
(no user chat content, no secrets) that lets anyone recompute the catalogue
counts (619 resources) and the price archive observations (463 rows / 75 days).
"""
import argparse
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DBS = {
    "registry": ROOT / "resource_registry" / "registry.db",
    "price_archive": ROOT / "resource_registry" / "price_archive.db",
}
# Tables that contain user-supplied free text or transient execution data are excluded.
EXCLUDED_PREFIXES = ("execution_", "sqlite_", "resource_ontology_fts_")


def export_db(name: str, db_path: Path, out_dir: Path):
    if not db_path.exists():
        return {"name": name, "db": str(db_path), "missing": True}
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    tables = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "name": name,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tables": [],
    }
    for table in tables:
        if table.startswith(EXCLUDED_PREFIXES) or table == "resource_ontology_fts":
            continue
        try:
            rows = conn.execute(f'SELECT * FROM "{table}"').fetchall()
        except sqlite3.DatabaseError:
            continue
        file_name = f"{name}__{table}.jsonl"
        path = out_dir / file_name
        with path.open("w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(dict(row), ensure_ascii=False, default=str) + "\n")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest["tables"].append(
            {"table": table, "rows": len(rows), "file": file_name, "sha256": digest}
        )
    conn.close()
    return manifest


def main():
    parser = argparse.ArgumentParser(description="Export read-only DB snapshots.")
    parser.add_argument(
        "--out",
        default=str(ROOT / "snapshots" / datetime.now().strftime("%Y-%m-%d")),
    )
    parser.add_argument("--only", choices=sorted(DEFAULT_DBS), default=None)
    args = parser.parse_args()
    out_dir = Path(args.out)
    results = []
    for name, db_path in DEFAULT_DBS.items():
        if args.only and name != args.only:
            continue
        results.append(export_db(name, db_path, out_dir))
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for item in results:
        if item.get("missing"):
            print(f"{item['name']}: not found at {item['db']}")
            continue
        total = sum(table["rows"] for table in item["tables"])
        print(f"{item['name']}: {len(item['tables'])} tables, {total} rows -> {out_dir}")
    print(f"manifest: {manifest_path}")


if __name__ == "__main__":
    main()
