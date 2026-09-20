# DSH 一期接口契约

协议版本：`1.0`

一期使用“提交任务—查询结果—取消任务—确认投递”协议。它是 Nyar-QQbot 与独立 DSH gateway 之间的项目协议，不是 DSH 自带 API。

## 接口

| 方法与路径 | 用途 |
|---|---|
| `GET /health/live` | 进程存活检查 |
| `GET /health/ready` | 配置、存储与 DSH 运行时就绪检查 |
| `POST /v1/requests` | 接收并持久化 AI 请求，返回请求 ID |
| `GET /v1/requests/{request_id}` | 查询队列、执行与最终结果 |
| `POST /v1/requests/{request_id}/cancel` | 取消排队或正在执行的请求 |
| `POST /v1/deliveries/{action_id}/receipt` | 记录 QQ 投递成功、失败、过期或结果不确定 |

字段的可执行定义位于 [contracts.py](../../services/dsh_gateway/contracts.py)，示例位于 `tests/fixtures/dsh_gateway/`。

除健康检查外，所有接口要求：

```text
Authorization: Bearer <NYAR_DSH_GATEWAY_TOKEN>
```

鉴权令牌最少 32 个字符，只能通过环境变量提供。错误响应使用统一的 `ErrorDetail`，不会返回 FastAPI 校验细节、消息正文或内部异常。

## 运行语义

1. `idempotency_key` 对同一 Bot 必须唯一。相同键和相同请求返回原任务；相同键但内容不同返回 `idempotency_conflict`。
2. `scope.kind + scope.scope_id` 是会话隔离边界。私聊、群聊以及同一用户所在的不同群不得共享 DSH 会话。
3. 回复目标只能来自原始请求。结果只有 `reply_to_message_id`，不能携带模型选择的群号或用户 ID。
4. `deadline_at` 覆盖排队和生成时间，并为 QQ 投递预留时间。过期结果不得发送。
5. 同一聊天域按接收顺序执行；一期本地模型全局生成并发为 `1`。
6. AI 生成完成和 QQ 投递完成是两个状态。发送结果不确定时记录 `uncertain`，不得更换动作 ID 后盲目重发。
7. 请求状态和会话映射是业务状态；`debug=false` 只关闭额外内容级诊断日志。
8. SQLite 是网关请求、会话映射、结果和投递回执的唯一事实源；内存只负责唤醒单 worker，不承载业务状态。
9. 服务重启后，排队请求继续按数据库插入顺序执行；执行中的请求结果不确定，统一转为 `failed / gateway_restarted / retryable=true`，不得自动重放。

## 状态

- 请求：`queued`、`running`、`succeeded`、`failed`、`cancelled`、`expired`。
- 投递：`sent`、`failed`、`expired`、`uncertain`。
- 成功请求必须包含一个 `reply` 动作；失败请求必须包含安全错误对象；其他状态不得提前携带回复文本。

## 安全要求

- 接口拒绝未知字段，避免模型或旧客户端扩展发送目标与权限。
- 时间必须包含时区；服务内部统一转换为 UTC。
- 返回给 QQBot 的错误不得包含堆栈、模型密钥、系统提示词或本机绝对路径。
- 日志默认只记录请求 ID、作用域类型、状态、耗时和错误码，不记录消息正文。

## SQLite 持久化与恢复

- 网关数据库由 `NYAR_DSH_DATABASE_PATH` 指定，默认位于 `data/dsh_gateway/gateway.sqlite3`，不得与 AI 记忆库或其他业务数据库混用。
- 数据库启用 WAL、外键和 schema 版本检查；高于当前服务版本的数据库会拒绝启动，避免旧程序破坏新数据。
- 会话表仅保存作用域哈希，不保存原始 `scope_id`；请求表为了恢复排队任务会保存完整请求正文，因此数据库属于本地敏感数据，必须保持在 Git 忽略目录并纳入本机访问控制与备份策略。
- 已成功生成的动作 ID 和投递回执跨重启保持不变；相同回执可安全重试，不同回执会返回 `delivery_conflict`。

## 本地启动

在独立虚拟环境安装 [requirements-dsh.txt](../../requirements-dsh.txt)，参照 [dsh-gateway.example.env](../../services/dsh_gateway/dsh-gateway.example.env) 设置环境变量，然后运行：

```powershell
python -m services.dsh_gateway
```

服务默认只监听 `127.0.0.1:8765`，使用一个 Uvicorn worker。不要通过增加 worker 数量扩容；一期的 DSH SDK 生命周期、SQLite 队列认领和单并发执行由当前服务进程独占。
