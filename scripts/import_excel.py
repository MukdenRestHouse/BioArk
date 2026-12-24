import argparse, json, hashlib
from pathlib import Path
from openpyxl import load_workbook
from resource_registry.db import connect, ensure_initial_schema

SHEET = "资源总表（619项）"

def val(row, idx):
    return row[idx] if idx < len(row) else None

def main():
    parser = argparse.ArgumentParser(description="Import the resource workbook into SQLite registry.")
    parser.add_argument("--excel", default="resource.xlsx")
    args = parser.parse_args()
    path = Path(args.excel)
    if not path.exists():
        raise SystemExit(f"Excel not found: {path.resolve()}")

    wb = load_workbook(path, read_only=True, data_only=True)
    if SHEET not in wb.sheetnames:
        raise SystemExit(f"Missing sheet: {SHEET}; found: {wb.sheetnames}")
    ws = wb[SHEET]

    inserted = 0
    skipped = 0
    ensure_initial_schema()
    with connect() as conn:
      for row_no, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not row or not val(row, 4):
            skipped += 1
            continue
        # Preserve source row identity; stable across repeated imports of this workbook.
        source_key = "|".join(str(val(row, i) or "") for i in range(10))
        rid = "GB-" + hashlib.sha1(source_key.encode("utf-8")).hexdigest()[:12].upper()
        raw = {
            "source_sheet": SHEET,
            "source_row": row_no,
            "source_values": list(row)
        }
        conn.execute("""
        INSERT INTO resources (
            resource_id, domain_code, domain_name, module_code, module_name,
            resource_name, asset_category, function_description, tech_stack,
            original_license, source_url, resource_type, access_method, auth_type,
            connector_status, storage_target, update_frequency, verification_note,
            raw_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(resource_id) DO UPDATE SET
            domain_code=excluded.domain_code, domain_name=excluded.domain_name,
            module_code=excluded.module_code, module_name=excluded.module_name,
            resource_name=excluded.resource_name, asset_category=excluded.asset_category,
            function_description=excluded.function_description, tech_stack=excluded.tech_stack,
            original_license=excluded.original_license, source_url=excluded.source_url,
            raw_json=excluded.raw_json
        """, (
            rid, val(row,0), val(row,1), val(row,2), val(row,3),
            str(val(row,4)), val(row,5), val(row,6), val(row,7),
            val(row,8), val(row,9),
            None, None, None, "未评估", None, None,
            "由资源总表导入；资源类型、接入方式、许可与可用性仍需逐项核验",
            json.dumps(raw, ensure_ascii=False, default=str)
        ))
        inserted += 1
      total = conn.execute("SELECT COUNT(*) FROM resources").fetchone()[0]
    print(f"Processed rows: {inserted}; skipped: {skipped}; registry total: {total}")
    if inserted != 619:
        print("WARNING: imported row count is not 619; inspect the workbook and sheet.")

if __name__ == "__main__":
    main()
