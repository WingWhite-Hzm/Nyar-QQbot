# DSH 一期部署、灰度与回滚

> 轻量版提示：本页描述旧 `v2.1.0`/历史实验，所述 AI/DSH 工具已从本分支移除；不要在轻量版执行旧启动步骤。需要维护旧系统时使用稳定标签。

> 适用范围（2026-10-29）：本页供现有 V2.1.0 的 DSH 部署、维护或协议核对使用；其中验证记录以各自日期为准。当前开发转向[骰娘核心轻量化](../releases/v2-stable-plan.md)，不据此启动新的 DSH 扩展任务。最新状态见[当前进度](../releases/current-progress.md)。

更新时间：2026-10-21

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

### 1.1 会话恢复版本与模型路由迁移

当前固定 SDK/wheel 为 `0.2.1rc2`；不能只改代码、继续使用旧 `0.1.5rc1` 环境。升级前先停止流量、等待 `queued/running=0`，停止网关并备份其 SQLite 与独立 DSH home。保留原 home、工作区、environment、bot_id 和分域 generation，才能延续原 ID；不要通过每轮随机 ID 或 `.ai reset` 绕过恢复错误。

当前 Windows wheel 在现有工作区测试中触发过 `koffi.node` 加载错误。已验证的替代入口是桌面版 `0.2.1-rc.2` 附带的官方 `dsh.cmd`，通过 SDK 的公开 `dsh_bin` 选项启动，不打开图形窗口。只在 gateway 环境中按实际安装位置设置：

```powershell
$env:NYAR_DSH_BIN = "E:/Program Files/DeepSeek Harness/resources/runtime/cli/bin/dsh.cmd"
```

不设置此变量时仍使用 wheel 运行时。`check_dsh_profile.py` 会核对 SDK、wheel、指定 CLI 的版本和安全覆盖层；桌面应用升级后必须重新通过门禁。始终使用 Bot 专属 `NYAR_DSH_HOME`，不要改成桌面用户的 `.dsh`。

新版模型路由放在 `<NYAR_DSH_HOME>/profiles/sdk/cordis.patch.yml`。旧 `settings.yaml` 应保留为迁移参考，不能假定新版继续直接读取它。把 `llm-pi-ai` 节点的值移到该插件的 `config` 中，合并已有 patch，不能覆盖其他配置。例如本地 Qwen：

```yaml
- id: llm-pi-ai
  config:
    providers:
      qwen:
        displayName: Local Qwen
        api: openai-completions
        baseURL: http://127.0.0.1:8080/v1
        apiKeyEnv: QWEN_API_KEY
        models:
          - id: Qwen3-14B-Q4_K_M-GGUF
            name: Qwen3-14B
            contextWindow: 40960
```

凭据继续由环境变量注入。官方接口说明见 [Python SDK 的会话恢复与运行入口](https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/README.md)。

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

先加载 gateway 环境脚本，使检查和冒烟使用与实际网关相同的 `NYAR_DSH_BIN`。模型端点可用时，额外运行：

```powershell
. .\data\dsh_gateway\gateway-env.ps1
.\.venv-dsh\Scripts\python.exe tools\smoke_dsh_session_recovery.py
```

该检查复制模型设置与 SDK Profile override 到临时目录，并重新执行安全门禁；不复制真实会话，不连接 QQ，不修改正式网关数据库。它为一个私聊和两个群聊建立不同 ID，交错完成 12 次应答，并在网关/DSH 子进程重建后核对 ID 与测试记忆。输出不包含标记、正文或身份。

网关日志新增 `dsh_session_opened mode=created/resumed`，同一运行时内复用句柄不会反复打印创建事件；`dsh_session_open_failed reason=resume_failed` 表示恢复失败，需检查运行入口和数据兼容性，不能自动改用新 ID。`dsh_runner_request_failed reason=max-tokens` 则表示生成长度限制，不等同于会话冲突。会话打开/恢复不发送提示词，恢复成功后只提交当前消息一次。只有显式 `.ai reset` 才切换该域的 generation。

`/health/ready` 确认网关与 SDK 初始化就绪，不是模型端点的实时健康检查。本地部署还需单独确认 llama.cpp 可用；主进程和网关不会代为启动模型。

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
- 聊天域开关状态可读；默认只汇总已有 `.ai on` 域数量，不以数量阻止启动。

如需核对灰度范围，可显式使用 `--allow-enabled-domains 1` 要求数量恰好为一，或 `--allow-enabled-domains 0` 要求没有启用域；省略参数时不限制数量。该参数不打印或匹配真实用户、群或消息 ID，也不改变任何域的开关。聊天范围仍通过各域的 `.ai on/off` 管理。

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
   .\.venv\Scripts\python.exe main.py --bot-only
   ```

   环境变量只对当前 PowerShell 进程及其子进程生效；不能在一个终端加载 `bot-env.ps1`，再到另一个终端启动 QQBot。

gateway 必须先启动、后停止；QQBot 必须后启动、先停止。不要把 Uvicorn worker 数量提高到 `1` 以上，也不要把监听地址改为 `0.0.0.0` 或局域网地址。

### 3.1 统一启动入口

`main.py` 在 `ai.enabled=true` 且 `ai.backend=dsh` 时自动进入统一监督模式，复用 `tools/run_dsh_stack.py` 的生命周期实现。它直接读取上述两个 PowerShell 环境文件中的字面量赋值，不执行脚本，因此无需先用点操作符加载环境。当前本地测试完整启动命令为：

```powershell
Set-Location E:\coding\python\Nyar-QQbot
.\.venv\Scripts\python.exe main.py --local-model "E:\Model\Qwen3-14B-Q4_K_M-GGUF\Qwen3-14B-Q4_K_M.gguf"
```

普通启动无需填写 `--allow-enabled-domains`。只有需要核对启用域数量时才传入该参数；若已有 IDE 运行参数包含它，删除该参数及其数字即可恢复不限数量。先在相同命令末尾加 `--check-only`，可完成配置、模型路径、版本及安全 Profile 检查，不启动模型、网关或 QQBot，也不发送模型请求。该检查不证明线上模型/QQ 网络可用。

启动顺序：读取并检查两个环境文件 → 部署门禁及 DSH 版本/Profile 检查 → 可选本地模型启动并等待 `/v1/models` 可用 → 网关启动/复用并等待 ready → Bot 子进程。`--local-model` 仅在本次运行中覆盖陈旧的 `ai.model_path`，不修改 `config.json`；其他本地 server 参数来自 `ai` 配置。应保证 `ai.base_url` 与 DSH `llm-pi-ai` 路由指向同一个本地服务。已有可用模型服务仅复用，不重新加载或关闭。

使用线上 API 或独立模型服务时，不传 `--local-model`。此时不会探测、启动或停止 llama.cpp；保持既有 DSH provider 路由与凭据配置即可。`ai.auto_start_server` 不会隐式启用本地模型。

默认优先使用项目内 `.venv-dsh`，其次项目同级环境；其他位置可用 `--gateway-python` 显式指定。Bot 使用当前启动 `main.py` 的 Python，故应从 `.venv` 启动，不从 `.venv-dsh` 启动。`--config` 和 `--account` 会传递到 Bot 子进程；相对数据路径固定以项目根目录解析，IDE 不需要继承另一终端的环境变量。PyCharm 使用 `.venv` 解释器、`main.py` 脚本，并填入上述参数。

默认允许复用现有 gateway，但必须同时通过 readiness 与受保护 GET 接口的鉴权检查；检查不创建请求或会话。复用的外部网关不受监督器重启/关闭管理。如果希望严格由本次拥有 gateway，可加 `--no-reuse-gateway`，端口占用即失败。不要为了接管而直接杀死有在途请求的服务。新建网关仍使用随机实例标识校验 readiness。

Ctrl+C 或 Bot 退出后，先停止 Bot，再给本次拥有的网关默认 30 秒排空在途请求，最后关闭网关和本次启动的本地模型。可用 `--drain-timeout` 调整排空宽限期。外部模型和外部网关保持运行。owned gateway 异常退出时最多退避重启 3 次，Bot 不随之重启。

Windows 下网关及 Bot 子进程加入 `KILL_ON_JOB_CLOSE` Job Object；强制终止监督器也会回收这两个子进程。本地模型使用独立管理器，正常退出或启动中断会清理，但不保证强杀监督器时回收，建议使用 Ctrl+C。日志分别为 `data/logs/dsh-gateway-supervised.log`、`data/logs/qqbot-supervised.log` 和配置中的模型日志；复用外部服务时仍查看其原有日志。

本次新增统一入口的真实 QQ 启停验证仍由用户执行；上一轮会话修复已由用户确认成功，不代表本次启动整合已完成真实验收。需要回退到分离流程时使用本节上方的 `main.py --bot-only`。旧 `tools/run_dsh_stack.py` 仍保留，默认拒绝复用，需显式 `--reuse-gateway`。

### 3.2 预检通过但 QQBot 随即退出

`DSH stack preflight: OK` 表示本地配置、运行时和 Profile 检查通过，不代表已登录 QQ。2026-10-22 实际日志显示网关正常就绪，QQBot 在 `GET /users/@me` 登录时被平台以 HTTP 401 拒绝：`接口访问源IP不在白名单`（`11298 / 40023002`），随后监督器按退出顺序回收本次网关。

此错误需在 QQ 开放平台对应机器人的 IP 白名单中加入运行机器实际出口公网 IP。使用代理或 VPN 时应核对 QQ 请求实际使用的出口；修改平台配置后再启动 `main.py`。本地 `.ai on/off` 域数量与该平台 IP 白名单无关。

监督器现在在 QQBot 非零退出时向主控制台输出退出码、固定错误分类、处理提示和日志位置。诊断仅读取本次运行追加的有限日志，历史错误不会误报为本次原因，原始日志正文不会转印到控制台。两个 Python 子进程强制使用 UTF-8、无缓冲输出，避免 IDE/Windows 编码使中文日志乱码。未知失败仍需查看 `data/logs/qqbot-supervised.log`。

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

私聊、群聊和故障演练全部通过，并稳定观察至少 30 分钟后，可逐个聊天域扩大 `.ai on` 范围。每次扩大后重新运行在线门禁；如需核对数量，可把 `--allow-enabled-domains` 设置为预期的准确数量。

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
