
import hashlib
import json
import getpass
from collections import defaultdict

import pandas as pd
import psycopg2
from psycopg2.extras import Json, execute_batch


EXCEL_FILE = "resource.xlsx"
SHEET_NAME = "资源总表（619项）"

# 数据库连接参数
DB_CONFIG = {
    "host": "localhost",
    "port": 5432,
    "dbname": "globalbrain",
    "user": "globalbrain",
}


def clean(value):
    """将 Excel 中的空值和特殊类型转换为可存储的数据。"""
    if pd.isna(value):
        return None

    if hasattr(value, "item"):
        value = value.item()

    return value


def make_resource_id(row, occurrence):
    """根据资源信息生成稳定 ID。"""
    key = "|".join([
        str(row.get("一级域代码") or ""),
        str(row.get("二级模块代码") or ""),
        str(row.get("资源/工具名称") or ""),
        str(row.get("链接（原目录记录）") or ""),
        str(occurrence),
    ])

    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]
    return f"res_{digest}"


def main():
    print("正在读取 Excel...")

    df = pd.read_excel(
        EXCEL_FILE,
        sheet_name=SHEET_NAME,
        dtype=object
    )

    required_columns = [
        "一级域代码",
        "一级域",
        "二级模块代码",
        "二级模块",
        "资源/工具名称",
        "资产类别",
        "核心功能定位",
        "技术栈/语言",
        "许可证（原目录记录）",
        "链接（原目录记录）",
        "资源类型（待核验）",
        "接入状态",
        "核验备注",
    ]

    missing = [c for c in required_columns if c not in df.columns]
    if missing:
        raise ValueError(f"Excel 缺少字段：{missing}")

    print(f"读取到 {len(df)} 条资源")

    password = getpass.getpass("请输入 PostgreSQL 密码：")
    conn = psycopg2.connect(
        **DB_CONFIG,
        password=password
    )

    # 统计重复资源键，避免相同资源生成相同 ID
    occurrences = defaultdict(int)
    records = []

    for _, series in df.iterrows():
        row = {k: clean(v) for k, v in series.to_dict().items()}

        name = row.get("资源/工具名称")
        if not name:
            raise ValueError("发现资源名称为空的记录，请先检查 Excel")

        key = "|".join([
            str(row.get("一级域代码") or ""),
            str(row.get("二级模块代码") or ""),
            str(name),
            str(row.get("链接（原目录记录）") or ""),
        ])

        occurrence = occurrences[key]
        occurrences[key] += 1

        resource_id = make_resource_id(row, occurrence)

        records.append((
            resource_id,
            name,
            row.get("一级域代码"),
            row.get("二级模块代码"),
            row.get("链接（原目录记录）"),
            row.get("许可证（原目录记录）"),
            row.get("资产类别"),
            row.get("核心功能定位"),
            row.get("技术栈/语言"),
            row.get("资源类型（待核验）"),
            row.get("接入状态"),
            row.get("核验备注"),
            Json(row),
        ))

    sql = """
    INSERT INTO source_registry (
        resource_id,
        resource_name,
        domain_code,
        module_code,
        source_url,
        license,
        asset_category,
        core_function,
        tech_stack,
        resource_type,
        source_status,
        verification_notes,
        raw_data
    )
    VALUES (
        %s, %s, %s, %s, %s, %s, %s,
        %s, %s, %s, %s, %s, %s
    )
    ON CONFLICT (resource_id)
    DO UPDATE SET
        resource_name = EXCLUDED.resource_name,
        domain_code = EXCLUDED.domain_code,
        module_code = EXCLUDED.module_code,
        source_url = EXCLUDED.source_url,
        license = EXCLUDED.license,
        asset_category = EXCLUDED.asset_category,
        core_function = EXCLUDED.core_function,
        tech_stack = EXCLUDED.tech_stack,
        resource_type = EXCLUDED.resource_type,
        source_status = EXCLUDED.source_status,
        verification_notes = EXCLUDED.verification_notes,
        raw_data = EXCLUDED.raw_data,
        updated_at = now();
    """

    try:
        with conn:
            with conn.cursor() as cur:
                execute_batch(cur, sql, records, page_size=100)

        print("导入完成！")
        print(f"本次处理资源：{len(records)} 条")

    finally:
        conn.close()


if __name__ == "__main__":
    main()
