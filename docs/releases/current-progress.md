# 当前项目进度

更新时间：2026-10-31。本页为接续入口，范围见[轻量化路线](v2-stable-plan.md)，迁移记录见[迁移说明](v2-lightweight-migration.md)。

## 当前工作目录

- 当前开发目录：`E:/coding/python/Nyar-QQbot`，分支 `main`。轻量源码提交 `59d8edf` 及迁移记录 `369014e` 已快进合入本地主线，不再使用原 DSH 联合启动入口。
- 三期实验已作为废案归档，标签 `archive/phase3-checkpoint-2026-10-31` 指向 `116f8f0`。原分支已删除，需要恢复实验时从该标签新建独立检出，不混入当前轻量目录。
- 原 C 盘轻量工作树已释放分支占用，其验证材料保存在 E 盘 `.codex-tmp/lightweight-e-drive-switch/origin-validation/`。
- `llama.cpp` 已由用户迁出原 E 盘项目目录；本次没有移动或修改其外部运行时。

## 当前目标与成果

V2 长期保留为无需 AI 的轻量骰娘；V3 在独立 Dice-Skill 项目发展。启动、配置、命令与业务服务解除 AI/DSH 导入；骰点表达式、参数解析和规则独立于命令编排。发布工具拒绝含已退役 AI/DSH 组件的旧提交，历史文档仍可追溯。

账号、配置、业务数据和图片等 4,447 个本地文件切换前后摘要一致。旧 AI 配置被安全忽略，业务数据格式不变。PyCharm 的 `main` 运行配置指向本目录入口与 `.venv313/Scripts/python.exe`；原 `.venv` 实验环境保留，不作为轻量版验证环境。

E 盘全新 Python 3.13.5 基础依赖环境：180 项离线测试通过（11.843 秒），真实账号/配置 `--check-only` 和 `pip check` 通过。日志：`.codex-tmp/lightweight-e-drive-switch/tests-clean-env.log`。切换备份及旧字节码在同目录内保存。

## 下一步

在指定 QQ 测试域验收命令、暗骰、角色卡权限、回放和重启行为，再确定轻量版版本号并发布。此次分支整理仅在本地完成，没有推送远程或启动 QQ。`v2.1.0` 仍代表旧完整版本，合入主线不等于完成发布验收。

## 本地分支整理（2026-10-31）

- 当前仅保留本地开发分支 `main`；`codex/v2-lightweight` 合并后删除。
- 一期 DSH 已包含在旧主线中，其分支删除，归档标签 `archive/dsh-phase1-2026-10-31` 保留 `ef89a11`；重复的稳定发布分支也已删除，旧稳定版由 `v2.1.0` 保留。
- 三期废案与轻量版模拟合并有 39 处冲突，故仅归档，不合并其 AI/DSH 代码。
- 远程 `origin/main` 和 `origin/codex/v2-stable-release` 未修改；归档标签尚未推送。
- 两个 C 盘工作树保留 detached 快照，不再占用本地分支；后续开发使用 E 盘目录。
