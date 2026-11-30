
"""
Global Brain - 619项资源最终分类脚本

分类原则：
1. resource_category：资源本身是什么，依据名称、资产类别、功能、技术栈。
2. access_method：资源入口是什么，主要依据原始链接。
3. adapter_type：后续接入时应采用的适配器类型。
4. 不根据普通网站首页推断 REST API。
5. 不根据 GitHub 仓库推断 REST API。
6. 不重新导入 Excel，不删除现有数据库记录。

数据库：PostgreSQL / globalbrain
数据表：source_registry
"""

import os
import re
import csv
import json
from pathlib import Path
from datetime import datetime
from urllib.parse import urlparse

import psycopg2
from psycopg2.extras import RealDictCursor


# ============================================================
# 1. 数据库配置
# ============================================================

DB_CONFIG = {
    "host": os.getenv("PGHOST", "localhost"),
    "port": int(os.getenv("PGPORT", "5432")),
    "dbname": os.getenv("PGDATABASE", "globalbrain"),
    "user": os.getenv("PGUSER", "globalbrain"),
    "password": os.getenv("PGPASSWORD", ""),
}


# ============================================================
# 2. 路径配置
# ============================================================

PROJECT_ROOT = Path(__file__).resolve().parent
REPORT_DIR = PROJECT_ROOT / "reports"
REPORT_DIR.mkdir(parents=True, exist_ok=True)


# ============================================================
# 3. 通用工具
# ============================================================

def clean(value):
    if value is None:
        return ""
    return str(value).strip()


def has_any(text, keywords):
    text = clean(text).lower()
    return any(k.lower() in text for k in keywords)


def has_word(text, word):
    return re.search(
        rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])",
        clean(text),
        re.IGNORECASE
    ) is not None


def normalize_url(value):
    """
    规范化 Excel 中的链接：
    github.com/xxx -> https://github.com/xxx
    —、空值 -> 空字符串
    """

    value = clean(value)

    if value in ("", "-", "—", "无", "待补充", "None", "nan"):
        return ""

    value = value.strip()

    if value.startswith("//"):
        value = "https:" + value

    elif not value.startswith(("http://", "https://")):
        value = "https://" + value

    return value.rstrip("/")


def get_domain(url):
    if not url:
        return ""

    try:
        parsed = urlparse(url)
        return parsed.netloc.lower().split(":")[0].removeprefix("www.")
    except Exception:
        return ""


def get_path(url):
    if not url:
        return ""

    try:
        return urlparse(url).path.lower()
    except Exception:
        return ""


# ============================================================
# 4. 资源本身的类型
#    依据资产类别、名称、核心功能、技术栈
# ============================================================

CATEGORY_LABELS = {
    "software_library": "软件库/框架",
    "model": "模型",
    "model_platform": "模型平台",
    "dataset": "数据集",
    "database_knowledgebase": "数据库/知识库",
    "data_service": "数据服务",
    "standard_vocabulary": "标准/词表",
    "protocol": "协议/规范",
    "infrastructure": "基础设施/平台",
    "web_portal": "网页门户",
    "other_resource": "其他资源",
    "unknown": "待人工核验",
}


def classify_resource_category(name, asset, function, tech, url):
    """
    判断资源本身是什么。
    注意：不根据 URL 是 GitHub 就直接判定资源类型。
    """

    text = " ".join([
        clean(name),
        clean(asset),
        clean(function),
        clean(tech)
    ]).lower()

    # ---------- 模型平台 ----------
    if has_any(text, [
        "hugging face hub", "huggingface hub",
        "modelscope", "魔搭",
        "模型平台", "模型托管平台",
        "replicate", "ollama library"
    ]):
        return "model_platform", 0.96, "名称或功能表明其为模型平台"

    # ---------- 模型 ----------
    if has_any(asset, [
        "开放权重模型", "基础模型", "预训练模型",
        "大语言模型", "预测模型", "机器学习模型",
        "模型"
    ]):
        return "model", 0.94, "资产类别明确指向模型"

    if has_any(name, [
        "DeepSeek", "Qwen", "Llama", "Mistral",
        "AlphaFold", "ESMFold", "ESMFold",
        "RFdiffusion", "BERT", "RoBERTa"
    ]) and has_any(function, [
        "模型", "推理", "训练", "预测", "生成"
    ]):
        return "model", 0.88, "名称与功能表明其为模型"

    # ---------- 协议 ----------
    if has_any(asset, ["协议", "通信规范", "交换协议"]):
        return "protocol", 0.95, "资产类别明确指向协议"

    if has_any(name, [
        "MCP Protocol", "SiLA2", "SBOL"
    ]) and has_any(asset + function, ["协议", "标准"]):
        return "protocol", 0.85, "名称和描述指向协议规范"

    # ---------- 标准和词表 ----------
    if has_any(asset, [
        "标准", "词表", "术语", "编码体系",
        "分类体系", "本体", "规范"
    ]):
        return "standard_vocabulary", 0.94, "资产类别指向标准或词表"

    if has_any(function, [
        "标准规范", "术语体系", "本体标准",
        "分类标准", "编码标准"
    ]):
        return "standard_vocabulary", 0.85, "功能描述指向标准或词表"

    # ---------- 数据集 ----------
    if has_any(asset, [
        "数据集", "开放数据集", "训练数据",
        "遥感影像数据集"
    ]):
        return "dataset", 0.95, "资产类别明确指向数据集"

    if has_any(function, [
        "数据集下载", "数据集托管",
        "公开数据集", "训练语料"
    ]):
        return "dataset", 0.88, "功能描述指向数据集"

    # ---------- 数据库和知识库 ----------
    if has_any(asset, [
        "数据库", "知识库", "图数据库",
        "知识图谱", "数据仓库"
    ]):
        return "database_knowledgebase", 0.95, "资产类别指向数据库或知识库"

    if has_any(function, [
        "数据库查询", "知识图谱查询",
        "结构化数据存储", "实体关系数据库"
    ]):
        return "database_knowledgebase", 0.88, "功能描述指向数据库或知识库"

    if has_any(name, [
        "Wikidata", "DBpedia", "Neo4j",
        "PostgreSQL", "MongoDB", "MySQL",
        "Elasticsearch", "ChEMBL", "UniProt"
    ]):
        return "database_knowledgebase", 0.86, "名称命中已知数据库或知识库"

    # ---------- 软件库和框架 ----------
    if has_any(asset, [
        "框架", "引擎", "Python 库", "Python库",
        "软件库", "开发库", "工具包", "SDK",
        "算法库", "分析库", "微调工具",
        "部署工具", "可视化库", "仿真软件",
        "计算软件", "桌面软件", "插件"
    ]):
        return "software_library", 0.94, "资产类别指向软件或开发工具"

    if has_any(function, [
        "工作流编排", "分布式计算",
        "模型训练与推理", "推理加速",
        "路径规划", "系统仿真", "分子对接",
        "空间数据处理", "三维地球可视化",
        "数据处理工具", "软件开发框架",
        "计算引擎", "模型部署"
    ]):
        return "software_library", 0.85, "功能描述指向软件工具或框架"

    # ---------- 数据服务 ----------
    if has_any(asset, [
        "数据服务", "在线数据服务",
        "实时数据服务", "API服务",
        "查询服务"
    ]):
        return "data_service", 0.94, "资产类别明确指向数据服务"

    if has_any(function, [
        "提供数据查询接口",
        "在线查询服务",
        "实时数据接口",
        "指标查询服务",
        "数据检索服务"
    ]):
        return "data_service", 0.88, "功能描述指向数据服务"

    # ---------- 基础设施 ----------
    if has_any(asset, [
        "基础设施", "云平台", "计算平台",
        "存储平台", "数据基础设施"
    ]):
        return "infrastructure", 0.92, "资产类别指向基础设施"

    # ---------- 网页门户 ----------
    if has_any(asset, [
        "网页门户", "信息门户", "网站门户",
        "在线平台"
    ]):
        return "web_portal", 0.90, "资产类别指向网页门户"

    # ---------- 数据资源 ----------
    if has_any(asset, [
        "事件数据", "航班数据", "船舶数据",
        "气象数据", "贸易数据", "人口数据",
        "统计数据", "地理数据", "海洋数据",
        "遥感数据", "能源数据", "农业数据",
        "金融数据", "冲突事件", "健康数据",
        "临床数据", "基因数据", "结构数据",
        "监测数据", "长期序列", "披露数据"
    ]):
        return "data_service", 0.78, "资产类别指向专业领域数据资源"

    # ---------- 有明确资产类别，但无法细分 ----------
    if asset:
        return "other_resource", 0.60, "已有资产类别，但无法可靠映射到更细类型"

    # ---------- 最后兜底 ----------
    return "unknown", 0.35, "缺少足够的资源类型信息"


# ============================================================
# 5. 获取入口类型
#    主要依据链接本身判断
# ============================================================

ACCESS_LABELS = {
    "rest_api": "REST API 接口",
    "graphql_api": "GraphQL 接口",
    "sparql_endpoint": "SPARQL 查询端点",
    "code_repository": "代码仓库",
    "model_hub": "模型托管平台",
    "dataset_repository": "数据集托管/下载平台",
    "data_download": "数据下载入口",
    "database_endpoint": "数据库连接入口",
    "documentation": "技术文档",
    "web_portal": "官方网站/网页门户",
    "standards_portal": "标准/词表网站",
    "missing_link": "缺少链接",
    "unknown_link": "链接类型待核验",
}


def classify_access_method(url):
    """
    主要通过链接判断获取入口类型。

    关键原则：
    - github.com -> 代码仓库，不等于 API
    - 普通官网 -> 网站入口，不等于 API
    - 只有明确 API endpoint / 路径才判为 API
    """

    if not url:
        return "missing_link", 0.98, "原始链接为空或未提供"

    domain = get_domain(url)
    path = get_path(url)
    full = url.lower()

    # ---------- 明确 SPARQL 端点 ----------
    if (
        "sparql" in domain
        or "sparql" in path
        or "query.wikidata.org" in domain
    ):
        return "sparql_endpoint", 0.98, "链接明确指向 SPARQL 查询端点"

    # ---------- 明确 REST API ----------
    api_domains = [
        "api.worldbank.org",
        "api.openalex.org",
        "api.crossref.org",
        "api.openalex.org",
        "eutils.ncbi.nlm.nih.gov",
        "clinicaltrials.gov/api",
        "api.github.com",
        "api.fda.gov",
        "api.un.org",
        "api.open-meteo.com",
    ]

    if any(x in full for x in api_domains):
        return "rest_api", 0.98, "链接域名明确为 API 服务入口"

    if (
        domain.startswith("api.")
        or "/api/" in path
        or path.endswith("/api")
        or "/rest/" in path
        or "/v1/" in path
        or "/v2/" in path
    ):
        return "rest_api", 0.91, "链接包含明确的 API 或 REST 路径"

    # ---------- GraphQL ----------
    if "graphql" in domain or "graphql" in path:
        return "graphql_api", 0.96, "链接明确指向 GraphQL 入口"

    # ---------- GitHub / GitLab 等代码仓库 ----------
    code_hosts = [
        "github.com",
        "gitlab.com",
        "bitbucket.org",
        "codeberg.org",
        "gitee.com",
    ]

    if any(domain == host or domain.endswith("." + host) for host in code_hosts):
        return "code_repository", 0.98, "链接指向代码托管仓库"

    # ---------- 模型托管平台 ----------
    if domain in [
        "huggingface.co",
        "www.huggingface.co",
        "modelscope.cn",
    ]:
        return "model_hub", 0.97, "链接指向模型托管平台"

    # ---------- 数据集托管平台 ----------
    dataset_hosts = [
        "kaggle.com",
        "zenodo.org",
        "figshare.com",
        "dataverse.harvard.edu",
        "data.world",
        "data.humdata.org",
        "registry.opendata.aws",
        "datasetsearch.research.google.com",
    ]

    if any(domain == host or domain.endswith("." + host) for host in dataset_hosts):
        return "dataset_repository", 0.96, "链接指向数据集托管或下载平台"

    # ---------- 直接下载入口 ----------
    download_extensions = [
        ".csv", ".xlsx", ".xls", ".json",
        ".zip", ".gz", ".tar", ".parquet",
        ".rdf", ".owl", ".ttl", ".nt",
        ".pdf", ".shp", ".tif", ".tiff",
        ".nc", ".h5", ".hdf5"
    ]

    if any(path.endswith(ext) for ext in download_extensions):
        return "data_download", 0.95, "链接指向可识别的数据或文件格式"

    # ---------- 文档站点 ----------
    documentation_hosts = [
        "readthedocs.io",
        "readthedocs.org",
        "readthedocs.com",
        "docs.rs",
    ]

    if any(domain.endswith(host) for host in documentation_hosts):
        return "documentation", 0.95, "链接指向技术文档站点"

    if domain.startswith("docs.") or "/docs/" in path or "/documentation/" in path:
        return "documentation", 0.88, "链接路径指向技术文档"

    # ---------- 标准和词表网站 ----------
    standard_hosts = [
        "w3.org",
        "schema.org",
        "ontologyportal.org",
        "snomed.org",
        "loinc.org",
        "hl7.org",
        "sbolstandard.org",
    ]

    if any(domain == host or domain.endswith("." + host) for host in standard_hosts):
        return "standards_portal", 0.93, "链接指向标准或词表官方网站"

    # ---------- 数据库连接入口 ----------
    if any(x in full for x in [
        "jdbc:", "postgresql://", "mongodb://",
        "mysql://", "neo4j://", "redis://"
    ]):
        return "database_endpoint", 0.98, "链接为数据库连接地址"

    # ---------- 其他链接 ----------
    # 普通网站域名只标记为官方网站，不推断 API。
    if domain:
        return "web_portal", 0.72, "链接指向普通官方网站，未发现明确 API 端点"

    return "unknown_link", 0.30, "链接格式无法识别"


# ============================================================
# 6. 适配器类型
# ============================================================

def infer_adapter(access_method, category):
    mapping = {
        "rest_api": "http_adapter",
        "graphql_api": "graphql_adapter",
        "sparql_endpoint": "sparql_adapter",
        "code_repository": "repository_adapter",
        "model_hub": "model_hub_adapter",
        "dataset_repository": "dataset_adapter",
        "data_download": "download_adapter",
        "database_endpoint": "database_adapter",
        "documentation": "documentation_adapter",
        "web_portal": "web_adapter",
        "standards_portal": "standards_adapter",
        "missing_link": "manual_discovery",
        "unknown_link": "manual_review",
    }

    return mapping.get(access_method, "manual_review")


# ============================================================
# 7. 认证判断
#    不根据普通网址猜测认证方式
# ============================================================

def infer_auth(access_method):
    if access_method in [
        "missing_link",
        "unknown_link",
        "documentation",
        "standards_portal",
        "web_portal",
        "code_repository",
    ]:
        return "待核验"

    if access_method in [
        "rest_api",
        "graphql_api",
        "sparql_endpoint",
        "model_hub",
        "dataset_repository",
        "data_download",
    ]:
        return "需检查官方文档"

    if access_method == "database_endpoint":
        return "数据库凭据"

    return "待核验"


# ============================================================
# 8. 接入建议
# ============================================================

def integration_strategy(access_method, category):
    strategies = {
        "rest_api": "获取官方 API 文档，确认 endpoint、参数、认证和限流",
        "graphql_api": "获取 GraphQL schema，确认查询入口和认证",
        "sparql_endpoint": "确认 SPARQL endpoint，设计查询模板",
        "code_repository": "检查 README、安装方式、依赖和运行示例；不能直接视为 API",
        "model_hub": "确认模型/数据仓库类型、下载方式、许可和访问令牌",
        "dataset_repository": "检查数据集文件、格式、许可、下载和更新频率",
        "data_download": "下载文件并解析格式，记录数据版本和许可",
        "database_endpoint": "配置数据库连接、账号和权限",
        "documentation": "从文档中进一步寻找 API、SDK 或下载入口",
        "web_portal": "检查网站是否另有 API、下载入口或可用数据页面",
        "standards_portal": "检查标准文件、术语文件和机器可读下载入口",
        "missing_link": "需要补充官方网站或资源入口",
        "unknown_link": "需要人工确认链接实际用途",
    }

    return strategies.get(access_method, "待核验")


# ============================================================
# 9. 数据库字段准备
# ============================================================

def ensure_columns(conn):
    sql = """
    ALTER TABLE source_registry
        ADD COLUMN IF NOT EXISTS resource_category TEXT,
        ADD COLUMN IF NOT EXISTS access_method TEXT,
        ADD COLUMN IF NOT EXISTS auth_type TEXT,
        ADD COLUMN IF NOT EXISTS adapter_label TEXT,
        ADD COLUMN IF NOT EXISTS classification_confidence DOUBLE PRECISION,
        ADD COLUMN IF NOT EXISTS classification_reason TEXT,
        ADD COLUMN IF NOT EXISTS integration_strategy TEXT;
    """

    with conn.cursor() as cur:
        cur.execute(sql)

    conn.commit()


# ============================================================
# 10. 读取原始数据
# ============================================================

def load_resources(conn):
    sql = """
    SELECT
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
        connector_status,
        raw_data
    FROM source_registry
    ORDER BY resource_name;
    """

    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(sql)
        return cur.fetchall()


def get_raw_value(raw, *keys):
    if not isinstance(raw, dict):
        return ""

    for key in keys:
        value = raw.get(key)
        if value not in (None, ""):
            return clean(value)

    return ""


# ============================================================
# 11. 主流程
# ============================================================

def main():

    if not DB_CONFIG["password"]:
        raise RuntimeError(
            "未设置 PGPASSWORD，请先在 PowerShell 设置数据库密码。"
        )

    print("=" * 60)
    print("Global Brain 619项资源分类程序")
    print("=" * 60)

    print("\n正在连接 PostgreSQL...")

    conn = psycopg2.connect(**DB_CONFIG)

    try:
        ensure_columns(conn)

        rows = load_resources(conn)

        print(f"数据库读取资源：{len(rows)} 条")
        print("开始分类...\n")

        results = []

        for row in rows:

            raw = row.get("raw_data") or {}

            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except Exception:
                    raw = {}

            name = clean(row.get("resource_name"))

            original_url = clean(row.get("source_url"))

            # 原始字段优先读取数据库列；
            # 如果数据库列为空，再从 raw_data 取值。
            asset = clean(row.get("asset_category")) or get_raw_value(
                raw, "资产类别"
            )

            function = clean(row.get("core_function")) or get_raw_value(
                raw, "核心功能定位"
            )

            tech = clean(row.get("tech_stack")) or get_raw_value(
                raw, "技术栈/语言"
            )

            license_name = clean(row.get("license")) or get_raw_value(
                raw, "许可证（原目录记录）"
            )

            url = normalize_url(original_url)

            # 第一维：资源本身是什么
            category, category_conf, category_reason = (
                classify_resource_category(
                    name, asset, function, tech, url
                )
            )

            # 第二维：从哪里获取
            access, access_conf, access_reason = (
                classify_access_method(url)
            )

            adapter = infer_adapter(access, category)

            auth = infer_auth(access)

            strategy = integration_strategy(access, category)

            # 综合置信度：资源分类与链接识别分开考虑
            confidence = round(
                min(category_conf, access_conf), 2
            )

            if category == "unknown" or access == "unknown_link":
                confidence = min(confidence, 0.40)

            reason = (
                f"资源类型：{category_reason}；"
                f"获取入口：{access_reason}"
            )

            result = {
                "resource_id": row["resource_id"],
                "resource_name": name,
                "domain_code": clean(row.get("domain_code")),
                "module_code": clean(row.get("module_code")),
                "asset_category": asset,
                "core_function": function,
                "tech_stack": tech,
                "license": license_name,
                "original_url": original_url,
                "normalized_url": url,

                "resource_category": category,
                "resource_type": CATEGORY_LABELS.get(
                    category, "待人工核验"
                ),

                "access_method": access,
                "access_method_label": ACCESS_LABELS.get(
                    access, "待人工核验"
                ),

                "adapter_type": adapter,
                "adapter_label": ACCESS_LABELS.get(
                    access, "待人工核验"
                ),

                "auth_type": auth,
                "classification_confidence": confidence,
                "classification_reason": reason,
                "integration_strategy": strategy,
            }

            results.append(result)

        # ====================================================
        # 12. 更新数据库
        # ====================================================

        update_sql = """
        UPDATE source_registry
        SET
            resource_category = %(resource_category)s,
            resource_type = %(resource_type)s,
            access_method = %(access_method)s,
            adapter_type = %(adapter_type)s,
            adapter_label = %(adapter_label)s,
            auth_type = %(auth_type)s,
            classification_confidence = %(classification_confidence)s,
            classification_reason = %(classification_reason)s,
            integration_strategy = %(integration_strategy)s
        WHERE resource_id = %(resource_id)s;
        """

        print("正在批量更新 PostgreSQL...")

        with conn.cursor() as cur:
            cur.executemany(update_sql, results)

        conn.commit()

        # ====================================================
        # 13. 统计
        # ====================================================

        category_counts = {}
        access_counts = {}
        adapter_counts = {}

        for item in results:

            category = item["resource_category"]
            access = item["access_method"]
            adapter = item["adapter_type"]

            category_counts[category] = (
                category_counts.get(category, 0) + 1
            )

            access_counts[access] = (
                access_counts.get(access, 0) + 1
            )

            adapter_counts[adapter] = (
                adapter_counts.get(adapter, 0) + 1
            )

        # ====================================================
        # 14. 输出报告
        # ====================================================

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        csv_path = REPORT_DIR / (
            f"resource_classification_final_{timestamp}.csv"
        )

        json_path = REPORT_DIR / (
            f"resource_classification_final_{timestamp}.json"
        )

        if results:
            with open(
                csv_path,
                "w",
                newline="",
                encoding="utf-8-sig"
            ) as f:

                writer = csv.DictWriter(
                    f,
                    fieldnames=list(results[0].keys())
                )

                writer.writeheader()
                writer.writerows(results)

            with open(
                json_path,
                "w",
                encoding="utf-8"
            ) as f:

                json.dump(
                    results,
                    f,
                    ensure_ascii=False,
                    indent=2
                )

        # ====================================================
        # 15. 打印统计结果
        # ====================================================

        print("\n" + "=" * 55)
        print("一、资源本身类型统计")
        print("=" * 55)

        for key, count in sorted(
            category_counts.items(),
            key=lambda x: -x[1]
        ):
            label = CATEGORY_LABELS.get(key, key)
            print(f"{label:20s} {count:4d}")

        print("\n" + "=" * 55)
        print("二、获取入口类型统计（主要依据链接）")
        print("=" * 55)

        for key, count in sorted(
            access_counts.items(),
            key=lambda x: -x[1]
        ):
            label = ACCESS_LABELS.get(key, key)
            print(f"{label:24s} {count:4d}")

        print("\n" + "=" * 55)
        print("三、适配器类型统计")
        print("=" * 55)

        for key, count in sorted(
            adapter_counts.items(),
            key=lambda x: -x[1]
        ):
            print(f"{key:24s} {count:4d}")

        missing = access_counts.get("missing_link", 0)
        uncertain = access_counts.get("unknown_link", 0)

        print("\n" + "=" * 55)
        print("四、执行结果")
        print("=" * 55)

        print(f"总资源数量：{len(results)}")
        print(f"缺少链接：{missing}")
        print(f"链接类型待核验：{uncertain}")
        print("数据库更新：成功")
        print(f"CSV 报告：{csv_path}")
        print(f"JSON 报告：{json_path}")

        print("\n分类完成。")

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


if __name__ == "__main__":
    main()
