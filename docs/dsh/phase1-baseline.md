# DSH 一期基线

记录日期：2026-09-19

## 当前基线

- Git 基线：`83f3a5b`（`main`）。
- Python：3.13.5，目标环境为 Windows x86-64。
- 原项目测试：`458` 项通过，命令为：

  ```powershell
  .\.venv\Scripts\python.exe -m unittest discover -s tests -v
  ```

- 加入 T0-T4 测试后：`498` 项通过。

- DSH Python SDK：`deepseek-harness-sdk==0.1.5rc1`。
- DSH Windows 运行时：`deepseek-harness-runtime-bin==0.1.5rc1`。
- 已完成的 PoC：完整 `sdk` Profile 能连接本地 Qwen，完成多轮对话、会话复用和文件工具调用。
- 记录基线时，本地模型端口 `127.0.0.1:8080` 未监听。

## T0 产物

- [requirements-dsh.txt](../../requirements-dsh.txt) 固定独立 DSH 环境的直接依赖。
- [check_dsh_profile.py](../../tools/check_dsh_profile.py) 校验 SDK／运行时版本及安全覆盖层展开结果。
- [smoke_dsh_chat.py](../../tools/smoke_dsh_chat.py) 通过安全覆盖层执行真实模型调用；本地开发时添加 `--manage-local-model`，会话连续性测试再添加 `--multi-turn`。
- [probe_dsh_context_window.py](../../tools/probe_dsh_context_window.py) 使用独立会话在多个压力档位验证首轮标记保留；只输出轮次、累计测试提示字符数、耗时和状态，不输出提示词、标记或模型回复。
- [smoke_dsh_gateway.py](../../tools/smoke_dsh_gateway.py) 验证 HTTP、SQLite 持久队列、SDK 和真实本地模型的完整 T3/T4 链路。
- DSH 运行数据继续使用被 Git 忽略的独立目录，不写入源码或提交凭据。

## 约束

- 完整 `sdk` Profile 仅用于早期 PoC，不得作为 QQ 聊天生产配置。
- QQBot 和 DSH gateway 使用不同虚拟环境与启动入口。
- 开发环境的本地模型失败时不得自动回退到收费 API。
- 一期不迁移旧记忆、不恢复完整 RAG、不启用定时或自主发言。
