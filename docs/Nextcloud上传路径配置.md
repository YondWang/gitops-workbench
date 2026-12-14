# Nextcloud 上传路径配置

所有上传位置都相对于 `/public/Versions/`。用户可在这个目录内自由组织中文、多级目录，不能输入宿主机绝对路径。

## 页面操作

目录规则统一在导航中的「配置 → 上传目录规则」维护。管理员可以添加多条规则、编辑名称和路径、插入变量、查看路径示例，并保存或撤销修改。勾选任意规则旁的「默认规则」并保存后，所有新出包表单和新定时任务都会自动选用该规则。普通用户可以查看规则和默认标记，在有权限的出包模块选用。

必须保留至少一条规则，且恰好一条为默认。新增首条规则会自动成为默认；删除默认规则时，自动将第一条剩余规则设为默认。首次使用的默认规则是 `{date}_{version}/车机/CI自动构建`，完整目录如 `/public/Versions/2026-12-14_V3.1.24.020/车机/CI自动构建`。如果之前配置过分类，则沿用原默认分类；已有目录规则还没有默认标记时，优先选择名称匹配原默认分类的规则，否则选择第一条。

Feature 测试包、Hotfix 出包、创建 Tag、手动完整发版、定时发版任务、已有 Tag 重跑和自动化测试页面只保留「上传目录规则」下拉框和只读路径预览：

1. 从下拉框选用配置页保存的规则；不额外选择时使用配置页中唯一的默认规则。已有 Tag 重跑和自动化测试默认沿用原运行目录，也可手动选用配置规则。
2. 查看自动生成的完整路径预览。未确定的版本、分支或运行编号显示占位文本；实际值在执行时生成并冻结。
3. 提交后在运行记录或操作结果中查看确定的目录。其他构建已占用目录时，发布失败并保留原文件。

修改共享规则不会重写已保存任务和历史运行。打开旧任务时，即使原规则已修改或删除，下拉框也会显示「当前已保存规则」并保留原路径；重新选择配置页中的规则后，才会替换任务保存的规则。配置页未保存的修改不会因后台刷新而丢失。

## 目录变量

| 变量 | 含义 |
| --- | --- |
| `{date}` | 本次运行启动时的上海日期，如 `2026-12-14` |
| `{version}` | 正式版本号（含前缀），或 Feature 的 T 构建编号 |
| `{branch}` | 来源分支，斜杠等字符转换为 `-`，作为单层目录名 |
| `{run_id}` | 本次运行的唯一编号 |

示例：

```text
项目A/Feature/{branch}/{version}
车机/Hotfix/{version}/{run_id}
{date}_{version}/车机/CI自动构建
项目A/2026年12月/{version}
```

配置页的规则指定产物的共同上级目录。系统继续生成 `resident/`、`deb/`、`sim-x86/`、`sim-test-report/<任务编号>/` 等内部目录。缺少的目录自动创建。

## 保存与重试

- 定时任务保存目录规则，每次运行重新代入变量。旧任务没有规则时自动延续 `{date}_{version}/<原分类>`。
- Feature 新表单使用共享默认规则；旧客户端不传规则时兼容 `<分类>/{version}`。其签名上下文、运行记录和服务器实际目录保持一致。
- 完整发版启动时冻结路径；等待 MR、跨天上传、失败重试不会重新计算路径。版本 MR 等待记录及 Tag 元数据保存同一份路径。
- 已有 Tag 重跑选择「沿用原运行目录」时优先沿用历史运行或 Tag 元数据中的确定路径和发布编号。选用其他规则则创建新的发布目标；不能覆盖其他运行拥有的目录。
- 仿真包及报告继承运行路径。旧报告任务按创建日期推导兼容路径，继续使用原发布方式。
- 目录最长 1024 UTF-8 字节，单层最长 255 字节；拒绝绝对路径、空层级、`.`、`..`、反斜杠、控制字符及经符号链接跳出 Versions 的目标。
- 新路径下的 `.versions-publication.json` 记录归属；同一运行可重试，其他运行及没有归属标记的已有非空目录默认报冲突。禁止在一个构建目录内部再发布另一套构建。

## 发布与升级

这项功能跨 Workbench、可信 Feature CI、SimOS CI 和宿主机发布器。只更新页面无法启用整条链路。

1. 更新 Workbench 随包的 `deploy/publishers/simos-ci-publish-resident`、`simos-ci-publish-sim`；两者均需支持 `--capability versions-relative-path-v1`。部署器会按内容更新宿主机程序，并检查该能力。
2. 将 SimOS 的 `ci/resident/publish-resident-from-gitlab-package.sh`、`ci/deb/publish-debs-from-gitlab-package.sh`、`ci/sim/publish-sim-to-cloud.sh` 及两份服务器脚本合入实际出包来源分支。调用方把 `SIMOS_CLOUD_RELATIVE`、`SIMOS_PUBLICATION_ID` 显式转为 CLI 参数，避免 sudo 清除环境变量。
3. 更新受保护 `ci/feature-package` 中的上下文校验、Nextcloud 发布与 reconcile 脚本，然后更新 WebApp。
4. 用小型测试产物验证自定义目录、四类产物、Nextcloud 索引和重试。现有版本目录不迁移。

旧 Tag 固化了旧 CI 脚本，无法通过升级 WebApp 改写该 Tag 内的上传逻辑。WebApp 在创建新 Tag 前及启动自定义路径 Pipeline 前检查来源脚本；不支持时明确提示先升级来源并创建新 Tag。旧 Tag 沿用原方式重跑仍可保留历史行为。

## 验证

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s webapp -p 'test_cloud_paths.py' -v
node webapp/test_cloud_paths_ui.cjs
bash -n deploy/publishers/simos-ci-publish-resident
bash -n deploy/publishers/simos-ci-publish-sim
```

发布器测试使用临时目录和关闭索引扫描的环境变量，实际调用随包发布器验证输出，不写入真实 Nextcloud。
