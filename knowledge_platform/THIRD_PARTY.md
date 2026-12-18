# 复用来源与依赖

核对日期：2026-11-06。安装仅进入新工程，来源为 PyPI 与 npm；未使用 SemaPilot 接口或 SDK。精确解析版本见锁文件，以下为直接运行组件。

| 组件 | 本次版本/来源 | 许可 | 实际用途 |
|---|---|---|---|
| Boring Semantic Layer | 0.3.18 / PyPI | MIT | 指标语义表达与编译 |
| Ibis | 11.0.0 / PyPI | Apache-2.0 | 表达式与 DuckDB 后端 |
| DuckDB | 2.0.0 / PyPI | MIT | 临时进程中的历史查询 |
| SQLGlot | 30.29.0 / PyPI | MIT | 复用原执行器的 SQL 白名单校验 |
| FastAPI | 0.162.0 / PyPI | MIT | 自有 API |
| Uvicorn | 0.54.0 / PyPI | BSD-3-Clause | 本地 HTTP 服务 |
| Pydantic | 2.14.3 / PyPI | MIT | 请求契约 |
| React / React DOM | npm 锁文件 | MIT | 自有交互工作台 |
| Ant Design / Icons | npm 锁文件 | MIT | 表格、表单、抽屉、状态及图标 |
| Vite / TypeScript | npm 锁文件 | MIT / Apache-2.0 | 本地构建与类型检查 |
| pypdf | 6.21.4 / PyPI | BSD-3-Clause | PDF 文字层 |
| python-docx / openpyxl / python-pptx | 1.2.0 / 3.1.5 / 1.0.2 | MIT | Office 原生解析 |


## 再分发前待审查

依赖表为上游工程的历史记录，使用时以锁文件为准。内置的 NVIDIA Auto Ontology 类型定义保留 vendor/auto_ontology 下的来源记录与 LICENSE。
知识库实现位于 backend/kgsp/kb，按接口和测试独立实现。候选版不包含原内部知识库依赖。
其余代码及依赖的权属、许可和 NOTICE 仍须复核。本目录未选定整体许可证。
