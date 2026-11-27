# 文档索引与记录用途

整理日期：2026-10-29。

## 当前入口

| 文档 | 用途 |
|---|---|
| [当前进度](releases/current-progress.md) | 当前目标、代码状态和接续任务的唯一入口 |
| [v2.3.0 发布笔记](releases/v2.3.0.md) | 轻量版功能、升级影响和实机验收状态 |
| [V2 轻量化路线](releases/v2-stable-plan.md) | 待实施范围、顺序与验收条件 |
| [使用指南](../README.md) | 现有 V2 功能的使用与配置；当前轻量分支的功能与配置 |
| [技术说明](../TECHNICAL.md) | 轻量分支实现及数据边界 |
| [更新记录](../CHANGELOG.md) | 已发布变化与未发布文档整理 |

轻量版切换与验证见[迁移说明](releases/v2-lightweight-migration.md)。

## 旧稳定版维护参考

[v2.1.0 说明](releases/v2.1.0.md)保存版本范围、发布依据、升级及回滚步骤。以下说明只供维护旧 v2.1.0 或追溯实验使用；所述工具已从轻量分支移除，旧源码链接指向稳定提交：

- [DSH 接口契约](dsh/phase1-contract.md)
- [部署与回滚](dsh/phase1-operations.md)
- [上线配置](dsh/phase1-release-config.md)
- [故障矩阵](dsh/phase1-failure-matrix.md)
- [二期消息窗口](dsh/phase2-message-windows.md)

## 历史记录

| 文档 | 保留理由与适用边界 |
|---|---|
| [一期基线](dsh/phase1-baseline.md) | 当时的依赖、环境和测试证据，不代表当前运行状态 |
| [一期进度](dsh/phase1-progress.md) | 多次实施与验收记录；旧阶段路线和待办已失效 |
| [三期实验](dsh/phase3-context-decisions.md) | 未完成实验的协议与验证记录，不作为当前开发任务 |
| [RC1](releases/v2.1.0-rc.1.md)、[RC2](releases/v2.1.0-rc.2.md) | 候选范围和验证证据；稳定发布结论见 v2.1.0 |
| [10 月 23 日暂停记录](releases/paused-2026-10-23.md) | 已关闭的暂停点，仅用于追溯，不执行其中恢复步骤 |

历史记录原路径保留，避免破坏源码、会话和其他文档中的链接。历史页的“当前”“下一步”“待实施”只描述其记录时间；接续工作统一从当前进度开始。

## 本地记录与生成产物

`.codex-tmp/releases/`、`.codex-tmp/checkpoints/` 的发布回执、验证报告、源码包和实验备份保留原貌，不当作当前任务清单；检查点不等于完整业务数据备份。运行日志、配置、数据库不随轻量化自动清理；旧运行提示词已从本分支移除，历史版本仍保留。

V3 已由外部 Dice-Skill 项目承接，最新任务与验收以该项目文档为准。本仓库只保留带核对日期的简要进展与职责边界。
