# Pengzhan Docker 部署与日常发布

## 当前交付范围

本目录为本地准备文件，已完成本地镜像构建、独立 Docker 测试库初始化和 Enterprise Web 安装验证。未提交、推送、部署服务器 Odoo、申请公网证书或创建正式数据库。
目标为 `122.8.133.105`；正式域名 `sys.pioneiroleandro.com`，测试域名 `sys-test.pioneiroleandro.com`。
自定义模块直接放在仓库根目录，每个模块具有 `__manifest__.py`，例如 `pengzhan_sale/`。

日常发布只更新此仓库的自定义模块。核心、Enterprise 和依赖放在固定私有镜像内。
两个环境使用同一运行镜像 digest，独立 PostgreSQL 容器、数据库卷、Odoo 附件卷、凭据与代码检出目录。
不存在运行时源码下载、自动 pip 安装、自动 `-u all` 或自动数据库备份。

## 文件入口

| 文件 | 用途 |
| --- | --- |
| `runtime/Dockerfile` | 基于明确 digest 的官方 Odoo 19 镜像，加入匹配的 Enterprise |
| `runtime/entrypoint.py` | 从凭据文件生成仅 Odoo 用户可读的配置，不将密码传入进程参数 |
| `compose.yaml` | 单个环境的 Odoo、PostgreSQL、网络及数据卷 |
| `config/prod.conf`、`config/test.conf` | 两套非敏感应用配置 |
| `postgres/10-role.sh` | 首次启动空数据库卷时创建应用角色与空数据库，仅由运维执行 |
| `edge/` | 统一 Nginx HTTPS 入口与证书挂载 |
| `manage.py` | 服务器状态、发布预览、模块升级、健康检查、测试验收标记 |
| `Deploy.ps1` | Windows / PyCharm 的统一 SSH 入口 |

## 实施前必须确定

1. 私有镜像仓库位置、访问权限及 Enterprise 使用授权；不得将 Enterprise 源码或镜像公开。
2. 本地 Enterprise 源码与官方 Community 镜像的版本对应关系。目前本地源码没有可追溯的 Git 提交，不能只凭“19.0”认定兼容。
3. 官方 Odoo 19、PostgreSQL 16、Nginx 的具体镜像 digest，并完成依赖和业务验证。
4. 两个域名的 DNS、80/443 入口、有效 HTTPS 证书及续期责任。当前配置使用预先准备的证书，未自动申请证书。
5. 当前任务的提交推送、服务器目录变更、首次数据库创建授权。正式数据库初始化和模块升级由用户或运维执行。

`.env.example` 中故意保留未填写的项目运行镜像 digest；本机验证镜像尚未推送到私有仓库，不要将示例直接当作上线配置。
Dockerfile 的默认基础镜像已锁定官方 `19.0-20261112` 对应 digest；正式配置仍需填写私有运行镜像及 PostgreSQL 的确定版本。

## 当前测试上线方式：暂不绑定域名

### 新测试域名入口

用户于 2026-11-22 指定测试域名为 `test.pioneiroleandro.com`，不再使用此前拟定的 `sys-test.pioneiroleandro.com`。
新的测试 HTTPS 入口采用 `edge/compose.test-tls.yaml` 和 `edge/nginx.test-tls.conf`；现有 IP:8019 入口保持可用，不启动原双环境入口。
证书由服务器 Certbot 管理，首次可在空闲 80 端口使用 standalone 验证；TLS 入口启动后将续期改为 webroot `/srv/pengzhan/test/acme`。
续期成功调用 `bash /opt/pengzhan/test/deploy/edge/reload-test-tls.sh` 检查并重载测试 Nginx。须实际通过续期 dry-run，不能仅凭安装 Certbot 宣称续期可用。
证书及私钥不提交 Git；Nginx 只读挂载该测试域名的 live/archive 目录。无需重新初始化数据库或更改其连接配置。

```bash
docker compose --env-file /srv/pengzhan/test/edge.env \
  -f /opt/pengzhan/test/deploy/edge/compose.test-tls.yaml up -d
```

以下保留 IP 测试入口操作说明。

2026-11-22 用户决定先不绑定域名，测试入口使用 `http://122.8.133.105:8019`。
仅启动测试应用栈及 `edge/compose.test-http.yaml`，后者使用 `edge/nginx.test-http.conf`，不引用正式服务、正式证书，也不占用主机 80/443。
入口仅接受服务器 IP 的 Host，数据库管理页面返回 404，其他 Host 不提供服务。
这是 HTTP 测试入口，先使用测试数据；正式 HTTPS 入口仍采用原 `edge/compose.yaml`，本次不启用。

```bash
docker compose --env-file /srv/pengzhan/test/edge.env \
  -f /opt/pengzhan/test/deploy/edge/compose.test-http.yaml up -d
```

`edge.env` 内容参考 `edge/test-http.env.example`。云安全组需允许测试访问来源连接 TCP 8019，数据库 5432 和 Odoo 内部端口不发布。
私有镜像仓库未确定时，可在明确传输授权后，通过 SSH 将已验证镜像的离线包传到 `/srv/pengzhan/images/`，核对 SHA-256 后 `docker load`；不能把 Enterprise 镜像上传到公开仓库。
离线导入后若无可用的仓库 digest 引用，运行配置可使用镜像的准确 `sha256:<image-id>`；发布入口须支持并校验这一不可变引用，不能改用漂移标签。
部署源码仍需先本地审核、提交、推送，再由服务器 Git 获取，不通过离线包覆盖代码工作区。

## 一次性构建固定镜像

在有 Linux Docker 引擎的本地开发或独立构建环境执行，不在生产代码目录构建。
构建上下文为 `deploy/runtime`；另通过 BuildKit named context 提供经过检查的 Enterprise 目录。
该目录只能包含授权的 Enterprise 源码，不得含凭据、`.git`、缓存或其他项目文件。

```powershell
docker buildx build --load --platform linux/amd64 `
  --build-arg ODOO_BASE=odoo@sha256:<已验证的官方镜像digest> `
  --build-context enterprise=C:/projects/pengzhan/enterprise `
  -t <私有仓库>/pengzhan-runtime:<固定版本> `
  C:/projects/pengzhan/pengzhan/deploy/runtime
```

构建后验证 Enterprise 加载、`cbor2`、PDF、静态资源及基础业务流程；明确推送授权后推送私有镜像。
记录生成的 runtime digest，正式和测试配置填写同一个值。日常代码发布不运行本节。
正式服务器仅拉取已审核镜像，不直接上传/修改核心源码。

## 服务器首次准备（仅运维执行）

安装 Docker Engine、Compose、Git、Python 3；核实 SSH 主机密钥并设置受控认证。
不要关闭主机密钥检查。`Deploy.ps1` 不保存密码，非交互调用需要已有 SSH 密钥或 agent。

代码目录：

```text
/opt/pengzhan/prod/        正式 Git 工作区
/opt/pengzhan/test/        测试 Git 工作区
```

由运维首次检出经授权的同一分支；之后只在干净工作区使用 `git pull --ff-only origin <明确分支>`。
不能把部署文件通过 SCP 上传到生产代码目录，不能以 `reset/clean/stash` 掩盖服务器已有改动。

运行配置目录：

```text
/srv/pengzhan/prod/deployment.env
/srv/pengzhan/prod/secrets/{postgres_password,db_password,admin_password}
/srv/pengzhan/test/deployment.env
/srv/pengzhan/test/secrets/{postgres_password,db_password,admin_password}
/srv/pengzhan/edge/deployment.env
/srv/pengzhan/edge/certs/prod/{fullchain.pem,privkey.pem}
/srv/pengzhan/edge/certs/test/{fullchain.pem,privkey.pem}
```

两套凭据不同；`admin_password` 是数据库管理主密码，不是后台用户登录密码。
密码文件使用随机单行内容，不写到 Git、终端命令参数或日志。
目录限制为运维可访问；Compose secret 是文件挂载，不能假定 `uid/mode` 字段自动修正宿主机权限。
需检查镜像内 Odoo 的 UID/GID，确保其能读取 `db_password`、`admin_password`，其他用户不能读取。

首次手动拉取各 env 文件指定的准确镜像 digest。运行配置采用 `pull_policy: never`，缺镜像会停止，避免日常意外更新。
由运维创建共享入口网络 `pengzhan-edge`。数据库仅连接各自的内部网络，没有宿主机端口映射。
Odoo 也不映射宿主机端口，只能由入口容器访问。共享入口网络不构成两个 Odoo 容器之间的强安全隔离；数据库凭据和数据卷各自独立。

## 首次建库和初始化（需要单独授权，禁止代理执行正式数据库写入）

注意：首次执行下面的 `up db` 会初始化 PostgreSQL 数据卷，并自动执行 `postgres/10-role.sh` 创建 `odoo` 角色和 `pengzhan` 空库。
不能把它当作无副作用的容器检查。已有数据卷不会重新执行 init 脚本；修改密码文件也不会自动修改数据库密码。
以下以测试环境为例，正式环境须分别核对配置和授权。

```bash
cd /opt/pengzhan/test
docker compose --env-file /srv/pengzhan/test/deployment.env -f deploy/compose.yaml up -d db
docker compose --env-file /srv/pengzhan/test/deployment.env -f deploy/compose.yaml run --rm --no-deps odoo \
  odoo -d pengzhan -i base,web_enterprise --stop-after-init --no-http --max-cron-threads=0
```

这是首次初始化命令，不放入常规服务启动参数，不用于已有数据库重复初始化。
初始化完成后不要立刻启动公网入口：初始管理员可能使用默认密码。
运维在交互终端启动以下 Odoo shell（仅当前目标库），通过隐藏输入设置新密码：

```bash
docker compose --env-file /srv/pengzhan/test/deployment.env -f deploy/compose.yaml run --rm --no-deps odoo \
  odoo shell -d pengzhan --no-http --max-cron-threads=0
```

在该交互 Odoo shell 内由运维执行：

```python
import getpass
password = getpass.getpass('New administrator password: ')
assert len(password) >= 16
assert password == getpass.getpass('Confirm password: ')
env.ref('base.user_admin').write({'password': password})
env.cr.commit()
del password
exit()
```

正式库采取同样流程但使用正式路径。管理员密码设置完成后启动两个环境的 `odoo` 服务，验证容器健康状态。
证书就绪后，再通过 `edge/compose.yaml` 启动入口。证书续期后检查 `nginx -t` 并 reload；本交付未包含证书签发自动化。
数据库和附件使用命名卷 `pengzhan-prod_*`、`pengzhan-test_*`。禁止日常执行 `docker compose down -v`。

## 日常发布：PyCharm 按钮

在 PyCharm 的 Settings → Tools → External Tools 建立入口，工作目录为 `C:\projects\pengzhan\pengzhan`。
Program 使用本机 `pwsh.exe`，Arguments 按下表配置，并开启运行控制台。
`-Prompt` 会在控制台依次询问提交号和升级模块；模块留空表示仅重启。

| 按钮 | Arguments |
| --- | --- |
| 查看测试状态 | `-NoProfile -File deploy/Deploy.ps1 -Environment test -Action status` |
| 发布测试（可指定升级模块） | `-NoProfile -File deploy/Deploy.ps1 -Environment test -Action release -Branch master -Prompt -Apply` |
| 确认测试验收 | `-NoProfile -File deploy/Deploy.ps1 -Environment test -Action accept-test -Apply` |
| 发布正式（模块升级由用户/运维执行） | `-NoProfile -File deploy/Deploy.ps1 -Environment prod -Action release -Branch master -Prompt -Apply` |

提交号必须是完整 40 位；模块输入逗号分隔的技术名，不接受 `all`。
同一命令去掉 `-Apply` 就是预览，不 fetch、不停服务、不升级数据库。
本地操作日志在 `C:\projects\pengzhan\codex_outs\deployments`，完整命令输出保存在服务器 `/srv/pengzhan/<环境>/logs/`，权限仅限执行用户。
脚本不会执行 Git 提交或推送；请先按当前授权完成本地提交和推送。
目前仓库使用 `master`，最终分支若调整，需要同步按钮参数。正式发布时远程分支头必须仍是测试验收的提交；如已向前推进，先验收新版本或使用指向已验收提交的明确发布分支。

发布顺序：预检 → 获取并核对远程分支 → 停止 Odoo → Git 快进 → 可选指定模块升级 → 启动 → 登录页健康检查。
不更新 PostgreSQL/Nginx 容器，不构建或拉取镜像。升级模块只限仓库根目录中有 manifest 且目标数据库已安装的模块。
首次安装新的自定义模块需由运维明确安排 `-i 模块名`，不能把 `-u` 当成安装命令。
测试人工验收记录提交、镜像及模块升级列表，正式必须完全一致；健康检查通过不等于业务验收。
定时任务、短信、邮件、支付等外部集成需在测试库单独配置，不能复制正式凭据或默认连接真实业务端。

## 失败处理与回退

- 工作区不干净、分支分叉、分支头变化、未验收版本、镜像缺失：停止，不清理、不强推、不偷偷部署其他版本。
- 升级失败：保持 Odoo 停止，运维查看 `/srv/pengzhan/<环境>/logs/` 中保留的一次性容器输出；不要直接启动旧版本。
- 启动健康检查失败：报告失败，保留现场；由运维决定停机或修复，不自动恢复数据。
- 代码回退使用明确的新回退提交并重新测试发布，不自动 `git reset`。
- 涉及数据库结构变化的回退需要事先授权并验证的数据库及附件恢复方案。备份、复制和恢复均不由本脚本自动执行。
- `deploy/` 自身变化被日常发布拒绝，必须走单独的基础设施更新，核对镜像/配置/服务影响。

## 验证与限制

2026-11-21 本地实测：`pengzhan-runtime:validation-20261121` 构建成功；Odoo 19.0-20261112 以 UID 100 运行，依赖导入成功；运行配置权限 0600；无数据库 `/web/health` 返回通过；Nginx `-t` 通过；两个域名在内部测试网络中使用临时证书完成 HTTP→HTTPS 转发并返回 200。测试容器和网络已清理，镜像保留本机。
首轮验证没有启动 PostgreSQL、连接已有数据库或安装 Enterprise 数据库模块，PDF 仅检查工具版本。
详细记录位于项目输出目录 `codex_outs/2026-11-21_docker_runtime_validation/`。

随后经明确授权，新建独立 Compose 项目 `pengzhan-validation-20261121`，使用独立 PostgreSQL 16 数据卷、附件卷和内部网络，未连接现有数据库。`base`、`web_enterprise` 及自动依赖共 20 个模块初始化成功，未加载演示数据。已验证管理员登录、Enterprise 会话扩展、前端 JS/CSS 资源编译、附件写入与读取，并通过 Odoo 渲染链路生成有效测试 PDF。
重建测试 PostgreSQL 和 Odoo 容器后，登录及附件内容校验仍通过。应用数据库角色不是超级用户，无建库或角色管理权限。验证后测试容器停止，数据卷保留；没有映射宿主机端口。
本轮记录位于 `codex_outs/2026-11-21_docker_database_validation/`。自定义模块目录当前为空，因此 Odoo 有跳过该 addons 目录的警告。尚未验证销售、库存、会计等完整业务应用、Enterprise 授权激活或自定义模块升级。

本地无数据库检查：`python -m unittest discover -s deploy/tests -v`；使用 Docker CLI 运行 Compose config 校验不要求 Docker 引擎启动。
本地静态校验不能证明镜像可构建、Enterprise 兼容、证书有效或正式业务可用。
上线验收必须覆盖两个域名 HTTPS、登录、权限、附件、PDF、WebSocket、重建容器后数据保留和一次真实自定义模块更新。

参考：
- https://github.com/odoo/docker/tree/master/19.0
- https://www.odoo.com/documentation/19.0/administration/on_premise/deploy.html
- https://docs.docker.com/compose/how-tos/use-secrets/
