# 知衡本地 Docker Compose 部署

面向单机、单实例的合成数据演示。请在包含 `compose.yaml` 的项目根目录执行。需要支持 Linux 容器的 Docker Engine、BuildKit 和带 `--wait` 的 Compose v2。Windows 可用 Docker Desktop 的 Linux 容器模式。

## 首次启动

默认无需创建 `.env`，也无需提供模型密钥、数仓连接、外部账号或预设管理员密码。若 8627 已占用，可参照 `.env.example` 在根目录的本地 `.env` 设置 `ZHOSS_PORT=18627`。下文访问地址相应改用新端口。

首次构建需要基础镜像、Debian 软件包、npm、PyPI 和 GitHub codeload（固定版本 OSSIE 转换器） 的下载源或对应缓存。请在允许获取依赖的环境执行。已在同一 Docker 引擎构建过镜像且保留镜像和卷时，可跳过构建，用 `docker compose up -d --no-build --pull never --wait` 离线启动。

```sh
docker compose config --quiet
docker compose build zhiheng
docker compose up -d --no-build --wait --wait-timeout 180
docker compose ps
docker compose port zhiheng 8627
```

端口应显示 `127.0.0.1:8627`（或自选端口）。打开 [工作台](http://127.0.0.1:8627/)，在受信任的本机立即创建首位管理员，使用至少 12 个字符的独立密码。首次设置前能访问实例的用户有机会先注册。请勿转发端口或将其他容器加入此项目网络。

## 验收与重启

1. 查看 [健康探针](http://127.0.0.1:8627/health)，预期 `service` 为 `knowledge-platform`、`status` 为 `ok`。Compose 在容器内检查此接口。它只检查服务响应。
2. [状态接口](http://127.0.0.1:8627/api/status) 的 `requires_setup` 在空卷首次设置前为 `true`，完成后应为 `false`。确认首页样式和脚本正常，登录后用内置资金示例执行一次本地查询，单独核对结果。
3. 用以下命令重建容器并保留数据卷。确认无需再次初始化，原管理员仍可登录，示例和历史记录仍可读。

```sh
docker compose down
docker compose up -d --no-build --pull never --wait --wait-timeout 180
```

## 数据与安全边界

- Compose 项目默认名为 `zhiheng-oss`。命名卷 `workspace` 挂载至 `/var/lib/zhiheng`，应用目录为 `/var/lib/zhiheng/data`，保存 SQLite、上传文件、对象及会话等。普通 `down` 保留卷，`down -v` 会删除数据。保持项目名不变，避免误连空卷。独立演示请用不同项目名和端口。
- 升级前执行 `docker compose stop zhiheng`，用卷备份工具离线保存整个卷，保留文件权限和 UID/GID 10001。只复制运行中的 SQLite 主文件可能遗漏 WAL 和对象。先在独立卷验证恢复，再升级。回退时使用原镜像及匹配的备份。
- 容器内由 Uvicorn 工厂模式监听 `0.0.0.0:8627`，宿主仅发布到 IPv4 回环。保持单进程、单副本，避免多个后台任务处理同一工作区。镜像以非 root 用户运行，Compose 禁止提权、移除 Linux capabilities、只读挂载根文件系统，临时文件写入内存盘。
- 构建只允许清单内的代码、锁文件、前端素材及演示资料。Node 22 执行 `npm ci` 和类型检查、打包，Python 3.12 按 `knowledge_platform/requirements.lock` 安装并执行 `pip check`。构建末尾在断网临时目录执行应用初始化，关闭后台线程。首次真实启动仍需验收。
- 本配置不挂载宿主源码、配置或凭据，不导入整个 `.env`。默认网络允许出站，严格断网需由运行环境控制。模型、真实数仓、LibreChat Agent、外部图服务及额外 Ossie 转换器均未配置。健康检查和合成查询不能证明这些集成可用。

## 排障

先看 `docker compose ps -a` 和 `docker compose logs --tail 100 zhiheng`，对外分享日志前请脱敏。构建失败时按前端、Python 依赖、断网初始化三个阶段定位。示例校验失败时检查 `semantic_platform/source_manifest.json` 对应文件的内容和 LF 换行。已有卷写入失败时检查卷属主及可用空间，避免以 root 启动或清空卷。若浏览器提交返回 403，请检查是否一直通过同一个回环地址和端口访问。
