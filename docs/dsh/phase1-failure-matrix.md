# DSH 一期故障矩阵与诊断

> 轻量版提示：本页描述旧 `v2.1.0`/历史实验，所述 AI/DSH 工具已从本分支移除；不要在轻量版执行旧启动步骤。需要维护旧系统时使用稳定标签。

> 适用范围（2026-10-29）：本页供现有 V2.1.0 的 DSH 部署、维护或协议核对使用；其中验证记录以各自日期为准。当前开发转向[骰娘核心轻量化](../releases/v2-stable-plan.md)，不据此启动新的 DSH 扩展任务。最新状态见[当前进度](../releases/current-progress.md)。

更新时间：2026-10-18

本表定义一期可观测的失败语义。QQBot 只能依据稳定错误码决定是否提示用户，不得把 gateway、DSH SDK、模型或本机异常正文转发到 QQ。

## HTTP 与队列

| 场景 | HTTP | 错误码 | 可重试 | 状态与处理 |
|---|---:|---|---|---|
| Bearer 缺失或错误 | 401 | `unauthorized` | 否 | 不读取或写入请求数据 |
| 请求字段、时区或长度非法 | 422 | `invalid_request` | 否 | 不回显校验细节和消息正文 |
| gateway 尚未就绪 | 503 | `not_ready` | 是 | QQBot 返回安全的暂不可用提示 |
| 持久队列已满 | 503 | `queue_full` | 是 | 不创建新请求记录 |
| 幂等键对应不同内容 | 409 | `idempotency_conflict` | 否 | 保留原请求，不覆盖、不重放 |
| 请求或动作不存在 | 404 | `not_found` | 否 | 不泄露数据库或标识符细节 |
| 投递回执与既有记录冲突 | 409 | `delivery_conflict` | 否 | 保留第一份回执 |
| 存储暂不可用 | 503 | `not_ready` | 是 | readiness 变为未就绪，不以内存状态替代数据库 |
| API 未预期异常 | 500 | `internal_error` | 否 | 返回固定安全文本，日志不记录异常正文 |

## DSH 执行

| 场景 | 请求终态 | 错误码 | 可重试 | 运行语义 |
|---|---|---|---|---|
| SDK 初始化失败 | 保持排队 | `dsh_unavailable` | 是 | readiness 为未就绪，单 worker 定时重试 |
| 模型或 SDK 超时 | `failed` | `timeout` | 是 | 不发送迟到结果 |
| SDK 传输不可用 | `failed` | `dsh_unavailable` | 是 | 后续请求前重新初始化 runtime |
| 正常失败 | `failed` | `dsh_failed` | 否 | 不把 SDK 异常正文写入响应或日志 |
| 清理推理标签后为空 | `failed` | `empty_response` | 否 | 不向 QQ 发送空回复 |
| 未分类执行异常 | `failed` | `internal_error` | 否 | 回收当前 runtime，记录安全事件 |
| 排队或执行时取消 | `cancelled` | — | — | 丢弃迟到结果，不生成投递动作 |
| gateway 重启时任务正在执行 | `failed` | `gateway_restarted` | 是 | 不自动重放；由调用方决定是否重新提交 |
| deadline 已过 | `expired` | — | — | 不调用模型，不允许投递 |

## QQBot 与投递

| 场景 | 处理 |
|---|---|
| gateway 轮询超时或 QQBot 任务取消 | 尽力调用取消接口；不发送未知结果 |
| 生成期间同域执行 `.ai off` | 取消在途任务；若取消与完成竞态，投递前的状态版本复核仍会抑制旧回复 |
| 生成期间同域执行 `.ai reset` | 取消在途任务后轮换该域 generation；新请求不再进入旧 DSH 会话 |
| 会话重置时 gateway 不可用 | 返回固定安全提示；不改动本地开关、其他聊天域或业务数据 |
| 投递前聊天开关不可读 | 安全抑制回复，写入 `failed / chat_state_unavailable` 回执 |
| 投递前聊天开关版本已变更 | 安全抑制回复，写入 `failed / chat_state_changed` 回执 |
| gateway 回复目标不是原消息 | 按协议错误拒绝，不调用 QQ 发送接口 |
| gateway 回复在最终发送前过期（包括前置持久化或异步回调期间） | 回调结束后再次校验；不调用 QQ 发送接口，写入 `expired / action_expired` 回执 |
| Bot 在 QQ 发送边界内重启 | 持久化待处理动作收敛为 `uncertain / bot_restarted`；禁止自动重发 QQ |
| QQ 明确发送成功 | 写入 `sent` 回执 |
| QQ 调用抛错或结果不确定 | 写入 `uncertain` 回执，不自动重复发送 |
| 回执写入失败 | 保留在 Bot 本地 outbox 并周期补偿；只记录动作 ID 和异常类型，不因此重复发送 QQ 消息 |
| 回执已确认后再次收到同一动作（包括 Bot 重启后） | 已确认终态继续参与去重，不再次发送 QQ，也不重新进入回执补偿队列 |
| gateway 返回非法 JSON、超大响应或危险错误码 | 按协议错误拒绝；正文不进入用户回复或日志 |

## 统一监督预览

| 场景 | 处理 |
|---|---|
| gateway 目标端口在启动前已被占用 | 不创建任何子进程，提示先停止旧实例或释放端口 |
| readiness 返回的实例标识与本次监督运行不一致 | 停止刚创建的 gateway 子进程，不启动 QQBot |
| gateway 未在时限内 ready 或提前退出 | 停止 gateway，不启动 QQBot |
| gateway 运行中异常退出 | 在上限内退避重启 gateway；QQBot 不随之重启 |
| 监督器被强制终止 | Windows Job Object 回收 gateway 与 QQBot 子进程 |

## 日志白名单

常规日志允许出现：

- `event`、内部生成的 `request_id` 或 `action_id`；
- `scope_kind`、`status`、`duration_ms`、稳定 `error_code`；
- runner 重试间隔和重启恢复计数。

设置 `NYAR_DSH_DEBUG=true` 后，额外允许出现：

- `trigger`、`text_chars`、`display_name_present`、`deadline_remaining_ms`。

任何模式都禁止记录消息/回复正文、原始 `scope_id`、发送者 ID 或昵称、源 QQ 消息 ID、平台回执 ID、系统提示词、令牌、模型密钥、异常正文和本机数据路径。Debug 级别只应用于 `services.dsh_gateway` 命名空间；Uvicorn 保持 INFO 且 access log 固定关闭，避免扩大第三方日志面或让路径参数进入访问日志。

## 排查顺序

1. 请求 `/health/live` 确认进程存活，再请求 `/health/ready` 确认存储、worker 和 DSH runtime 就绪。
2. 按 `request_id` 检索 `event=dsh_request_accepted`、`started`、`finished` 或 `persist_failed`；不要用消息正文检索日志。
3. 结合 `status`、`duration_ms` 和 `error_code` 判断是排队、执行、存储还是 QQ 投递故障。
4. `uncertain`、`gateway_restarted` 和客户端超时都不得盲目重发；先核对原请求与投递状态。
5. SQLite 含请求正文，只能在本机受控环境检查，不得复制到日志、工单或聊天记录。

对应自动化覆盖位于 `tests/test_dsh_gateway_diagnostics.py`、`tests/test_dsh_gateway_api.py`、`tests/test_dsh_gateway_service.py`、`tests/test_dsh_gateway_client.py`、`tests/test_dsh_stack_supervisor.py` 和 `tests/test_bot_message_handling.py`。
