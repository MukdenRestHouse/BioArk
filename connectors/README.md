# Connector 开发规范

每个连接器建议统一实现：
- `health_check()`：检查接口可用性
- `fetch()`：获取原始数据
- `normalize()`：映射到内部标准字段
- `persist()`：写入知识底座
- `provenance`：记录来源 URL、资源 ID、抓取时间、版本/许可
- `rate_limit/retry/cache`：限流、重试、缓存

先按领域分目录，不要求每个资源单独建一个 MCP Server。

## Resource Expansion Agent 生成器

“资源自治中心”可为已评估为 `candidate` 的资源生成只读 REST MCP 脚手架，写入 `connectors/generated/<proposal-id>/`，并将清单暂存到共享 SQLite MCP Registry。生成器目前要求操作员提供已核验的 HTTPS endpoint、工具名与用途；只做 Python 编译/AST 检查，不运行新代码。

生成状态为 `review_required`。经人工审批后仅变为 `approved_for_manual_release`，仍须在本地审核实现、验证许可和 API 语义、运行契约测试，再由操作员手动配置和启用 MCP server。没有支持其他 adapter strategy 时，不应把它描述为已生成适配器。

自动监控当前只对 SQLite `resources` 表中已登记的 HTTPS URL 发有界并发 HEAD 请求；它不下载网页正文、不跟随跳转，也不代表 API schema 或数据内容已经验证。知识图谱记录存入本地 SQLite，按来源资源和每条记录所带证据保存溯源。
