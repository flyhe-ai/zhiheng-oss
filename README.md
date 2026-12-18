# 知衡 · 本地演示版

从一笔合成订单开始，查看 GMV 的公式、过滤条件和来源，比较候选定义，体验审核、发布和撤回。示例仅用于本地评估，仓库尚未选定开源许可证。

## 快速启动

已装好本机环境时，Windows 双击 [start-demo.cmd](start-demo.cmd)，等待服务启动后访问 [本地工作台](http://127.0.0.1:8627/)。首次进入自行创建管理员，密码至少 12 个字符。无默认账号。停止服务按 Ctrl+C，重启沿用同一工作空间。如果端口占用，先确认已有服务，或执行 `start-demo.cmd --port 8628`。

新检出目录需要 Python 3.12 和带 npm 的 Node.js 22.18+ 或 24。首次安装从 PyPI 和 npm 下载依赖，需联网。Linux 使用 `python3.12 -I tools/start_demo.py`。显式传入 `--install` 可重新安装和构建。源码中不包含虚拟环境和编译产物。容器配置见 [Docker 部署](docs/DEPLOY.md)。

## 试用路径

1. 从「问业务」点击「试算电商 GMV」，保留默认日期，依次点击「预览 SQL」和「执行只读试算」。在回执中核对 125.50 元。刷新后在记录中点击「查看」。同一提交标识重试只产生一个运行编号。
2. 本地 DuckDB 每个演示分区取最近 31 天的虚构订单。快照日 09 时 80 元、15 时 45.50 元，17 时的 900 元因订单类型为 10 排除。前一天合计 100 元，日环比 25.5%。快照比业务日更晚时，该业务日是历史日，示例合计 100 元。演示库只接受内置 GMV 五种模板。
3. 打开 [指标工作台](http://127.0.0.1:8627/#workbench)，点击「导入演示指标」，查找 GMV。对比订单时间和支付时间、是否限定已支付，按证据审核。只有主定义绑定了试算模板。导入只更新候选，不自动确认或上架。采纳后在治理页的标准版本中上架、下架，标准展示供查看已上架版本。
4. 从「文档知识」查看已内置的三份资料和原文。管理员可在设置中登记获准使用的本机文档。请勿登记凭据、未获许可的资料或未经核实的外部仓库。
5. 另有独立的历史资金对账。在项目根目录执行 `.venv\Scripts\python.exe -m semantic_platform.engine`，13 条虚构流水对应 5 日基准，支付 450 元、退款 15 元、净额 435 元。该基准与 GMV 快照独立。

## 数据与集成边界

- 一键启动器清除本进程的 ZHOSS_* 配置，使用 127.0.0.1、SQLite 和 knowledge_platform/.local/demo。演示版仅供单机使用。请勿把端口暴露到公网，不要上传整个工作目录。
- 模型、LibreChat Saved Agent、MCP、OpenSPG 和 Spark 需要独立配置、单独验收。首页的试算按钮直接执行经过校验的模板。问答通道仍需相应服务，未配置时不模拟模型回答。数仓模式需显式运行 `python knowledge_platform/ops/server.py --mode spark` 并使用独立配置 ZHOSS_WAREHOUSE_CONFIG 和独立工作目录。演示数据与外部模式禁止混用同一工作目录。
- 可选的 OSSIE 转换器另用虚拟环境执行 `python -m pip install -r knowledge_platform/requirements-ossie.in` 安装。安装需要 GitHub codeload。旧工程的工具、图同步、模型抽取运行时、原始证据及企业账号均未随附。
- 运行记录与原件保存在本机。公开前复核现有业务语义、表名、公式、测试资料和 [第三方来源](knowledge_platform/THIRD_PARTY.md)，确认权属及许可证。请勿发布旧工程或完整本机目录。

## 检查

在虚拟环境内执行 `python -m pytest -q knowledge_platform/tests/test_oss_demo.py knowledge_platform/tests/test_oss_catalog.py knowledge_platform/tests/test_oss_boundary.py`。前端在 knowledge_platform/frontend 下执行 `node --test test/*.test.mjs src/*.test.mjs`。在独立 Git 工作树执行 `python tools/check_scope.py` 检查常见错误路径和凭据格式。扫描无法证明无敏感内容或有发布授权。

[开发与验收计划](docs/PLAN.md)
