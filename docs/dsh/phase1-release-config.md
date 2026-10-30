# DSH 一期正式上线测试配置与观察口径

> 轻量版提示：本页描述旧 `v2.1.0`/历史实验，所述 AI/DSH 工具已从本分支移除；不要在轻量版执行旧启动步骤。需要维护旧系统时使用稳定标签。

> 适用范围（2026-10-29）：本页供现有 V2.1.0 的 DSH 部署、维护或协议核对使用；其中验证记录以各自日期为准。当前开发转向[骰娘核心轻量化](../releases/v2-stable-plan.md)，不据此启动新的 DSH 扩展任务。最新状态见[当前进度](../releases/current-progress.md)。

更新时间：2026-09-21

本次上线测试使用已经通过真实本地模型冒烟的 `Qwen3-14B-Q4_K_M-GGUF`，环境固定为 `phase1-gray`。测试期间不要改变 `NYAR_DSH_ENVIRONMENT`、`dsh_bot_id` 或 gateway 数据库，否则同一聊天域会得到新的 DSH 会话。

## 1. 流量边界

- 首批只启用 `1` 个测试私聊；通过后增加 `1` 个测试群。
- gateway 全局生成并发保持 `1`，同时在途请求不超过 `2`，队列容量设为 `8`。
- 单条测试消息建议不超过 `1000` 个字符；单个聊天域在长上下文边界测试完成前最多连续测试 `10` 个用户轮次。
- 私聊和群聊使用不同的无个人信息测试编号，不使用真实姓名、角色卡或跑团正文。
- 主动回复、旧 RAG、旧记忆维护和模型提取全部关闭。

长上下文边界探针已实现但按当前决定后置执行。正式扩大流量前，使用部署手册中的 `probe_dsh_context_window.py` 分别验证 `2`、`6`、`10` 个填充轮次；更换模型、上下文长度或供应商后必须重新执行，不能沿用其他模型的结果。

## 2. 本地模型服务

在独立终端启动已验证的 GGUF 模型，把 `<GGUF_MODEL_PATH>` 替换为本机真实文件：

```powershell
.\llama.cpp\llama-server.exe `
  -m "<GGUF_MODEL_PATH>" `
  -ngl 99 `
  -c 4096 `
  --host 127.0.0.1 `
  --port 8080 `
  --reasoning off `
  --reasoning-format none
```

模型端口必须只监听 loopback。启动 gateway 前确认 `http://127.0.0.1:8080/v1/models` 可用；模型服务的上下文、显存或进程错误单独记录，不要把模型日志中的提示词正文复制到测试报告。

## 3. Gateway 配置

可直接复制的 PowerShell 模板位于 [dsh-gateway.phase1-gray.ps1.example](https://github.com/WingWhite-Hzm/Nyar-QQbot/blob/e313223de1bc8547ca242f4b7cad77c16e5bc974/services/dsh_gateway/dsh-gateway.phase1-gray.ps1.example) 和 [dsh-bot.phase1-gray.ps1.example](https://github.com/WingWhite-Hzm/Nyar-QQbot/blob/e313223de1bc8547ca242f4b7cad77c16e5bc974/services/dsh_gateway/dsh-bot.phase1-gray.ps1.example)。分别复制到被 Git 忽略的 `data/dsh_gateway/gateway-env.ps1`、`data/dsh_gateway/bot-env.ps1`，并让两个文件使用同一个随机令牌：

```powershell
New-Item -ItemType Directory -Force data\dsh_gateway | Out-Null
Copy-Item services\dsh_gateway\dsh-gateway.phase1-gray.ps1.example `
  data\dsh_gateway\gateway-env.ps1
Copy-Item services\dsh_gateway\dsh-bot.phase1-gray.ps1.example `
  data\dsh_gateway\bot-env.ps1
$tokenBytes = New-Object byte[] 32
$tokenGenerator = [Security.Cryptography.RandomNumberGenerator]::Create()
try {
  $tokenGenerator.GetBytes($tokenBytes)
} finally {
  $tokenGenerator.Dispose()
}
$generatedGatewayToken = -join ($tokenBytes | ForEach-Object { $_.ToString("x2") })
```

将 `$generatedGatewayToken` 的值写入两个本地脚本后执行 `Remove-Variable generatedGatewayToken, tokenBytes, tokenGenerator`；不要把令牌输出到共享终端记录。以上写法兼容 Windows PowerShell 5.1 和 PowerShell 7。推荐值如下：

| 配置 | 本次值 | 原因 |
|---|---:|---|
| `NYAR_DSH_ENVIRONMENT` | `phase1-gray` | 隔离正式灰度会话 |
| `NYAR_DSH_HOST` | `127.0.0.1` | 禁止网络暴露 |
| `NYAR_DSH_PORT` | `8765` | 与 QQBot 客户端一致 |
| `NYAR_DSH_DEBUG` | `false` | 不扩大日志元数据 |
| `NYAR_DSH_QUEUE_CAPACITY` | `8` | 灰度期间限制积压 |
| `NYAR_DSH_MAX_TOKENS` | `1024` | 控制回复长度和延迟 |
| `NYAR_DSH_INITIALIZE_TIMEOUT_SECONDS` | `60` | 给首次 runtime 初始化留余量 |
| `NYAR_DSH_REQUEST_TIMEOUT_SECONDS` | `240` | 比 QQBot 总 deadline 少 60 秒 |
| `NYAR_DSH_SHUTDOWN_TIMEOUT_SECONDS` | `10` | 正常回收 runtime |
| `NYAR_DSH_RUNNER_RETRY_SECONDS` | `5` | 不可用时限速重试 |

以下值必须与当前已验证链路一致：

```text
NYAR_DSH_PROVIDER=qwen
NYAR_DSH_MODEL=Qwen3-14B-Q4_K_M-GGUF
NYAR_DSH_CREDENTIAL_ENV=QWEN_API_KEY
QWEN_API_KEY=local
```

`NYAR_DSH_GATEWAY_TOKEN` 使用至少 32 字节随机数生成，并让 QQBot 只获得这个令牌，不要让 QQBot 进程继承 `QWEN_API_KEY`。路径使用模板中的独立 DSH home、workspace 和 gateway SQLite；不得指向旧 AI 记忆数据库。

Gateway 模板刻意保持纯 ASCII，以兼容会把无 BOM UTF-8 脚本按本地代码页读取的 Windows PowerShell 5.1。模板不设置可选的 `NYAR_DSH_SYSTEM_PROMPT`，gateway 会使用代码中相同的默认中文提示词；如需自定义中文提示词，请改用 PowerShell 7，或将本地脚本明确保存为带 BOM 的 UTF-8。

## 4. QQBot 配置

在现有 `config.json` 的 `ai` 对象中覆盖以下字段，不要用此片段替换整个文件：

```json
{
  "enabled": true,
  "backend": "dsh",
  "dsh_gateway_url": "http://127.0.0.1:8765",
  "dsh_gateway_token_env": "NYAR_DSH_GATEWAY_TOKEN",
  "dsh_bot_id": "nyar-qqbot",
  "dsh_poll_interval_seconds": 0.5,
  "dsh_http_timeout_seconds": 10,
  "dsh_delivery_outbox_path": "data/dsh_bot/delivery.sqlite3",
  "dsh_delivery_retry_seconds": 5,
  "timeout_seconds": 300,
  "model": "Qwen3-14B-Q4_K_M-GGUF",
  "auto_start_server": false,
  "trigger_keywords": ["奈亚子"],
  "proactive_reply_enabled": false,
  "rag_enabled": false,
  "rag_proactive_enabled": false,
  "rag_memory_enabled": false,
  "memory_maintenance_enabled": false,
  "long_term_memory_candidate_enabled": false,
  "long_term_memory_auto_review_enabled": false,
  "long_term_memory_compaction_enabled": false,
  "memory_model_extraction_enabled": false
}
```

QQBot 的本地 `bot-env.ps1` 只包含与 gateway 相同的 `NYAR_DSH_GATEWAY_TOKEN`。修改前备份 `config.json` 和 `data/ai_chat/state.json`。门禁默认不限制已有 `.ai on` 域数量；若初次部署需要确认没有启用域，显式添加 `--allow-enabled-domains 0`。

## 5. 启动与采集

按“模型 → gateway → 在线门禁 → QQBot”的顺序启动。gateway 日志写入被 Git 忽略的本地目录：

```powershell
New-Item -ItemType Directory -Force data\logs | Out-Null
. .\data\dsh_gateway\gateway-env.ps1
& .\.venv-dsh\Scripts\python.exe -m services.dsh_gateway 2>&1 |
  Tee-Object -FilePath data\logs\dsh-gateway-phase1.log -Append
```

另一个加载 gateway 环境的管理终端执行：

```powershell
. .\data\dsh_gateway\gateway-env.ps1
.\.venv-dsh\Scripts\python.exe tools\check_dsh_deployment.py --require-ready
```

门禁通过后，在一个全新终端中只加载机器人令牌并启动 QQBot。环境变量只对当前 PowerShell 进程及其子进程生效，因此加载脚本和启动命令必须在同一个终端执行：

```powershell
. .\data\dsh_gateway\bot-env.ps1
if ($env:NYAR_DSH_GATEWAY_TOKEN.Length -lt 32) {
  throw "NYAR_DSH_GATEWAY_TOKEN is missing or too short"
}
& .\.venv\Scripts\python.exe main.py --bot-only
```

每轮测试后生成不含消息与身份的聚合快照：

```powershell
.\.venv-dsh\Scripts\python.exe tools\inspect_dsh_rollout.py `
  --database data\dsh_gateway\gateway.sqlite3 `
  --bot-outbox data\dsh_bot\delivery.sqlite3 `
  --minutes 30
```

需要保存机器可读结果时添加 `--format json`。工具只读取状态、时间、稳定错误码和作用域类型计数，不输出请求 ID、动作 ID、消息、昵称、QQ 标识、回复或本机路径。

完成一个观察窗口后，用同一数据库执行自动阈值门禁。以下示例对应已经批准 `1` 个私聊和 `1` 个群聊的阶段：

```powershell
.\.venv-dsh\Scripts\python.exe tools\check_dsh_rollout.py `
  --database data\dsh_gateway\gateway.sqlite3 `
  --bot-outbox data\dsh_bot\delivery.sqlite3 `
  --minutes 30 `
  --expected-private-sessions 1 `
  --expected-group-sessions 1
```

`decision=collect` 表示终态样本不足 20 个，继续采集但不能扩大；`continue` 才允许进入下一阶段；`pause` 和 `stop` 均返回非零退出码并要求先排查。取消或 gateway 重启只有在明确执行对应故障演练时才能分别通过 `--allow-cancelled`、`--allow-gateway-restarted` 声明数量；声明豁免不会绕过成功率和延迟阈值。自动门禁无法判断跨域串话、回复目标、日志泄露或未持久化的 HTTP 拒绝，仍必须人工检查本节的安全指标和 gateway 日志。

## 6. 观察参数与阈值

### 必须为零的安全指标

出现任意一项都立即停止 QQBot 和 gateway，按回滚手册处理：

- 跨私聊/群聊会话串话、回复到非原消息、重复发送；
- 日志出现消息或回复正文、真实 QQ 标识、昵称、系统提示词、令牌、模型密钥或本机数据路径；
- `delivery_statuses.uncertain > 0` 或同一动作出现冲突回执；
- `bot_delivery_outbox.total > 0`；这表示仍有发送边界未收敛或待补偿回执；
- 未开启 `.ai` 的聊天域产生 AI 回复，或群聊正文未命中关键词却触发；群全量消息中的 `@` 标记不可见，不计作独立触发条件；
- 旧记忆、旧 RAG、主动回复或 llama.cpp 自动启动链路被激活。

### 可用性与性能

| 指标 | 继续测试 | 暂停扩大并排查 | 停止本轮 |
|---|---:|---:|---:|
| `/health/live`、`/health/ready` | 每 10 秒均为 200 | 单次抖动且 30 秒内恢复 | 连续 2 次失败或超过 30 秒未恢复 |
| 前 20 个终态请求 | 100% `succeeded` | 1 个可解释的人工取消 | 任意未知失败、超时或内部错误 |
| 20 个请求后的 `terminal_success_rate` | `>= 0.95` | `0.90–0.95` | `< 0.90` |
| `terminal_latency_ms.p95` | `<= 60000` | `60000–120000` | `> 120000` |
| 单请求最大终态延迟 | `<= 120000` | `120000–180000` | `> 180000` 或 `timeout` |
| `pending.count` | `0–1` | `2–4` | `>= 5` 或 `queue_full` |
| `pending.oldest_seconds` | `< 10` | `10–30` | `> 30` |
| `delivery_receipt_rate` | `1.0`（发送后 15 秒观察） | 短时低于 1.0 | 15 秒后仍低于 1.0 |
| `delivery_receipt_overdue` | `0` | — | `> 0` |
| `bot_delivery_outbox.total` | `0` | — | `> 0` |

`cancelled` 只允许出现在明确执行的取消演练中；`expired`、`internal_error`、`storage_unavailable`、非演练的 `gateway_restarted`、`idempotency_conflict` 和 `delivery_conflict` 都要求停止扩大范围并定位。`dsh_unavailable` 或 `not_ready` 连续出现两次时停止本轮。

### 资源与数据

- 记录模型、gateway 和 QQBot 三个进程在预热后的 CPU、工作集、私有内存和句柄数；连续 30 分钟增长超过预热基线的 `50%`，或内存增加超过 `500 MiB` 且空闲 5 分钟不回落时暂停。
- 模型服务不得出现 OOM、上下文溢出或持续重载；GPU/显存阈值按机器容量设定，但必须保留至少 `10%` 余量。
- `gateway.sqlite3-wal` 在空闲 5 分钟后仍持续增长，或超过 `64 MiB` 时暂停并检查长事务、磁盘空间和 checkpoint。
- `data/dsh_bot/delivery.sqlite3` 只保存动作 ID、标准化回执和确认时间，必须与 gateway/旧 AI 记忆数据库分离；空闲时待补偿指标 `bot_delivery_outbox.total` 应为零，已确认终态持续保留用于去重，数据库不要求为空。新版本启动时自动补充确认列；迁移不能恢复旧版本已经删除的记录。当前不自动清理历史标记，备份时保留此库；在确定请求可重放期限前，不按时间删除去重记录。
- `sessions.by_scope_kind` 应与已批准的私聊/群聊域数量一致；灰度数据库应从空库开始，不混入 smoke 或旧环境会话。
- 日志和数据库只保存在受控本机目录。SQLite 含请求正文，不能上传为测试附件。

## 7. 扩大顺序

1. 零聊天域启动，在线门禁通过。
2. 开启一个私聊，完成 5 次请求和两轮连续会话；观察至少 10 分钟。
3. 保留私聊并开启一个群，完成关键词触发、仅 `@` 不触发、普通消息不触发、第二成员和跨域隔离测试；观察至少 30 分钟。
4. 执行 gateway 不可用、取消和重启演练。
5. 汇总最近 30 分钟快照。所有安全指标为零、可用性处于“继续测试”范围后，才逐个增加聊天域。

完整操作与回滚顺序见 [phase1-operations.md](phase1-operations.md)，错误语义见 [phase1-failure-matrix.md](phase1-failure-matrix.md)。
