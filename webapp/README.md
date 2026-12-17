# GitLab Branch Workbench

轻量 Web 分支管理工具。后端使用 Python 标准库，核心 Git 操作统一通过 GitLab REST API v4 完成，不依赖本地 clone。工具支持维护多个 GitLab 仓库，并可选择对当前仓库或全部启用仓库执行创建操作。

## 功能

- 页面中添加、编辑、启用、停用多个 GitLab 仓库。
- 读取并分组展示当前仓库的远端分支和 Tag。
- `admin` 可从指定来源分支或 Tag 创建唯一 `release` 分支。
- `user` 和 `admin` 可从 `release`、`bugfix/<版本号>`、迁移期 `fix` 或已有 `feature/*` 创建 `feature/{来源}_{功能描述}`，任务号可选；目标仓库支持勾选 `config`，也可仅选择 `config`。
- `admin` 可从指定来源分支或 Tag 创建版本级长期分支 `bugfix/<版本号>`。
- Web 工具创建的 `release`、`bugfix/<版本号>` 默认设置为 GitLab 保护分支。
- `admin` 可基于分支创建 Tag，默认命名为 `<来源>-<yyyyMMddHHmmss>`；来源分支中的 `/` 会替换为 `-`。
- `user` 和 `admin` 可从任意 `feature/*` 创建隔离的 Feature 测试包；测试包固定使用 `T` 前缀，并通过临时构建分支触发 GitLab CI。
- 写操作可选择“当前仓库”或“全部启用仓库”；全部仓库会先做预检查，预检查失败时不会写任何仓库。

Web 工具只做分支创建和 Tag 创建，不做 Feature 合入、Bugfix 同步或自动 MR。Feature 合回来源分支、Bugfix 发版后同步回 `release`，统一在 GitLab MR 中完成。

默认保护策略：

- `release` 和 `bugfix/<版本号>`：禁止直接 Push，仅允许 Maintainer 通过 MR 合入。
- `feature/*`：不设置为保护分支，方便开发人员进行日常开发提交。

## 分支规则

```text
release
feature/{来源}_{功能描述}
feature/{来源}_{任务号}_{功能描述}
bugfix/<版本号>
```

规则摘要：

- `release` 只有一个，是下一版本功能集成和提测分支。
- `feature/*` 可以从 `release`、`bugfix/<版本号>`、迁移期 `fix` 或已有 `feature/*` 拉出；来源列表仅显示所勾选仓库共有的这些分支。
- `feature/*` 分支名称需要简洁体现来源分支；任务号可选，功能描述必填。
- 从已有 Feature 拉出时沿用来源命名规则，例如来源 `feature/release_login`、功能描述 `payment` 生成 `feature/feature-release_login_payment`。
- `feature/*` 必须遵循“从哪拉出，就合入到哪”的原则。
- `bugfix/<版本号>` 是版本级长期维护分支，不是个人问题级短分支。
- `bugfix/<版本号>` 稳定节点在自身分支打 Tag 进行提测或发版。
- Bugfix 发版后，修复内容必须通过 GitLab MR 同步回 `release`。

## 完整发版来源解析

完整发版以 SimOS 的来源分支为主线，SimOS 必须具有请求的来源分支。非 SimOS 业务仓库优先使用同名来源 ref；缺失时使用任务中配置的“Feature 缺失时回退分支”（默认 `release`）的最新 commit。该规则同样适用于 `fix_otaEnvVi` 一类非 `feature/*` 的来源 ref。

WebApp 会在发版计划生成时记录每个仓库实际使用的来源分支和 commit。版本 MR、重试与最终 Tag 都复用这份快照，因此等待版本 MR 合并期间其他分支推进不会改变本次包的组件组合。SimOS Tag 会固化这些子模块 commit，现有 CI 继续按该 Tag 构建，无需修改 CI 文件。

Feature 测试包规则：来源必须为 `feature/*`；服务端只读取该分支的远端 `version.info`，并按 Asia/Shanghai 服务端时钟生成 `TyyyyMMddHHmmss_功能描述`，例如 `T20260827153045_login`。Feature 包不创建 SimOS 或业务仓库的远端构建分支、提交、Tag、MR，也不调用 OTA。服务端冻结 SimOS 与组件 SHA，在签名上下文中提交到受保护的 `software_hmi_app/gitops-control@ci/feature-package`；可信 CI 仅在临时工作区写入 `version.info` 和 `software.yaml`，构建后发布 OS/simos Generic Package Registry 与选定 Nextcloud 分类。空“基线分支”要求每个启用组件都有同名 Feature 分支；填写基线后仅缺失组件可从该基线解析，SimOS 仍必须存在该 Feature 分支。`GITOPS_FEATURE_CONTEXT_HMAC_KEY` 必须同时作为 Workbench 服务配置和 Workbench GitLab 的 masked/protected CI 变量，`GITOPS_FEATURE_BUILD_IMAGE` 必须是同一受保护 CI 配置中的受维护构建镜像；编译 Runner 必须是无 Docker socket、无发布凭据的非特权容器执行器。

## Nextcloud 上传位置

目录规则在「配置 → 上传目录规则」统一维护，并通过单选框指定唯一默认规则，各出包入口自动选用该规则，只需按需切换并查看路径预览。首次使用默认 `{date}_{version}/车机/CI自动构建`（已有分类配置时沿用其默认分类）。保存默认规则后，新出包表单及新定时任务使用该规则，已保存任务和历史运行保留原路径。目录限定在 `/public/Versions/` 内，支持 `{date}`、`{version}`、`{branch}`、`{run_id}`。每次运行冻结确定路径，重试和报告复用该路径。交互、兼容与升级步骤见 [Nextcloud 上传路径配置](../docs/Nextcloud上传路径配置.md)。

## 可信 Feature 打包流水线

可信 Feature Pipeline 只包含上下文校验、源码准备、构建、Registry 发布和 Nextcloud 发布，没有 `button_*` 手工操作、Tag、MR、release note 或 OTA Job。构建严格复用冻结的 SimOS 正式入口，每次只生成一个 resident 和一个 deb，输出目录为 `feature-output/resident` 与 `feature-output/deb`。

Feature 的 `T...` build ID 只写入临时元数据、签名上下文、构建记录和发布路径，不作为正式构建子进程的 Git Tag。resident 与 deb 各自完成构建后，在构建 Runner 本地校验并上传对应 manifest 到 Generic Package Registry；后续 Nextcloud Job 只接收小型 manifest artifact 并从 Registry 下载真实包，避免把大包经 GitLab Coordinator 二次传输。两个包分别发布到以下 Generic Package：

```text
OS/simos / simos-resident / TyyyyMMddHHmmss_功能描述
OS/simos / simos-debs     / TyyyyMMddHHmmss_功能描述
```

Nextcloud 发布器只下载已验证的 Registry 清单，校验大小、MD5 和 SHA-256，再调用服务器上安装的 `/usr/local/bin/simos-ci-publish-resident`。与 SimOS 正式发布共用文件复制、权限处理和 Nextcloud 扫描；Feature 使用 `/public/Versions/<分类>/<T编号>/resident|deb`。服务器程序必须同时支持 `--capability feature-package-v1` 和 `--capability versions-relative-path-v1`，发布 Runner 用户必须可以通过 `sudo -n` 调用。无需配置 `GITOPS_FEATURE_NEXTCLOUD_URL/USER/PASSWORD`。

升级顺序：先将 SimOS 仓库的 `ci/resident/server/simos-ci-publish-resident` 安装到 222 服务器的 `/usr/local/bin/simos-ci-publish-resident`，再发布 Workbench CI 修改。在服务器以 Runner 身份运行 `sudo -n /usr/local/bin/simos-ci-publish-resident --capability feature-package-v1`，必须成功输出 `feature-package-v1`；仅更新 Git 仓库不会更新服务器安装文件。Feature 扩展保留正式版本发布能力及原目录规则。

结果中的 `nextcloud.files[].nextcloud_path` 相对于 `<分类>/<T编号>`，例如 `resident/resident.tar.gz`、`deb/business_3.1.3.0_arm64.deb`。服务器不复制的构建诊断文件仍保留在 Registry 清单中，不列入云盘文件清单。

`ci/feature-package` 必须是受保护分支。HMAC Key、构建镜像、SimOS 项目 ID 和分类白名单的 CI 变量使用 `*` scope，使校验和构建 Job 可以访问；HMAC Key 保持 masked/protected。发布 Job 共用环境 `feature-package-nextcloud`，运行在 222 的 Shell Runner。构建 Runner 保持非特权容器且无 Docker socket；跨项目 Registry 读写使用 `CI_JOB_TOKEN`。

发布调试：

- 网络或服务器配置修复后，直接 Retry 失败的发布 Job，可复用原流水线的构建产物。
- CI 脚本修改后，Retry 原 Job 仍使用原提交。应在受保护分支的新提交上，通过 GitLab Run pipeline 或 API 启动仅发布流水线，设置 `GITOPS_FEATURE_PACKAGE=1`、`GITOPS_FEATURE_REPUBLISH_JOB_ID=<成功构建Job ID>`、`GITOPS_FEATURE_REPUBLISH_KIND=resident|deb`。
- 仅发布流水线只运行 `feature_republish`，从本项目指定 Job 下载两份清单，再从 Registry 下载包，不执行编译。构建 artifact 必须尚未过期，指定 Job 的类型必须与 kind 一致。结果 artifact 属于新流水线，原流水线状态不会因此变绿，Workbench 原构建记录也不会自动更新。
- 三个发布 Job 均通过 `after_script` 为提前失败生成不含凭据的失败结果；这不会改变 Job 的失败状态。补发布下载仅接受 GitLab 端点的 HTTP 200；artifact 已过期、权限不足或端点返回重定向时会失败，不会继续发布。

Feature 打包使用 schema 3 签名上下文，并且基线分支必填：勾选的仓库冻结到各自的 Feature 分支，未勾选但属于 SimOS 子模块/Config 的仓库统一冻结到基线分支（resident 镜像是完整快照，Config 总是自动纳入以保证 `install/share/config` 媒体内容完整），不再使用 `SIMBOT_R6_A/B` 矩阵。每次 Pipeline 仅生成一个 resident 和一个 deb，阶段为 `package`、`publish`。`TyyyyMMddHHmmss_描述` 仅作为构建 ID、Generic Package 版本及 Nextcloud 目录名，不是 Git Tag；Feature 流程不会创建 Tag、分支、MR、release note 或 OTA 任务。

版本号按精确 SimOS 来源分支独立维护：`fix`、`release`、`feature/ABC` 与 `feature/XYZ` 的版本文件和版本兜底值互不共享。

## 迁移说明

当前项目如果仍存在 `fix` 和 `dev`：

- 将现有 `fix` 视为上一版本的 Bugfix 维护线，暂时不强制重命名。
- 所有上一版本或历史版本发现的问题继续在 `fix` 修复。
- 从 `fix` 拉出新的 `release`。
- 新版本常规功能从 `release` 拉出 `feature/*`。
- 新版本固定版本修复从 `release` 拉出新的 `bugfix/<版本号>`。
- 如果上一版本的小需求必须进入 `fix`，可以从 `fix` 拉出 Feature，但必须合回 `fix`。
- `dev` 不再作为新规则下的功能开发来源。

## 配置

复制示例文件并填写 GitLab Token：

```bash
cp .env.example .env.local
```

关键变量：

```text
GITLAB_TOKEN=replace-with-a-gitlab-token
```

Token 需要具备 `api` scope，并至少拥有目标项目 Maintainer 权限。新增仓库时可以复用 `GITLAB_TOKEN`，也可以在 `.env.local` 中添加新的 Token 变量，例如 `GITLAB_TOKEN_OTHER`，然后在页面的 `token_env` 填写该变量名。

GitLab Personal Access Token 有有效期。若日志出现 `GitLab API 返回 401：invalid_token` 和 `Token is expired`，需要重新生成 Token、更新 `.env.local`（生产环境为 `/opt/gitops-workbench/.env`）并重启服务。

Personal Access Token 必须以 `glpat-` 开头。`glft-` 开头的是 GitLab Feed Token，只能用于 RSS/Atom 订阅，调用 GitLab API 会返回 `401 Unauthorized`。

手动发版、新建自动任务和 Hotfix 出包默认关闭双配置矩阵。关闭时必须填写一个 config 分支；未填写会在创建 Tag 或启动流水线之前被拦截。开启矩阵时才使用勾选的矩阵配置。选择会保存在运行记录和 Tag 中，等待版本 MR、继续发版及已有 Tag 重跑时沿用。已有任务显式保存的矩阵开关继续有效。

发版任务会为版本号更新创建 MR，并立即通过 GitLab API 请求合入；只有 GitLab 实际报告该 MR 已合入后，系统才会继续创建 Tag。请确保 SimOS 仓库所使用的 Token 同时具备 `api` scope 和该项目的 MR 合入权限。GitLab 的保护分支、审批和可合并性限制仍然有效；若 GitLab 拒绝合入，页面会显示原因并允许在自动重试次数耗尽后执行“一键重试自动合并”。

```text
GITOPS_RELEASE_RUN_POLL_SECONDS=10
```

该变量控制服务端检查未完成发版运行的秒数，默认值为 `10`；它负责在浏览器关闭或服务恢复后继续检查版本 MR 的实际合入状态。resident 包状态不修改 GitLab CI，而是读取 Tag Pipeline 和 Job 的真实状态；页面仅在发版任务页可见且构建活跃时每 5 秒刷新。

## OTA 云平台注册

完整发版、定时完整发版和“已有 Tag 重跑”仅对管理员开放。页面可多选 OTA 环境 `dev`、`test`、`prod`，也可完全不选；Workbench 只在有选择时将环境合成为 GitLab Pipeline variable `SIMOS_OTA_TARGET_ENVS`（例如 `dev,test`）。空选仍会构建并发布 Registry/Nextcloud 包，但三个按环境拆分的 OTA 上传 Job 都不会被创建，因此流水线不会出现 `upload` 阶段。新建定时任务默认不注册 OTA，已有任务保留其保存的环境。每次运行使用的环境会记录在运行列表中。Feature 测试包不接受也不传递该变量；其可信 CI 只有校验、准备、构建和发布阶段，不会创建任何 OTA 上传 Job。

SimOS 的 `.gitlab-ci.yml` 仅接受 Workbench 创建的 API Tag pipeline，直接在 GitLab 或命令行创建 Tag 只会创建 Tag，不会启动 CI。GitLab Token 必须拥有创建 pipeline 的 `api` 权限。

云端凭据不属于 Workbench 配置，也绝不能写入 `data/`、日志、Tag、URL 或仓库文件。请在 SimOS 项目的 GitLab CI/CD Variables 中配置以下变量，并标记为 `masked` 和 `protected`：

```text
SIMOS_OTA_APP_KEY
SIMOS_OTA_SECRET_KEY
```

正式 Tag 必须命中 GitLab Protected Tag 规则，否则受保护变量不会注入流水线。用于 `zipUrl` 的 `simos-debs` Generic Package Registry ZIP 必须允许云平台匿名 HTTPS 下载；CI 向云端传递的只是公开 ZIP URL，不含 GitLab Job Token、Deploy Token 或其他凭据。云端登录凭据如曾出现在聊天、工单或日志中，应先由云平台作废并重新签发，再写入 GitLab Variables。

仓库列表保存到：

```text
data/repositories.json
```

该文件只保存 GitLab 地址、项目路径和 Token 环境变量名，不保存 Token 明文。

默认登录账号：

```text
admin / admin123
user  / user123
```

上线或绑定非本机地址前，请通过 `.env.local` 覆盖 `GITOPS_ADMIN_PASSWORD`、`GITOPS_USER_PASSWORD` 和 `GITOPS_SESSION_SECRET`。

可选：在 `GITOPS_USERS_JSON` 中为每位使用者配置独立账号（可用 `python3 webapp/manage_auth.py hash-password` 生成密码哈希）。登录后管理员也可以在「账号管理」中统一增删改账号，账号持久化到 `data/users.json`，创建账号时必须设置密码。

## 启动

```bash
python3 server.py --host 127.0.0.1 --port 8765
```

浏览器打开：

```text
http://127.0.0.1:8765
```

服务器迁移时，只需要 Python 3、项目文件和可访问 GitLab 的网络环境。

## 本地模拟 GitLab/CI

不要用生产 `.env.local` 验证 Feature 打包。模拟模式使用本地 JSON 保存分支、Tag、文件和 Pipeline 状态，不访问 GitLab，也不会触发服务器 CI。

从项目根目录启动：

```bash
docker compose -f docker-compose.simulation.yml up --build
```

浏览器打开 `http://127.0.0.1:8765`，使用 `user / user123` 登录。模拟数据预置 `feature/release_login`、`V3.1.24.020` 和一个历史 T Tag，可验证默认第四位递增和第三位递增。

模拟模式由 `GITOPS_MODE=simulation` 控制：它只构造本地 `SimulatedGitLabClient`，数据只写入 `webapp/data-simulation`，不会使用生产 Token、`/data/simos-ci`、TLS 证书或自动发版调度。模拟 Tag 只有经 API 启动后才会生成成功状态的本地 Pipeline 记录。

停止后恢复初始模拟数据：

```bash
docker compose -f docker-compose.simulation.yml down
git checkout -- webapp/data-simulation/simulation-state.json
```

验证真实 `.gitlab-ci.yml`、Runner 和构建产物时，应使用独立 GitLab sandbox 项目及 Token；不要将生产项目配置放进模拟 Compose。
