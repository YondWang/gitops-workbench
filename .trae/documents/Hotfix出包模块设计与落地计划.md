# Hotfix 出包模块设计与落地计划

## 1. 目标与结论

新增一个 Hotfix 出包模块，支持「从历史发版 Tag（通常是上周版本）拉出 Hotfix 分支 → 在分支上提交修复 → 复用现有完整发版编译/发包流程出包」。

已与用户确认的关键决策：

| 决策点 | 结论 |
| --- | --- |
| 代码来源流程 | 选择基线 Tag → 自动创建 Hotfix 分支 → 修复提交后在同一模块出包 |
| Hotfix 分支命名 | `hotfix/<基线版本>_<描述>`，例如 `hotfix/V3.2.8.056_extpkg` |
| 版本号规则 | 基线版本第四位 +1，例如 `V3.2.8.056` → `V3.2.8.057`；若已存在则继续 +1 |
| 出包 Tag 命名 | 沿用现有 `default_tag_name(ref, version)` 规则：`hotfix-V3.2.8.056_extpkg_V3.2.8.057_202611131530` |
| 构建范围 | 完整复用现有发版流程：全部启用业务仓库、双配置矩阵、OTA、x86 仿真包、云盘分类 |
| 权限 | 仅 admin，复用现有 `create_tag` 权限，不新增权限点 |
| 改动规模 | 新增 Hotfix 页面模块 + 后端方法；复用发版运行记录，不新增存储文件 |

核心原则：**编译、打包、发布、OTA、仿真包链路完全不变**，只改变代码来源 ref 和版本号/Tag 名称。

---

## 2. 现状分析

### 2.1 现有发版主链路

- 手动发版入口：`GitOpsApp.manual_release_run()`，[server.py](file:///home/simpleai/CodeManage/gitops-workbench/webapp/server.py#L958-L986)
- 发版计划解析：`resolve_release_plan()`，[server.py](file:///home/simpleai/CodeManage/gitops-workbench/webapp/server.py#L1291-L1358)
  - 解析来源 ref、组件分支、版本号、Tag 名、config matrix、OTA、云盘目录
- 完整发版执行：`start_full_release_run()`，[server.py](file:///home/simpleai/CodeManage/gitops-workbench/webapp/server.py#L1421-L1471)
  - 组装 `create_tag(update_version=True, base_version=..., base_version_is_final=True)` payload
  - 自动创建并合入版本号 MR
  - 打 Tag 后调用 `start_simos_pipeline()` 触发 SimOS 构建
- Tag + 版本号更新：`create_tag()` / `run_tag_with_simos_version_update()` / `plan_version_update()` / `complete_version_update_plan()`，[server.py](file:///home/simpleai/CodeManage/gitops-workbench/webapp/server.py#L1973-L2032)、[server.py](file:///home/simpleai/CodeManage/gitops-workbench/webapp/server.py#L2527-L2743)
- 运行记录：`release_run_from_result()`，[server.py](file:///home/simpleai/CodeManage/gitops-workbench/webapp/server.py#L1473-L1556)
- 运行状态刷新：`refresh_building_release_runs()`，仅处理 `execution_type == "full_release"` 且 `status == "building"` 的记录，[server.py](file:///home/simpleai/CodeManage/gitops-workbench/webapp/server.py#L1112-L1158)
- 权限模型：`public_config.roles` 中 admin 拥有 `create_tag`，[server.py](file:///home/simpleai/CodeManage/gitops-workbench/webapp/server.py#L236-L239)
- 分支保护：`BRANCH_PROTECTION` 仅有 `release`、`bugfix` 两类，[server.py](file:///home/simpleai/CodeManage/gitops-workbench/webapp/server.py#L121-L124)
- Tag 名称生成：`default_tag_name()` / `tag_source_name()`，[branch_policy.py](file:///home/simpleai/CodeManage/gitops-workbench/webapp/branch_policy.py#L87-L100)

### 2.2 SimOS CI 约束（必须满足）

- `.gitlab-ci.yml` workflow 规则要求 Tag 匹配：
  `^(release...|fix...|bugfix-...|[A-Za-z0-9._-]+)_[VvFfTt]?[0-9]+([.][0-9]+)+_[0-9]{12}$`
- `ci/resident/check-release-version.sh` 会从 Tag 末尾解析版本号，并要求 `version.info`、`software.yaml.version`、`software.yaml.components.main` 与其完全一致。
- 因此 Hotfix Tag 必须满足：
  - 前缀可包含 `hotfix-...`（匹配 `[A-Za-z0-9._-]+`）
  - 版本号仍为 `V3.2.8.057` 这类标准四段格式
  - 打 Tag 前必须通过现有版本号 MR 机制更新 `version.info` / `software.yaml`

### 2.3 前端现状

- 侧边栏导航：`index.html` 的 `.nav-item[data-view]`，[index.html](file:///home/simpleai/CodeManage/gitops-workbench/webapp/static/index.html#L40-L81)
- Feature 模块（表单 + 记录）是最接近的目标形态，[index.html](file:///home/simpleai/CodeManage/gitops-workbench/webapp/static/index.html#L172-L248)
- 手动发版表单（完整构建选项），[index.html](file:///home/simpleai/CodeManage/gitops-workbench/webapp/static/index.html#L519-L622)
- 视图切换与权限控制：`switchView()` / `renderSession()`，[app.js](file:///home/simpleai/CodeManage/gitops-workbench/webapp/static/app.js#L414-L461)
- 手动发版预览与提交：`refreshManualReleasePreview()` / `runManualRelease()`，[app.js](file:///home/simpleai/CodeManage/gitops-workbench/webapp/static/app.js#L1523-L1573)
- 运行记录渲染：`renderScheduleRuns()`，[app.js](file:///home/simpleai/CodeManage/gitops-workbench/webapp/static/app.js#L693-L735)

---

## 3. 方案设计

### 3.1 端到端流程

```text
① 选择基线 Tag（默认最近一个发版 Tag）
        │
        ▼
② 填写 Hotfix 描述 → 预览分支名 hotfix/<基线版本>_<描述>
        │
        ▼
③ 点击「创建 Hotfix 分支」
   - 预检全部启用业务仓库：Tag 是否存在、分支是否冲突
   - 全部通过后，在每个仓库从该 Tag 创建分支
   - 按 bugfix 同级保护策略保护分支
        │
        ▼
④ 开发者在 GitLab 上向 hotfix 分支提交修复（平台不代提交）
        │
        ▼
⑤ 回到 Hotfix 模块选择该分支 → 点击「计算版本」
   - 读取分支 version.info 的当前版本
   - 第四位 +1，并跳过已存在版本
   - 生成 Tag 预览
   - 校验分支相对基线 Tag 至少有一个新提交
        │
        ▼
⑥ 选择云盘分类 / 配置矩阵 / OTA / 仿真包 → 点击「Hotfix 出包」
   - 复用 start_full_release_run
   - 自动创建版本号 MR 并合入 hotfix 分支
   - 打 hotfix Tag → 触发 SimOS API Pipeline
        │
        ▼
⑦ Hotfix 记录表展示状态、Tag、Pipeline、云盘目录、版本号 MR 重试
```

### 3.2 命名与版本号规则

**分支名**

```text
hotfix/<基线版本>_<描述>
示例：hotfix/V3.2.8.056_extpkg
```

- 基线版本：从 Tag 名称末尾的 `_<版本>_<12位时间戳>` 中解析。
- 描述：`[A-Za-z0-9.-]+`，必填，规则与 Feature 描述一致。
- 分支在全部 `release_repositories()` 中创建，避免非 SimOS 仓库因缺少分支回退到 `release`，导致带入未发布代码。

**版本号**

- 当前版本：读取 hotfix 分支上的 `version.info` 的 `Version` 字段。
- 目标版本：`bump_version(current_version)`，即第四位 +1，保留原前缀（V/F/T）。
- 若目标版本已被任何启用仓库的已有 Tag 占用，则继续第四位 +1，直到空闲。
- Tag 名：`default_tag_name(branch, target_version)`，自动生成的格式为：
  `hotfix-<基线版本>_<描述>_<目标版本>_<yyyyMMddHHmm>`
  示例：`hotfix-V3.2.8.056_extpkg_V3.2.8.057_202611131530`

**Tag 解析**

现有 `version_hint_from_ref()` 使用 `search`，对 `bugfix-V3.2_V3.2.8.059_...` 会先匹配到 `V3.2`，不能用于提取发版版本。新增专用解析：

```python
RELEASE_TAG_PARSE_RE = re.compile(
    r"^(?P<slug>.+)_(?P<version>[VvFfTt]?\d+(?:\.\d+)+)_(?P<stamp>\d{12})$"
)
```

### 3.3 基线 Tag 与 Hotfix 分支列表

- 基线 Tag：取全部启用业务仓库 **共有** 的 Tag，且匹配 `RESIDENT_TAG_PATTERN`，按时间戳倒序返回（最多 50 个）。
  - 返回字段：`name`、`version`、`stamp`、`created_at`、`source_slug`。
- Hotfix 分支：取全部启用业务仓库 **共有** 的 `hotfix/*` 分支，解析出 `base_version`、`description`。
- 说明：使用共有集合，保证创建分支时每个仓库都能找到 Tag/分支，不会出现部分仓库成功、部分失败。

---

## 4. 界面设计与交互

### 4.1 导航

在「Tag」与「发版任务」之间新增：

```html
<button class="nav-item" data-view="hotfix" data-admin-only>
  <svg class="nav-icon">...</svg>
  <span>Hotfix</span>
</button>
```

- 仅 admin 可见。
- 非 admin 若当前停留在 hotfix 视图，由 `renderSession()` 回退到 `overview`。

### 4.2 页面布局

```text
┌ Hotfix ──────────────────────────────────────────────────────────────┐
│ ┌ 1. 从基线 Tag 创建 Hotfix 分支 ────┐ ┌ 2. Hotfix 出包 ────────────┐ │
│ │ 基线 Tag  [bugfix-V3.2_..._056 ▼] │ │ Hotfix 分支 [hotfix/... ▼] │ │
│ │ Hotfix 描述 [extpkg            ]  │ │ 版本预览  V3.2.8.056       │ │
│ │ 目标分支  hotfix/V3.2.8.056_extpkg│ │          → V3.2.8.057       │ │
│ │ 目标仓库  simos、business、...     │ │ Tag 预览 hotfix-..._057_...│ │
│ │ [创建 Hotfix 分支]                │ │ 云盘分类 / 配置矩阵 / OTA  │ │
│ │ 结果：各仓库创建成功/跳过/失败     │ │ x86 仿真包 / 测试目标      │ │
│ └───────────────────────────────────┘ │ [计算版本] [Hotfix 出包]   │ │
│                                       └────────────────────────────┘ │
│ ┌ Hotfix 记录 ──────────────────────────────────────────────────────┐ │
│ │ 状态 | 版本 | Tag | 基线 Tag | 分支 | 云盘 | 操作                 │ │
│ │ ...                                                               │ │
│ └───────────────────────────────────────────────────────────────────┘ │
│ 权限不足（非 admin 提示面板）                                          │
└───────────────────────────────────────────────────────────────────────┘
```

### 4.3 交互细节

**面板 1：创建分支**

- 基线 Tag 下拉：显示 `Tag 名（版本 · 日期）`，默认选第一个（最新）。
- 描述输入时实时预览目标分支名；未选择 Tag 或描述为空时显示「填写后自动生成」。
- 点击「创建 Hotfix 分支」：
  - 按钮进入 loading 并禁用；
  - 后端先对全部仓库做预检，预检失败则一个分支都不创建；
  - 成功后在结果区逐仓库展示「已创建 / 已存在且一致，跳过」；
  - 自动刷新 Hotfix 分支下拉，并选中新分支；
  - 清空描述输入，避免重复创建。
- 已存在但提交与基线 Tag 不一致时，明确报错：`分支 hotfix/... 已存在且不在基线 Tag 上，请更换描述或先处理现有分支`。

**面板 2：出包**

- Hotfix 分支下拉来自共有 `hotfix/*` 分支；选中后自动调用预览。
- 版本预览显示：`当前版本 → 目标版本`、`Tag 名`、`基线 Tag`。
- 若分支相对基线 Tag 没有新提交，预览区显示红色错误：
  `该分支相对基线 Tag 没有新提交，无需 Hotfix 出包；如需重打包请使用「重跑已有 Tag」`。
- 构建选项与「手动发版」一致：
  - 云盘分类（必填，白名单）
  - 双配置矩阵 / 单配置（复用 `data-config-matrix-toggle`）
  - OTA 环境（可空）
  - x86 仿真包（仅单配置，复用 `data-sim-package-toggle`）
  - 测试目标 / 任务备注
- 点击「Hotfix 出包」：
  - 二次确认（`confirm`）内容包含分支、目标版本、Tag 名；
  - 成功后结果区展示版本、Tag、Pipeline 链接；
  - 刷新记录表并滚动到记录区；
  - 若进入 `waiting_version_mr` / `auto_merge_failed`，记录表展示版本号 MR 状态与「重试自动合并」按钮。
- 构建类字段不提供手动版本号 / 手动 Tag 名输入，防止绕过服务端版本计算。

**面板 3：Hotfix 记录**

- 只显示 `run.hotfix === true` 的运行记录。
- 列：状态、版本、Tag、基线 Tag、分支、云盘目录、操作。
- 状态复用 `releaseRunStatusText()` / `releaseRunStatusClass()`。
- 版本号 MR 复用 `renderVersionMerge(run)`。
- 操作：
  - 「重试自动合并」→ 复用 `/api/release-runs/{id}/retry-version-merge`
  - 「删除记录」→ 复用 `DELETE /api/release-runs/{id}`（只删记录，不删 Tag/流水线/产物）
- 自动刷新：当存在 `building` 或版本号 MR 处理中的 Hotfix 记录，且当前处于 Hotfix 视图时，每 10 秒刷新一次；离开视图或全部终态后停止。

**空状态**

- 无基线 Tag：提示「所选仓库没有共有的发版 Tag，请先在 Tag 页面完成一次发版」。
- 无 Hotfix 分支：提示「请先在左侧从基线 Tag 创建 Hotfix 分支」。
- 无运行记录：`暂无 Hotfix 出包记录`。

---

## 5. 后端改动

### 5.1 常量与工具函数（server.py 模块级）

新增：

```python
HOTFIX_BRANCH_RE = re.compile(
    r"^hotfix/([VvFfTt]?\d+(?:\.\d+)+)_([A-Za-z0-9.-]+)$"
)
RELEASE_TAG_PARSE_RE = re.compile(
    r"^(?P<slug>.+)_(?P<version>[VvFfTt]?\d+(?:\.\d+)+)_(?P<stamp>\d{12})$"
)

def parse_release_tag(name: str) -> dict[str, str] | None: ...
def require_hotfix_description(value: Any) -> str: ...
def require_hotfix_branch(value: Any) -> str: ...
def hotfix_branch_name(base_version: str, description: str) -> str: ...
def hotfix_next_version(base_version: str, used_versions: set[str]) -> str: ...
```

规则：

- `require_hotfix_description`：非空，`re.fullmatch(r"[A-Za-z0-9.-]+", value)`。
- `require_hotfix_branch`：匹配 `HOTFIX_BRANCH_RE`，并校验版本可被 `normalize_optional_version` 识别。
- `hotfix_next_version`：
  - 以 `normalize_version_number(base_version)` 为起点循环 `bump_version`；
  - 跳过 `used_versions` 中已存在的版本号；
  - 保留 `version_prefix(base_version)`，前缀缺失时默认 `V`；
  - 最多 1000 次，超出抛错。

### 5.2 分支保护

在 `BRANCH_PROTECTION` 增加：

```python
"hotfix": {"push_access_level": NO_ONE, "merge_access_level": MAINTAINER},
```

与 bugfix 一致：禁止直接 push，允许 Maintainer 合并版本号 MR。

### 5.3 GitOpsApp 新增方法

建议放在 `manual_release_run()` 附近（约 958 行后）。

**（1）`hotfix_overview()`**

```python
def hotfix_overview(self) -> dict[str, Any]:
    self.refresh_building_release_runs()
    return {
        "ok": True,
        "base_tags": self.hotfix_base_tags(),
        "branches": self.hotfix_branches(),
        "runs": [run for run in load_release_runs() if run.get("hotfix")],
    }
```

**（2）`hotfix_base_tags()`**

- 遍历 `self.release_repositories()`；
- 每个仓库调用 `tags()`，取共有 Tag 名；
- 用 `RESIDENT_TAG_PATTERN` + `parse_release_tag` 过滤；
- 返回按 `stamp` 倒序的前 50 条：
  `{name, version, stamp, created_at, source_slug}`。

**（3）`hotfix_branches()`**

- 遍历全部业务仓库，取共有 `hotfix/*` 分支；
- 用 `HOTFIX_BRANCH_RE` 解析；
- 返回 `{name, base_version, description}`，按名称倒序。

**（4）`create_hotfix_branch(payload)`**

Payload：

```json
{"base_tag": "bugfix-V3.2_V3.2.8.056_202611091635", "description": "extpkg"}
```

流程：

1. `require_resident_tag(base_tag)`，`require_hotfix_description(description)`。
2. `parse_release_tag(base_tag)` 取 `base_version`；失败抛错。
3. 生成 `branch = hotfix/<base_version>_<description>`。
4. **预检全部仓库**（先不创建）：
   - 仓库存在 `base_tag`（`tags(base_tag)` 精确匹配）；
   - 若 `branch` 已存在：读取分支 commit，必须等于 Tag target commit，否则报错；
   - 记录每个仓库是 `create` 还是 `skip`。
5. 任一预检失败：返回 `{ok: false, phase: "precheck", results: [...]}`，不创建任何分支。
6. 全部通过后逐仓库：
   - 不存在：`create_branch(branch, base_tag)` → `protect_branch(branch, **BRANCH_PROTECTION["hotfix"])`；
   - 已存在且一致：标记跳过。
7. 返回：

```json
{
  "ok": true,
  "branch": "hotfix/V3.2.8.056_extpkg",
  "base_tag": "...",
  "base_version": "V3.2.8.056",
  "results": [
    {"repository_id": "simos", "ok": true, "created": true, "protected": true},
    {"repository_id": "business", "ok": true, "created": false, "existed": true}
  ]
}
```

**（5）`resolve_hotfix_plan(payload)`**

Payload（服务端拒绝客户端传 `tag_name` / `version` / `base_version` / `component_resolutions` / `repository_ids`）：

```json
{
  "branch": "hotfix/V3.2.8.056_extpkg",
  "base_tag": "bugfix-V3.2_V3.2.8.056_202611091635",
  "cloud_category": "车机/CI自动构建",
  "config_matrix_enabled": true,
  "config_matrix": [{"config_ref": "SIMBOT_R6_A", "label": "360", "enabled": true}],
  "config_ref": "",
  "ota_target_envs": [],
  "build_sim_package": false,
  "sim_test_target": "both",
  "sim_test_note": ""
}
```

流程：

1. `branch = require_hotfix_branch(payload["branch"])`。
2. 校验 `branch` 在每一个 `release_repositories()` 中存在，否则报错：
   `仓库 <id> 不存在 Hotfix 分支 <branch>，请先创建分支或在全部仓库补齐`。
3. 解析/确认基线 Tag：
   - 若传 `base_tag`：`require_resident_tag`，并校验它存在于所有仓库；
   - 否则：从 `hotfix_base_tags()` 中找 `version == 分支名中的基线版本` 的最新一条；
   - 找不到则报错「未找到 Hotfix 分支对应的基线 Tag」。
4. 读取 simos 分支上的 `version.info` → `current_version`（保留原前缀）。
5. 收集所有启用仓库已有 Tag 的版本号集合（`parse_release_tag`），`next_version = hotfix_next_version(current_version, used)`。
6. **修复提交校验**：
   - 对每个仓库比较 `branch` 的 commit 与 `base_tag` 的 commit；
   - 全部相同 → 抛错「该分支相对基线 Tag 没有新提交」；
   - 任一不同 → 继续。
7. `resolutions = self.resolve_full_release_components(branch, "release")`；由于步骤 2 已保证所有仓库有分支，不会发生 fallback。
8. 用 `DEFAULT_SCHEDULE + payload` 构造 `task = normalize_release_task({...})`，并 `validate_release_task_sim(task)`。
9. `config_matrix = resolve_config_matrix(task)`；若启用矩阵但为空 → 抛错。
10. 组装 plan（结构与 `resolve_release_plan()` 对齐）：

```python
{
    "task_id": task["id"],
    "schedule_id": task["id"],
    "ref": branch,
    "source_ref": branch,
    "feature_fallback_ref": "release",
    "component_resolutions": resolutions,
    "ota_target_envs": normalize_ota_target_envs(task.get("ota_target_envs")),
    "config_ref": config_ref,
    "config_matrix_enabled": bool(task.get("config_matrix_enabled", True)),
    "config_matrix": config_matrix,
    "source_ref_slug": tag_source_name(branch),
    "version": next_version,
    "version_number": normalize_version_number(next_version),
    "version_prefix": version_prefix(next_version) or "V",
    "release_version": next_version,
    "tag_name": default_tag_name(branch, next_version, stamp),
    "message": release_tag_message("hotfix release build", cloud_category, config_matrix, config_ref),
    "cloud_category": cloud_category,
    "cloud_dir": f"/public/Versions/{date}_{next_version}/{cloud_category}",
    "planned_at": now.isoformat(),
    "repositories": [...],
    "weekly_version": {...},
    "force_week_bump": False,
    "build_sim_package": bool(task.get("build_sim_package", False)),
    "sim_test_target": ...,
    "sim_test_note": ...,
    "execution_type": "full_release",   # 保持现有运行刷新逻辑可用
    "hotfix": True,
    "base_tag": base_tag_name,
    "hotfix_base_version": branch 解析出的基线版本,
    "hotfix_current_version": current_version,
}
```

**（6）`hotfix_preview(payload)`**

- 调用 `resolve_hotfix_plan(payload)`，只返回预览字段：
  `{ok, branch, base_tag, current_version, version, tag_name, component_resolutions, config_matrix}`。
- 错误通过现有 `handle_api` 统一转为 4xx 响应。

**（7）`hotfix_release(payload)`**

```python
@release_runs_locked
def hotfix_release(self, payload):
    plan = self.resolve_hotfix_plan(payload)
    task = normalize_release_task({...})  # resolve_hotfix_plan 内可一并返回 task
    return self.start_full_release_run(task, plan, trigger="hotfix")
```

- `start_full_release_run()` 负责：
  - 组装 `update_version=True`、`base_version=<next_version>`、`base_version_is_final=True`；
  - 创建版本号 MR 并自动合入；
  - 创建 Tag；
  - 触发 SimOS Pipeline；
  - 写入 release_runs。
- 不修改 `create_tag` / `start_simos_pipeline` / 任何 CI 脚本。

### 5.4 修改现有 `release_run_from_result()`

增加 3 个字段，保持向后兼容：

```python
"execution_type": plan.get("execution_type") or "full_release",
"hotfix": bool(plan.get("hotfix", False)),
"hotfix_base_tag": str(plan.get("base_tag") or ""),
```

说明：

- Hotfix 运行仍使用 `execution_type="full_release"`，因此现有 `refresh_building_release_runs()`、`retry_version_merge()`、删除记录等逻辑无需改动。
- 通过 `hotfix: true` 区分 Hotfix 记录。

#### 5.4.1 强制更新版本文件（实现补充）

现有 `plan_version_update()` 有一个保护逻辑：当 `version.info` 记录的 commit 正好是分支 HEAD 的父提交时，会认为版本已是最新而跳过文件更新。Hotfix 的常见场景（Tag 上只加一条修复提交）正好命中该逻辑，会导致 Tag 版本号与 `version.info` 不一致，CI `check-release-version.sh` 失败。

因此增加 `force_version_update` 透传：

- `plan_version_update(..., force_update=False)`：`force_update=True` 时不走“版本已最新”的短路。
- `complete_version_update_plan(..., force_update=False)`：即使所有组件 commit 都未变化，也生成 `version.info` / `software.yaml` 更新动作。
- `create_tag` 接受 `force_version_update`，Hotfix plan 固定为 `True`，由 `start_full_release_run()` 透传到 `create_tag` payload。
- 普通发版不传该字段，行为完全不变。

### 5.5 新增 HTTP 路由（make_handler）

GET：

```python
"/api/hotfix/overview": ("create_tag", app.hotfix_overview),
```

POST：

```python
"/api/hotfix/branches": ("create_tag", lambda: app.create_hotfix_branch(payload)),
"/api/hotfix/preview": ("create_tag", lambda: app.hotfix_preview(payload)),
"/api/hotfix/release": ("create_tag", lambda: app.hotfix_release(payload)),
```

预览同样使用 POST，直接复用出包表单的完整 JSON，避免 config matrix、OTA 多选等数组字段在 query 中失真。

权限统一用 `create_tag`（admin），不新增权限点。

### 5.6 模拟 GitLab 支持从 Tag 建分支

`webapp/simulated_gitlab.py`：

- `create_tag()` 保存 Tag 时，将来源分支的快照（文件、commit、parent_ids）一并存入 Tag 记录。
- `create_branch()` 解析 ref：
  1. 分支名 → 现有逻辑；
  2. Tag 名且存在快照 → 深拷贝快照；
  3. commit SHA → 查找相同 commit_id 的分支快照；
  4. 都找不到 → 保持现有 404 错误。
- 该改动仅影响模拟模式与测试，不影响真实 GitLab 客户端。

---

## 6. 前端改动

### 6.1 index.html

1. 侧边栏新增 Hotfix 导航项（`data-view="hotfix" data-admin-only`）。
2. 新增 `<section id="hotfix" class="view">`：
   - 左侧面板 `#hotfixBranchForm`；
   - 右侧面板 `#hotfixReleaseForm`（复用 `release-form` 样式）；
   - 记录表 `#hotfixRunsBody`；
   - 权限不足面板 `data-user-block`。
3. 关键 DOM id：
   - `#hotfixBaseTag`、`#hotfixDescription`、`#hotfixBranchPreview`、`#createHotfixBranchBtn`、`#hotfixBranchResult`
   - `#hotfixBranchSelect`、`#hotfixVersionPreview`、`#hotfixCalculateBtn`、`#hotfixReleaseResult`
   - `#refreshHotfixBtn`、`#hotfixRunsBody`
4. 构建选项直接复用现有结构：
   - `data-config-matrix-toggle`、`data-config-matrix`、`data-config-single`
   - `data-sim-package-toggle`、`data-sim-package-fields`、`data-sim-package-hint`
   - `class="cloud-category-select"`

### 6.2 app.js

**state 新增**

```js
hotfixBaseTags: [],
hotfixBranches: [],
hotfixRuns: [],
hotfixPollTimer: null,
```

**新增函数**

- `refreshHotfix()`：请求 `/api/hotfix/overview`，更新 state 并渲染。
- `fillHotfixOptions()`：填充基线 Tag 和 Hotfix 分支下拉。
- `updateHotfixBranchPreview()`：根据选中的 Tag 版本 + 描述生成分支名预览。
- `createHotfixBranch()`：提交 `POST /api/hotfix/branches`，展示逐仓库结果，刷新并选中新分支。
- `refreshHotfixPreview()`：请求 `/api/hotfix/preview`，渲染版本/Tag 预览。
- `runHotfixRelease()`：确认后提交 `POST /api/hotfix/release`，展示结果并刷新记录。
- `renderHotfixRuns()`：渲染 Hotfix 记录表。
- `scheduleHotfixPoll()` / `clearHotfixPoll()`：活动状态时 10 秒轮询。

**修改现有函数**

- `switchView()`：
  - `viewId === "hotfix"` 时调用 `refreshHotfix()` 并启动轮询；
  - 离开 hotfix 视图时 `clearHotfixPoll()`。
- `renderSession()`：
  - 非 admin 回退视图列表加入 `"hotfix"`。
- `refreshAll()`：
  - admin 时并行请求 `/api/hotfix/overview`，赋值 `state.hotfixBaseTags/hotfixBranches/hotfixRuns` 并渲染（失败只记录日志，不阻塞其它刷新）。
- `syncSimPackageControls()`：
  - 表单选择器从 `"#scheduleForm, #manualReleaseForm"` 扩展为 `"#scheduleForm, #manualReleaseForm, #hotfixReleaseForm"`。
- `renderScheduleRuns()` / `selectedResidentRun()` / `selectResidentRun()`：
  - 使用 `state.scheduleRuns.filter((run) => !run.hotfix)`，避免 Hotfix 记录混入发版任务历史/ resident 包面板。
- `bindEvents()`：
  - 绑定两个表单提交、计算版本按钮、刷新按钮、记录表点击（重试自动合并/删除）、Tag/描述变更预览。

**记录表渲染**

复用现有函数：

```js
releaseRunStatusText(run.status)
releaseRunStatusClass(run.status)
renderVersionMerge(run)
```

列：状态、版本、Tag、基线 Tag、分支、云盘、操作。

### 6.3 styles.css

优先复用现有样式：

- `.grid.two`、`.panel`、`.form-panel`、`.release-form`、`.readonly-field`
- `.field-hint`、`.button-row`、`.table-wrap`、`.message`、`.sim-create-result`

仅在以下情况补充少量样式：

- Hotfix 记录表列宽；
- 分支预览只读字段的等宽字体/换行。

不新增独立主题或大规模样式。

---

## 7. 测试计划

### 7.1 新增 `webapp/test_hotfix_release.py`

覆盖：

1. **Tag 解析**
   - `bugfix-V3.2_V3.2.8.056_202611091635` → 版本 `V3.2.8.056`、时间戳 `202611091635`。
   - `hotfix-V3.2.8.056_extpkg_V3.2.8.057_202611131530` → 版本 `V3.2.8.057`。

2. **版本号计算**
   - `V3.2.8.056` + 无冲突 → `V3.2.8.057`。
   - 已存在 `V3.2.8.057` → `V3.2.8.058`。
   - 前缀保留：`F3.2.10.42` → `F3.2.10.43`。

3. **创建分支**
   - 全部仓库存在 Tag、无同名分支 → 每个仓库执行 create + protect。
   - 某仓库缺少 Tag → 预检失败，任何仓库都不创建。
   - 分支已存在且 commit 与 Tag 一致 → 幂等跳过。
   - 分支已存在但 commit 不一致 → 报错。

4. **出包计划**
   - `resolve_hotfix_plan` 返回正确的 branch、tag_name、version、base_tag、config matrix、component resolutions。
   - 分支相对基线 Tag 无新提交 → 报错。
   - 某仓库缺少 Hotfix 分支 → 报错。

5. **出包执行**
   - mock `start_full_release_run`，验证 `trigger="hotfix"`、plan 字段、`update_version=True`、`base_version=<next_version>`。
   - 或 mock `create_tag`，验证 Tag 名、版本号、Pipeline 变量。
   - 验证运行记录包含 `hotfix: true`、`hotfix_base_tag`。

6. **模拟客户端**
   - 从 Tag 创建分支后，分支上的 `version.info` 内容与 Tag 一致。

### 7.2 回归测试

在 `webapp/` 下执行：

```bash
python3 -m unittest test_hotfix_release.py
python3 -m unittest test_tag_version_update.py
python3 -m unittest test_feature_package.py
python3 -m unittest test_deploy_runtime.py
```

如环境允许，再执行全量：

```bash
python3 -m unittest discover -s . -p 'test_*.py'
```

### 7.3 手工验证

1. 模拟模式启动：

```bash
GITOPS_MODE=simulation python3 server.py --host 127.0.0.1 --port 8765
```

2. admin 登录，进入 Hotfix：
   - 检查基线 Tag 下拉、分支预览。
   - 创建分支 → 检查结果、分支下拉自动选中。
   - 在模拟数据中向分支追加一次提交（或通过模拟 API），点击计算版本 → 检查版本 +1 和 Tag 预览。
   - 点击 Hotfix 出包 → 检查记录、Pipeline 链接、版本号 MR 状态。
3. 非 admin 登录：
   - 导航不显示 Hotfix；
   - 直接访问 hotfix 视图应回退到分支总览。
4. 真实环境小范围验证（上线前）：
   - 选择一个旧 Tag 创建 hotfix 分支；
   - 确认所有仓库分支创建/保护成功；
   - 推送一个测试提交后预览版本与 Tag；
   - 不实际出包，或使用测试云盘分类完成一次端到端构建。

---

## 8. 假设与决策

1. **不改 CI**：SimOS 与 Workbench 的 CI 脚本、打包脚本、上传脚本均不修改。
2. **不新增存储**：Hotfix 运行记录复用 `webapp/data/release_runs.json`，通过 `hotfix: true` 区分。
3. **不新增权限点**：复用 `create_tag`（admin），符合用户确认结论。
4. **分支覆盖全部业务仓库**：保证 hotfix 构建不会因缺失分支回退到 `release`。
5. **版本号保留基线前缀**：`V`/`F`/`T` 原样保留，仅第四位递增；实际发版 Tag 仍符合 CI 校验。
6. **必须有修复提交**：出包前校验 hotfix 分支相对基线 Tag 至少一个仓库有新提交，否则拒绝，避免 Tag 版本号与 `version.info` 不一致导致 CI 失败。
7. **版本号 MR 自动合并**：沿用现有 `start_full_release_run` 的自动合并逻辑；失败时记录表提供「重试自动合并」。
8. **基线 Tag 范围**：全部启用业务仓库共有的发版 Tag；默认展示最新 50 个。
9. **Hotfix 分支类型**：在分支总览中仍归类为 `other`，不扩展分支类型筛选，减少改动。

---

## 9. 风险与边界

| 风险 | 处理方式 |
| --- | --- |
| 旧 Tag 在部分仓库不存在 | 基线 Tag 只取共有 Tag；创建分支前再次逐仓库预检，任一失败不创建 |
| 分支重名 | 预检 commit；一致则幂等跳过，不一致明确报错 |
| 仓库已存在 `hotfix` 分支 | Git 不允许 `hotfix` 与 `hotfix/...` 同时存在，GitLab 会误报来源 Tag `invalid reference name`；预检会定位冲突分支并提示先重命名/删除。localization 仓库实际命中此场景，其 `hotfix` 分支含 2026-07 未合入提交，不能直接删除，需重命名保留 |
| 版本号已被占用 | 自动第四位递增直到空闲；最终 Tag 创建仍保留并发冲突报错 |
| 无修复提交 | 出包预览阶段直接拒绝，避免 CI 版本校验失败 |
| 版本号 MR 自动合并失败 | 沿用现有 `auto_merge_failed` 状态和「重试自动合并」按钮 |
| 双配置 + 仿真包 | 沿用 `validate_release_task_sim()` 拒绝 |
| 旧 Tag 的组件仓库无对应 Tag | 用户选择更新的共有 Tag；或先补齐 Tag |
| 大量 Tag/分支导致接口慢 | 只返回最近 50 个 Tag；分支取共有集合；接口仅在 admin 刷新和进入 Hotfix 视图时调用 |

---

## 10. 实施顺序

1. `server.py`：常量/工具函数、`BRANCH_PROTECTION["hotfix"]`、`release_run_from_result` 字段。
2. `server.py`：`hotfix_base_tags` / `hotfix_branches` / `hotfix_overview` / `create_hotfix_branch`。
3. `server.py`：`resolve_hotfix_plan` / `hotfix_preview` / `hotfix_release`。
4. `server.py`：注册 4 个 Hotfix 路由。
5. `simulated_gitlab.py`：Tag 快照与从 Tag/SHA 创建分支。
6. `index.html`：导航 + Hotfix 页面结构。
7. `app.js`：状态、刷新、预览、创建分支、出包、记录渲染、事件绑定、轮询。
8. `styles.css`：按需少量补充。
9. 新增 `test_hotfix_release.py` 并跑回归测试。
10. 模拟模式手工验证（可选：真实环境旧 Tag 验证）。
