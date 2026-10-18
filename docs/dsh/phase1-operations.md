# DSH 一期部署、灰度与回滚

更新时间：2026-09-25

本文用于把已通过自动化测试的 DSH 链路接入真实 QQ 账号。整个过程保持 gateway 只监听本机回环地址，QQBot 与 gateway 使用独立 Python 环境，真实聊天域逐个开启。

本次测试的确定配置、流量上限、观察字段和量化阈值见 [phase1-release-config.md](phase1-release-config.md)。

## 1. 发布前准备

保留现有 QQBot 环境 `.venv`，为 gateway 创建独立环境：

```powershell
python -m venv .venv-dsh
.\.venv-dsh\Scripts\python.exe -m pip install --upgrade pip
.\.venv-dsh\Scripts\python.exe -m pip install -r requirements-dsh.txt
```

准备两个只保存在本机的 PowerShell 环境脚本，例如被 Git 忽略的 `data/dsh_gateway/gateway-env.ps1` 和 `data/dsh_gateway/bot-env.ps1`。两个进程必须获得同一个 gateway 令牌，但只有 gateway 可以获得模型凭据；不要把令牌、模型密钥或 QQ OpenID 写入文档、日志或提交。

gateway 环境：

```powershell
$env:NYAR_DSH_GATEWAY_TOKEN="<至少 32 字符的随机令牌>"
$env:NYAR_DSH_HOME="E:/path/to/isolated/dsh-home"
$env:NYAR_DSH_WORKSPACE="E:/path/to/isolated/dsh-workspace"
$env:NYAR_DSH_DATABASE_PATH="E:/path/to/isolated/dsh-data/gateway.sqlite3"
$env:NYAR_DSH_PROVIDER="qwen"
$env:NYAR_DSH_MODEL="<已验证的模型名>"
$env:NYAR_DSH_CREDENTIAL_ENV="QWEN_API_KEY"
$env:QWEN_API_KEY="<本机或在线模型凭据>"
$env:NYAR_DSH_ENVIRONMENT="phase1-gray"
$env:NYAR_DSH_DEBUG="false"
$env:NYAR_DSH_HOST="127.0.0.1"
$env:NYAR_DSH_PORT="8765"
```

QQBot 环境只设置同一个令牌，不复制 `QWEN_API_KEY` 或其他 gateway 配置：

```powershell
$env:NYAR_DSH_GATEWAY_TOKEN="<与 gateway 完全相同的随机令牌>"
```

`config.json` 的 `ai` 节点至少应满足：

```json
{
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
  "proactive_reply_enabled": false
}
```

这是配置片段，不能覆盖完整 `config.json`。旧 RAG 和记忆设置在 DSH 模式下会被代码强制隔离，但灰度配置仍应显式关闭主动回复，避免回滚到旧后端时意外恢复主动发言。

## 2. 离线门禁

在项目根目录运行：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv-dsh\Scripts\python.exe tools\check_dsh_profile.py
.\.venv-dsh\Scripts\python.exe tools\check_dsh_deployment.py
.\.venv-dsh\Scripts\python.exe tools\smoke_dsh_qqbot_client.py
.\.venv-dsh\Scripts\python.exe tools\smoke_dsh_gateway.py
```

长上下文边界使用单独的、按用户决定后置执行的模型探针。运行时先停止 gateway，确认目标模型端点可用，再执行：

```powershell
.\.venv-dsh\Scripts\python.exe tools\probe_dsh_context_window.py `
  --gateway-env data\dsh_gateway\gateway-env.ps1 `
  --case-turns 2,6,10 `
  --payload-chars 600
```

每个压力档位使用独立 DSH 会话，避免较短档位的回忆问题把首轮标记刷新到后续上下文。探针使用独立的 `data/dsh_context_probe_workspace`，只输出轮次、累计测试提示字符数、耗时和通过状态；不会输出随机标记、提示词、模型回复或凭据。三个档位全部通过才能把“连续最多 10 个用户轮次”从待验证限制改为已验证边界，不能根据本地模型结果推断另一个在线模型也通过。

部署门禁会检查：

- QQBot 已启用 `dsh` 且主动回复关闭；
- QQBot 和 gateway 的回环端口与令牌完全一致；
- gateway debug 默认关闭；
- gateway SQLite、Bot 投递 outbox 和旧 AI 记忆数据库两两分离；
- DSH home 与模型工作区相互独立；
- 默认不存在历史遗留的 `.ai on` 聊天域。

如果上线前已经明确核对了一个灰度聊天域，可使用 `--allow-enabled-domains 1` 要求数量恰好为一。该参数只放宽数量，不打印或匹配真实用户、群或消息 ID。发现未知历史域时，应先在对应聊天中执行 `.ai off`，不要删除旧聊天状态来绕过检查。

只有短时诊断允许 `NYAR_DSH_DEBUG=true`，此时门禁还要求显式增加 `--allow-debug`。完成诊断后立即恢复 `false`。

## 3. 启动顺序

1. 先启动本地模型或确认在线模型端点可用。
2. 在已加载 `gateway-env.ps1` 的 gateway 终端运行：

   ```powershell
   .\.venv-dsh\Scripts\python.exe -m services.dsh_gateway
   ```

3. 在另一个加载了 `gateway-env.ps1` 的管理终端执行在线门禁：

   ```powershell
   .\.venv-dsh\Scripts\python.exe tools\check_dsh_deployment.py --require-ready
   ```

4. `live` 与 `ready` 均通过后，在只加载 `bot-env.ps1` 的终端启动 QQBot：

   ```powershell
   . .\data\dsh_gateway\bot-env.ps1
   if ($env:NYAR_DSH_GATEWAY_TOKEN.Length -lt 32) {
     throw "NYAR_DSH_GATEWAY_TOKEN is missing or too short"
   }
   .\.venv\Scripts\python.exe main.py
   ```

   环境变量只对当前 PowerShell 进程及其子进程生效；不能在一个终端加载 `bot-env.ps1`，再到另一个终端启动 QQBot。

gateway 必须先启动、后停止；QQBot 必须后启动、先停止。不要把 Uvicorn worker 数量提高到 `1` 以上，也不要把监听地址改为 `0.0.0.0` 或局域网地址。

### 3.1 可选的统一监督预览

`tools/run_dsh_stack.py` 已提供一期后统一生命周期入口的首个可测试切片。它直接读取上述两个 PowerShell 环境文件中的字面量赋值，不执行脚本，因此无需先用点操作符加载环境：

```powershell
.\.venv\Scripts\python.exe tools\run_dsh_stack.py `
  --allow-enabled-domains 2
```

`--allow-enabled-domains` 必须填写已人工确认的实际 `.ai on` 域数。默认会自动寻找项目同级或项目内的 `.venv-dsh`；其他位置可用 `--gateway-python` 显式指定。

该入口会执行原有跨配置门禁，将模型凭据从 QQBot 子进程环境移除，等 gateway `ready` 后才启动 QQBot，并在退出时先停 QQBot、后停 gateway。启动前若目标端口已经被占用，监督器会直接拒绝启动；每次监督运行还会生成随机实例标识并核对 readiness 回包，防止把旧 gateway 或其他进程误认成本次子进程。停止 Bot 后会只读轮询 gateway SQLite 中 `queued/running` 的聚合数量，默认给在途请求 30 秒完成时间；可用 `--drain-timeout` 调整，超时后仍会按 gateway 既有取消/恢复语义停止。

gateway 异常退出时最多按退避策略重启 3 次，QQBot 不随之重启。Windows 子进程加入启用 `KILL_ON_JOB_CLOSE` 的 Job Object；即使监督器被强制终止，操作系统也会回收子进程，不留下孤儿 gateway。两个子进程日志分别写入 `data/logs/dsh-gateway-supervised.log` 和 `data/logs/qqbot-supervised.log`。

当前该入口仍是预览功能，不取代本节上方的正式手工启动基线。llama.cpp 已从 `main.py` 生命周期解耦；在后置的真实环境回归完成前，不将统一监督器作为正式上线唯一入口。

## 4. 真实 QQ 灰度

每一步使用新生成、没有个人信息的测试编号，只记录是否通过，不把真实 OpenID、群号或消息正文复制到工单和日志。

### 私聊阶段

1. 只在一个测试私聊中执行 `.ai on`，再用 `.ai status` 确认当前域开启。
2. 发送第一轮测试编号，确认回复引用原消息且不包含 `<think>`。
3. 发送第二轮要求复述该编号，确认同一私聊会话连续。
4. 执行 `.ai reset` 后再询问旧编号，确认当前私聊上下文已轮换，且不影响已开启的其他域。
5. 在另一个未开启的私聊发送普通文本，确认没有 AI 回复。
6. 执行 `.ai off`，确认之后的普通文本不再进入 gateway。

### 群聊阶段

1. 只在一个测试群执行 `.ai on`。
2. 使用配置的关键词触发，确认只回复原消息。
3. 使用 `@机器人` 但正文不含关键词，确认不触发；群全量消息事件中的 `@` 标记不可供程序判断。
4. 发送既不 `@` 也不含关键词的文本，确认同样不触发。
5. 用与私聊不同的测试编号询问历史，确认群聊看不到私聊会话；反向检查私聊也看不到群聊会话。
6. 由第二个群成员使用关键词触发一次，确认回复仍属于该群会话且不会改变投递目标。

### 故障演练

1. 先停止 gateway，再触发一次 AI，确认 QQBot 只返回安全的暂不可用提示。
2. 重启 gateway 并等待 `--require-ready` 通过，确认骰点和其他非 AI 命令始终可用。
3. 在模型生成期间取消或停止 QQBot，重启后核对请求状态；`uncertain` 与 `gateway_restarted` 不得盲目重发。
4. 若 Bot 在 QQ 发送边界内中断，重启后确认动作仅产生 `uncertain / bot_restarted` 回执，且不重复发送 QQ。
5. 回执确认后保留 Bot 投递库；`bot_delivery_outbox.total=0` 表示无待补偿记录，数据库仍有历史终态用于跨重启去重。不要清空投递库来让观察指标归零。
5. 确认日志只包含内部请求/动作 ID、作用域类型、状态、耗时和稳定错误码。

私聊、群聊和故障演练全部通过，并稳定观察至少 30 分钟后，才可逐个聊天域扩大 `.ai on` 范围。每次扩大后重新运行在线门禁，并把 `--allow-enabled-domains` 设置为已经人工确认的准确数量。

扩大前还必须运行只读阈值门禁，并把期望会话数改为当前已经批准的准确数量：

```powershell
.\.venv-dsh\Scripts\python.exe tools\check_dsh_rollout.py `
  --database data\dsh_gateway\gateway.sqlite3 `
  --bot-outbox data\dsh_bot\delivery.sqlite3 `
  --minutes 30 `
  --expected-private-sessions 1 `
  --expected-group-sessions 1
```

只有 `decision=continue` 返回成功退出码；`collect` 表示样本不足，`pause` 或 `stop` 表示命中观察阈值。该结果不能替代跨域隔离、回复目标和日志白名单的人工验收。

## 5. 验收标准

- gateway 始终只绑定 loopback，access log 关闭，常规运行 `debug=false`；
- 真实 QQ 回复目标固定为原消息，没有重复发送、跨域会话或推理标签泄漏；
- 私聊与群聊各完成至少两轮连续对话，未启用域和无触发群消息保持静默；
- gateway 不可用时，骰点、角色卡等非 AI 功能不受影响；
- 重启后排队任务继续，执行中任务以 `gateway_restarted` 安全失败；
- Bot 重启不会重复发送已进入投递边界的动作，观察窗口结束时 `bot_delivery_outbox.total=0`；
- 未出现旧 Runtime、旧记忆维护、旧 RAG、主动回复或 llama.cpp 自动启动副作用。

## 6. 回滚

发布前记录已验证的提交号，并在 gateway 停止时备份 `NYAR_DSH_DATABASE_PATH` 指向的 SQLite 文件以及现有 `config.json`、聊天开关状态。不要在 gateway 运行时只复制主数据库文件，因为 WAL 中可能仍有未合并事务。

触发以下任一条件应立即回滚：跨聊天域串话、回复目标错误或重复发送；凭据、正文、真实身份或本机路径进入日志；非 AI 功能受影响；gateway 无法稳定恢复就绪；资源占用持续超出机器承受范围。

回滚顺序：

1. 在所有灰度聊天域执行 `.ai off`，随后停止 QQBot。
2. 等待当前请求结束或取消，再正常停止 gateway。
3. 将 `config.json` 恢复为已验证的旧后端或设置 `ai.enabled=false`；不要让旧后端读取 gateway SQLite。
4. 启动已知正常的上一版本 QQBot，先验证 `.help`、骰点和角色卡。
5. 仅当回滚版本无法识别新 gateway schema 时，在 gateway 停止状态下恢复发布前的 gateway 数据库备份。不要把它恢复到 AI 记忆数据库路径。
6. 保留脱敏后的错误码、时间和内部请求 ID用于复盘；删除任何临时导出的真实聊天正文。

回滚后 gateway 可保持停止。重新灰度前必须从离线门禁重新开始，并针对失败项补充自动化回归。
