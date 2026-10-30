# DSH 一期接口契约

> 轻量版提示：本页描述旧 `v2.1.0`/历史实验，所述 AI/DSH 工具已从本分支移除；不要在轻量版执行旧启动步骤。需要维护旧系统时使用稳定标签。

> 适用范围（2026-10-29）：本页供现有 V2.1.0 的 DSH 部署、维护或协议核对使用；其中验证记录以各自日期为准。当前开发转向[骰娘核心轻量化](../releases/v2-stable-plan.md)，不据此启动新的 DSH 扩展任务。最新状态见[当前进度](../releases/current-progress.md)。

协议版本：`1.0`

一期使用“提交任务—查询结果—取消任务—确认投递”协议。它是 Nyar-QQbot 与独立 DSH gateway 之间的项目协议，不是 DSH 自带 API。

## 接口

| 方法与路径 | 用途 |
|---|---|
| `GET /health/live` | 进程存活检查 |
| `GET /health/ready` | 配置、存储与 DSH 运行时就绪检查 |
| `GET /v1/capabilities` | 已鉴权的扩展能力查询；二期声明 `window_batch_v1` |
| `POST /v1/requests` | 接收并持久化 AI 请求，返回请求 ID |
| `GET /v1/requests/{request_id}` | 查询队列、执行与最终结果 |
| `POST /v1/requests/{request_id}/cancel` | 取消排队或正在执行的请求 |
| `POST /v1/sessions/reset` | 轮换指定 Bot 当前聊天域的 DSH 会话 generation |
| `POST /v1/deliveries/{action_id}/receipt` | 记录 QQ 投递成功、失败、过期或结果不确定 |

字段的可执行定义位于 [contracts.py](https://github.com/WingWhite-Hzm/Nyar-QQbot/blob/e313223de1bc8547ca242f4b7cad77c16e5bc974/services/dsh_gateway/contracts.py)，示例位于 `tests/fixtures/dsh_gateway/`。

二期以可选批次字段扩展现有请求，单条消息调用保持兼容。扩展语义见 [消息窗口协议与恢复](phase2-message-windows.md)。

除健康检查外，所有接口要求：

```text
Authorization: Bearer <NYAR_DSH_GATEWAY_TOKEN>
```

鉴权令牌最少 32 个字符，只能通过环境变量提供。错误响应使用统一的 `ErrorDetail`，不会返回 FastAPI 校验细节、消息正文或内部异常。

## 运行语义

1. `idempotency_key` 对同一 Bot 必须唯一。相同键和相同请求返回原任务；相同键但内容不同返回 `idempotency_conflict`。`occurred_at` 和 `deadline_at` 是可能在重试中变化的时间元数据，不参与幂等内容判定；已存在任务始终保留第一次提交的时间和 deadline。
2. `scope.kind + scope.scope_id` 是会话隔离边界。私聊、群聊以及同一用户所在的不同群不得共享 DSH 会话。
3. 回复目标只能来自原始请求。结果只有 `reply_to_message_id`，不能携带模型选择的群号或用户 ID。
4. `deadline_at` 覆盖排队和生成时间，并为 QQ 投递预留时间。过期结果不得发送。
5. 同一聊天域按接收顺序执行；一期本地模型全局生成并发为 `1`。
6. AI 生成完成和 QQ 投递完成是两个状态。发送结果不确定时记录 `uncertain`，不得更换动作 ID 后盲目重发。
7. 请求状态和会话映射是业务状态；`debug=false` 只关闭额外诊断元数据，不改变队列、恢复或错误语义。
8. SQLite 是网关请求、会话映射、结果和投递回执的唯一事实源；内存只负责唤醒单 worker，不承载业务状态。
9. 服务重启后，排队请求继续按数据库插入顺序执行；执行中的请求结果不确定，统一转为 `failed / gateway_restarted / retryable=true`，不得自动重放。
10. 会话重置只递增当前 `bot_id + scope.kind + scope.scope_id` 的 generation；之前的请求和投递记录保留，其他私聊与群聊会话不变。

## 状态

- 请求：`queued`、`running`、`succeeded`、`failed`、`cancelled`、`expired`。
- 投递：`sent`、`failed`、`expired`、`uncertain`。
- 成功请求必须包含一个 `reply` 动作；失败请求必须包含安全错误对象；其他状态不得提前携带回复文本。

## 安全要求

- 接口拒绝未知字段，避免模型或旧客户端扩展发送目标与权限。
- 时间必须包含时区；服务内部统一转换为 UTC。
- 返回给 QQBot 的错误不得包含堆栈、模型密钥、系统提示词或本机绝对路径。
- 日志默认只记录请求 ID、作用域类型、状态、耗时和错误码，不记录消息正文。
- `NYAR_DSH_DEBUG=true` 只提升 gateway 自身日志并增加触发类型、正文长度、是否有显示名和剩余 deadline 等白名单字段；任何模式都不记录原始身份、正文、提示词、令牌、密钥、异常正文或数据路径。
- Uvicorn access log 固定关闭；投递错误码必须符合安全标识符格式，避免换行等日志注入字符。
- 一期故障语义、重试规则、日志事件和排查顺序见 [phase1-failure-matrix.md](phase1-failure-matrix.md)。

## SQLite 持久化与恢复

- 网关数据库由 `NYAR_DSH_DATABASE_PATH` 指定，默认位于 `data/dsh_gateway/gateway.sqlite3`，不得与 AI 记忆库或其他业务数据库混用。
- 数据库启用 WAL、外键和 schema 版本检查；高于当前服务版本的数据库会拒绝启动，避免旧程序破坏新数据。
- 会话表仅保存作用域哈希，不保存原始 `scope_id`；请求表为了恢复排队任务会保存完整请求正文，因此数据库属于本地敏感数据，必须保持在 Git 忽略目录并纳入本机访问控制与备份策略。
- schema v2 为每个哈希作用域持久化 generation；从 v1 启动时自动回填 generation 0 和原运行会话 ID，不丢失已有请求。
- 当前 schema v3 增加显式三期请求的执行快照、回复/沉默决策及周期唯一关联；从 v1/v2 自动迁移并保留旧请求和回执。只有携带 `decision_options` 的请求进入该路径，详情见 [三期决策协议和进度](phase3-context-decisions.md)。
- 已成功生成的动作 ID 和投递回执跨重启保持不变；状态、平台消息 ID 和错误字段相同的回执可安全重试，`recorded_at` 不参与冲突判定；不同投递结果会返回 `delivery_conflict`。

## 本地启动

在独立虚拟环境安装 [requirements-dsh.txt](https://github.com/WingWhite-Hzm/Nyar-QQbot/blob/e313223de1bc8547ca242f4b7cad77c16e5bc974/requirements-dsh.txt)，参照 [dsh-gateway.example.env](https://github.com/WingWhite-Hzm/Nyar-QQbot/blob/e313223de1bc8547ca242f4b7cad77c16e5bc974/services/dsh_gateway/dsh-gateway.example.env) 设置环境变量，然后运行：

```powershell
python -m services.dsh_gateway
```

服务默认只监听 `127.0.0.1:8765`，使用一个 Uvicorn worker。不要通过增加 worker 数量扩容；一期的 DSH SDK 生命周期、SQLite 队列认领和单并发执行由当前服务进程独占。

## QQBot 接入配置

QQBot 与 gateway 必须使用同一个令牌环境变量，但令牌值不得写入 `config.json`。推荐的 QQBot 配置为：

```json
{
  "ai": {
    "enabled": true,
    "backend": "dsh",
    "dsh_gateway_url": "http://127.0.0.1:8765",
    "dsh_gateway_token_env": "NYAR_DSH_GATEWAY_TOKEN",
    "dsh_bot_id": "nyar-qqbot",
    "dsh_poll_interval_seconds": 0.25,
    "dsh_http_timeout_seconds": 10,
    "dsh_delivery_outbox_path": "data/dsh_bot/delivery.sqlite3",
    "dsh_delivery_retry_seconds": 5,
    "timeout_seconds": 300,
    "trigger_keywords": ["奈亚子"],
    "proactive_reply_enabled": false
  }
}
```

- `dsh_gateway_url` 只允许无路径、查询参数和片段的 HTTP loopback 地址；客户端不会继承系统 HTTP 代理。
- `timeout_seconds` 是从提交到得到最终动作的总等待时间；超时或 QQBot 任务取消时，客户端会请求 gateway 取消任务。
- 原有 `.ai` 开关、私聊和群聊关键词触发规则继续生效；一期 DSH 模式不启用主动发言。协议仍兼容独立 `GROUP_AT_MESSAGE_CREATE` 事件的 `group_at` 类型，但正式部署启用群全量消息后，事件内容没有可供程序判断的机器人 `@` 标记，因此仅 `@机器人` 而正文不含关键词时不触发。
- `.ai off` 会取消同一聊天域的在途 DSH 生成；即使取消与生成结束同时发生，QQBot 也会在投递前复核持久化开关的版本，并抑制旧版本生成的回复。
- `.ai reset` 会先取消同域在途生成，再调用 gateway 仅轮换当前域会话；旧 AI 记忆、业务数据和其他域均不改动。
- 客户端会再次校验 `reply_to_message_id` 等于原始 QQ 消息 ID，然后发送引用回复。发送成功记录 `sent`；发送结果不确定记录 `uncertain`。
- DSH 动作在调用 QQ API 前写入独立 Bot outbox；回执写入网关失败时持久化重试，Bot 重启后的未决发送边界只会记为 `uncertain`，不重发 QQ。
- 回执确认只设置 outbox 的 `acknowledged_at`，不删除动作终态；重复动作在确认后、重启后仍被拒绝。旧库自动新增确认列，原记录仍待补偿。已确认记录不再重试且不计入观察工具的积压数量，保留原结果用于冲突检查与去重。
- 回复在前置持久化/异步回调前后均检查有效期；处理期间过期也会写入 `expired / action_expired`，不调用 QQ API。
- DSH 错误只按稳定错误码映射到已有安全回复模板，不把远端错误正文或内部异常发送到 QQ。

可先运行不依赖真实模型和 QQ 凭据的客户端联调检查，它会启动真实 loopback HTTP 服务并覆盖提交、轮询、固定回复目标与投递回执：

```powershell
.\.venv\Scripts\python.exe tools\smoke_dsh_qqbot_client.py
```

随后用 `tools/smoke_dsh_gateway.py` 验证 gateway、DSH SDK 与实际模型链路。两项通过后，再进入真实 QQ 账号灰度。

完整的双环境部署顺序、上线前门禁、真实 QQ 检查表和回滚条件见 [phase1-operations.md](phase1-operations.md)。

## DSH 模式与旧 AI 链路隔离

当 `ai.enabled=true` 且 `ai.backend="dsh"` 时，QQBot 只保留接入 DSH 必需的能力：

- 保留 `.ai` 的聊天域开关/会话重置、私聊/群聊触发判断、业务消息记录、回复回放和投递回执。
- 不构造旧 `AiRuntime`、`AiTaskManager`、任务锁、感觉记忆、短时记忆、长时记忆仓储或记忆维护服务。
- 不启动旧记忆维护和群聊主动回复任务，不缓存用于主动回复的 QQ 群 API 对象。
- 不探测或启动 llama.cpp；`auto_start_server` 等旧后端配置在 DSH 模式下不产生运行时副作用。
- `.rag` 属于 QQBot 旧文件检索入口，在 DSH 模式下固定返回未启用，不读取或外发旧 RAG 数据。

这些限制由后端类型强制执行；即使旧记忆、主动回复或 RAG 配置仍为 `true`，也不能重新开启旧链路。DSH gateway 的会话与请求状态继续只写入它自己的 SQLite 数据库。
