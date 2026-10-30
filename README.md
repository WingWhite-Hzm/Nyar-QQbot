# Nyar-QQbot 使用指南

> 路线更新（2026-10-29）：本项目将长期保留为无需 AI 的轻量骰娘；V3 的 DSH + 海豹 Skill 在独立 Dice-Skill 项目推进。轻量化尚未实施，下文仍说明现有 V2 的功能和配置，AI/DSH 说明供现有部署维护使用。开始开发前先读[当前进度](docs/releases/current-progress.md)与[轻量化路线](docs/releases/v2-stable-plan.md)；完整分类见[文档索引](docs/README.md)。

Nyar-QQbot 是一个基于 QQ 官方机器人接口的 TRPG/骰点机器人，提供骰点、角色卡、检定、昵称、跑团辅助，以及可选的 AI 对话、分层记忆和本地文件 RAG。

本文件面向使用者。模块结构、数据边界和检索实现见 [TECHNICAL.md](TECHNICAL.md)。完整配置项以 [config.example.json](config.example.json) 为准。

> 默认配置优先保证安全：AI、文件 RAG 和记忆向量检索均不会自动启用。请先完成基础机器人验证，再逐项开启。

## 1. 环境要求

- Windows x86-64
- CPython 3.13
- 一个可用的 QQ 官方机器人账号及凭据
- 可选：`llama.cpp` 服务与 GGUF 模型，或兼容 OpenAI API 的云端模型

## 2. 快速开始

在 PowerShell 中进入项目目录，然后创建环境并安装基础依赖：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

复制配置模板：

```powershell
Copy-Item account.example.json account.json
Copy-Item config.example.json config.json
```

编辑两个文件：

- `account.json`：填写 QQ 机器人 `appid` 和 `secret`。
- `config.json`：至少填写 `admin_openid`；其他功能可保持默认。

`account.json` 和 `config.json` 包含本机凭据或环境配置，不应提交到 Git。

启动机器人：

```powershell
.\.venv\Scripts\python.exe main.py
```

启动成功后，先在私聊中发送 `.help`。若要在群聊中接收不带 `@` 的完整消息，还需要在 QQ 开放平台为机器人开通相应事件权限；可用以下消息验证：

```text
.r 1d1
```

如果机器人只响应被提及的消息，请先尝试：

```text
@机器人 .r 1d1
```

## 3. 常用命令

### 骰点与检定

| 命令 | 用途 | 示例 |
| --- | --- | --- |
| `.r [表达式] [原因]` | 普通骰点；省略表达式时默认为 `d100` | `.r 1d100 侦查` |
| `.r <次数>#<表达式>` | 重复骰点 | `.r 3#d100` |
| `.r b<数量>` / `.r p<数量>` | CoC 奖励骰/惩罚骰 | `.r b2` |
| `.rh <表达式>` | 暗骰；群内只显示提示，结果私聊掷骰者 | `.rh d100` |
| `.rd [角色名] <属性或表达式>` | 角色卡属性检定 | `.rd 侦查`、`.rd 调查员 侦查+1d6` |
| `.sc [角色名] <成功损失>/<失败损失>` | 理智检定 | `.sc 调查员 0/1d6` |
| `.rc <数值A> <数值B> [闪避\|反击]` | 双方 D100 对抗检定 | `.rc 60#1+10 50#-1 闪避` |

骰点表达式支持常用的 `+`、`-`、`*`、括号和 `NdM`。普通表达式不支持除法；`.sc` 中的 `/` 是成功/失败损失分隔符。

群聊中，`.rd @all <属性>` 和 `.sc @all <成功损失>/<失败损失>` 可对当前群内可访问的角色卡批量检定。

### 角色卡与个人功能

| 命令 | 用途 | 示例 |
| --- | --- | --- |
| `.st <角色名>-<属性和值...>` | 导入或更新角色卡 | `.st 调查员-力量40str40敏捷50dex50` |
| `.st <属性和值...>` | 更新当前角色卡 | `.st 力量40敏捷50` |
| `.st list` | 查看角色卡列表 | `.st list` |
| `.st show <角色名\|序号\|card_id\|@all> [属性]` | 查看角色卡 | `.st show 调查员 侦查` |
| `.st del <目标...>` | 删除指定角色卡 | `.st del 2 调查员` |
| `.st clr` | 清空当前范围内自己的角色卡 | `.st clr` |
| `.add [角色名] <属性> <变化值>` | 修改属性 | `.add 调查员 hp -1` |
| `.nn <昵称>` | 设置昵称 | `.nn 奈亚` |
| `.jrrp` | 今日人品 | `.jrrp` |
| `.pic` | 随机图片 | `.pic` |
| `.replay [on\|off\|status]` | 控制当前聊天域的消息复读 | `.replay status` |
| `.help [命令]` | 查看帮助 | `.help rd` |

角色卡带有所有者和创建范围：群卡可在原群查看，卡主也可在私聊中按名称或 ID 查看；其他人不能在私聊中查看该卡，私聊卡也不会向群聊公开。角色卡属于业务数据，不会写入 AI 记忆；群聊内容也不会默认写入该用户的私聊 AI 记忆。

### 管理员命令

管理员身份由 `config.json` 中的 `admin_openid` 判断：

```text
.admin send group <群OpenID> <消息>
.admin send private <用户OpenID或昵称> <消息>
.admin broadcast group <消息>
.admin broadcast private <消息>
```

广播会产生外部消息，请先在测试环境确认接收范围。

## 4. 自定义回复与帮助

如需修改回复文案和帮助内容，可复制模板：

```powershell
Copy-Item reply_templates.example.json reply_templates.json
Copy-Item help_topics.example.json help_topics.json
```

- `reply_templates.json`：命令成功、失败、提示等回复模板。
- `help_topics.json`：`.help` 的分类和命令说明。

占位符名称必须与示例保持一致。修改后重启机器人；若加载失败，先检查 JSON 语法。

## 5. 使用 AI 对话

AI 有两层开关：`config.json` 中的全局 `ai.enabled`，以及每个聊天域中的 `.ai on`。私聊中的非命令消息可直接进入 AI。启用群全量消息事件后，事件内容不提供可供程序判断的机器人 `@` 标记，因此群聊正文必须命中配置的触发词；仅 `@机器人` 而正文没有触发词时不会进入 AI。

### 5.1 本地 llama.cpp

项目通过 OpenAI 兼容的 `/v1/chat/completions` 接口访问模型。复制完整配置后，至少检查以下字段：

```json
{
  "ai": {
    "enabled": true,
    "backend": "llama_cpp",
    "base_url": "http://127.0.0.1:8080/v1",
    "model": "qwen3-8b-q4_k_m",
    "auto_start_server": false,
    "server_path": "llama.cpp/llama-server.exe",
    "model_path": "E:/Model/Qwen3-8B-GGUF/Qwen3-8B-Q4_K_M.gguf"
  }
}
```

这是配置片段，不要用它覆盖完整的 `config.json`。`main.py` 默认不管理 llama-server；`auto_start_server` 仅保留一个迁移周期，默认为 `false`，在 `main.py` 中设为 `true` 也不生效。DSH 模式可通过显式 `--local-model` 选项管理本地模型，见下节；线上 API 不需要此选项。

需要由项目管理本地 llama-server 时，使用显式的开发/离线入口：

```powershell
.\.venv\Scripts\python.exe tools\run_with_local_llama.py
```

该入口只接受已启用的 `llama_cpp` 后端，会先复用可访问的现有服务，否则启动配置的本地进程，并在 QQBot 退出时只停止它自己创建的进程。

单独测试模型链路：

```powershell
python tools\test_llama_chat.py --start-server "用一句中文介绍你自己。"
```

### 5.2 云端兼容 API

将后端改为 `api`，并优先用环境变量保存密钥：

```json
{
  "ai": {
    "enabled": true,
    "backend": "api",
    "base_url": "https://api.example.com/v1",
    "model": "provider-model-name",
    "api_key_env": "NYAR_MODEL_API_KEY",
    "check_models": false
  }
}
```

```powershell
$env:NYAR_MODEL_API_KEY="your_api_key"
python tools\test_llama_chat.py --backend api --base-url "https://api.example.com/v1" --model "provider-model-name" --api-key-env NYAR_MODEL_API_KEY --skip-model-check "用一句中文介绍你自己。"
```

不同服务商对模型名、鉴权和 `/models` 接口的支持不同。如果聊天接口可用但启动检查失败，可将 `check_models` 设为 `false`。

最后在需要使用 AI 的私聊或群聊中发送：

```text
.ai on
```

使用 `.ai status` 查看当前聊天域状态，使用 `.ai off` 关闭。DSH 后端下可用 `.ai reset` 仅重置当前私聊或当前群的模型上下文，不影响其他聊天域。

### 5.3 DSH 独立网关

DSH 后端通过只监听本机回环地址的独立 gateway 接入，不复用旧 AI Runtime、记忆、RAG 或主动回复任务。QQBot 与 gateway 应使用不同虚拟环境，凭据只通过环境变量传递。

首次接入或扩大真实聊天范围前，必须按 [DSH 一期正式上线测试配置](docs/dsh/phase1-release-config.md) 和 [部署、灰度与回滚手册](docs/dsh/phase1-operations.md) 完成 Profile 校验、部署门禁、私聊/群聊隔离验证和回滚准备。接口与数据边界见 [DSH 一期接口契约](docs/dsh/phase1-contract.md)。

DSH 模式现在通过 `main.py` 统一启动。现有环境文件和 `.venv-dsh` 准备好后，无需手动加载 PowerShell 环境脚本：

```powershell
.\.venv\Scripts\python.exe main.py
```

启动默认不限制已开启 `.ai on` 的聊天域数量，各域仍由自己的 `.ai on/off` 开关控制。需要部署核对时可显式添加 `--allow-enabled-domains N`，要求启用域数量恰好为 N（包括 `0`）。若希望同时启动当前本地模型，使用：

```powershell
.\.venv\Scripts\python.exe main.py --local-model "E:\Model\Qwen3-14B-Q4_K_M-GGUF\Qwen3-14B-Q4_K_M.gguf"
```

入口安全读取 `data/dsh_gateway/gateway-env.ps1` 和 `bot-env.ps1`，用独立 `.venv-dsh` 校验 DSH 版本与安全 Profile，再等 gateway ready 后启动 Bot。已有 gateway 通过就绪和鉴权检查后复用；不就绪或鉴权失败时拒绝启动 Bot。只关闭本次拥有的服务，保留外部启动的模型/网关。模型凭据不会进入 Bot 子进程，不修改 `config.json` 或会话数据。

加 `--check-only` 可只检查不启动。手动分离启动时使用 `main.py --bot-only`（仍需手动加载 `bot-env.ps1`）。监督模式日志见 `data/logs/qqbot-supervised.log` 与 `data/logs/dsh-gateway-supervised.log`。详细退出行为和限制见部署手册“统一启动入口”。

### 5.4 DSH 二期消息窗口

支持按聊天域定时合并回复：普通消息进入待回复窗口，到期统一生成一条回复；空窗口保持静默，关键词仍即时触发。每次回复或检查后刷新计时。新功能默认关闭，以 `window_reply_enabled` 和 `window_reply_scope_keys` 显式启用，并继续受 `.ai on/off` 控制。

配置、恢复语义和验收步骤见 [二期消息窗口说明](docs/dsh/phase2-message-windows.md)。诊断入口为 `python tools/inspect_reply_windows.py`。旧 `proactive_reply_enabled` 在 DSH 部署中仍应关闭。

在目标群聊或私聊使用 `.ai status` 查看实际配置的回复模式：窗口已开启时会显示检查间隔；窗口未开启或当前聊天未加入名单时会明确提示。仅有 AI 开关开启或私聊收到答复，不代表周期模式已启用。修改本地配置后需重启服务才能生效。

## 6. 启用本地文件 RAG 与记忆向量检索

RAG 是可选功能。建议按“依赖检查 → 本地搜索 → 影子模式 → 显式调用 → 自动检索”的顺序开启。

### 6.1 安装并验证可选依赖

```powershell
python -m pip install -r requirements-rag.txt
python tools\check_rag_compatibility.py
```

当前锁定的可选组件见 [requirements-rag.txt](requirements-rag.txt)。默认嵌入模型为 `BAAI/bge-small-zh-v1.5`；首次准备模型缓存时可能需要联网，运行时可保持 `local_files_only=true`。

### 6.2 注册并同步本地文件夹

每个知识库必须绑定一个明确范围。以下示例把文件夹只授权给一个群：

```powershell
python tools\manage_rag.py source-add --kb-id coc-rules --root E:\Knowledge\COC --scope group:GROUP_OPENID
python tools\manage_rag.py sync --kb-id coc-rules
python tools\manage_rag.py documents --kb-id coc-rules
python tools\manage_rag.py search --query "追逐规则" --scope group:GROUP_OPENID --kb-id coc-rules
```

默认支持 `.txt`、`.md` 和带文本层的 `.pdf`。扫描版 PDF 不包含 OCR 文本，需要先在项目外完成 OCR。知识库不会越过注册根目录读取文件，也不会把本机绝对路径注入模型提示词。

其他管理命令：

```powershell
python tools\manage_rag.py source-list
python tools\manage_rag.py source-status --kb-id coc-rules --enabled false
python tools\manage_rag.py index-status
```

### 6.3 开启检索

先在 `config.json` 的 `ai` 节点中调整以下字段：

```json
{
  "rag_enabled": true,
  "rag_activation_mode": "shadow",
  "rag_retrieval_mode": "hybrid",
  "rag_prompt_entries": 4,
  "rag_prompt_chars": 2000,
  "rag_memory_enabled": false
}
```

这仍是配置片段。模式含义：

| 模式 | 行为 |
| --- | --- |
| `off` | 不检索 |
| `shadow` | 执行检索并记录诊断信息，但不把结果注入回答 |
| `explicit` | 仅 `.rag <问题>` 使用文件检索 |
| `auto` | 普通 AI 对话也可自动检索 |

混合检索启用后，重建索引：

```powershell
python tools\manage_rag.py index-rebuild
```

确认影子日志与检索结果正常后，将模式改为 `explicit`，然后在已开启 AI 的聊天中使用：

```text
.rag 追逐规则中速度相同怎么办？
```

若使用云端 API，文件内容默认不会外发。只有明确接受数据外发后，才将 `rag_allow_external_api` 设为 `true`。主动消息中的 RAG 还受独立的 `rag_proactive_enabled` 控制。

### 6.4 开启记忆向量检索

先确认分层记忆和范围隔离工作正常，再设置：

```json
{
  "rag_enabled": true,
  "rag_retrieval_mode": "hybrid",
  "rag_memory_enabled": true,
  "long_term_memory_prompt_chars": 2000
}
```

同步已审核的正式记忆并检查索引：

```powershell
python tools\manage_rag.py memory-sync
python tools\manage_rag.py index-status
```

候选记忆不会因为模型输出而直接进入长期记忆；正式写入仍由程序的审核和维护流程控制。

### 6.5 评估检索质量

```powershell
python tools\evaluate_rag.py
python tools\evaluate_rag.py --format json
python tools\evaluate_rag.py --skip-performance
```

## 7. 查看与维护 AI 记忆

常用只读命令：

```powershell
python tools\inspect_ai_memory.py overview
python tools\inspect_ai_memory.py scopes
python tools\inspect_ai_memory.py candidates
python tools\inspect_ai_memory.py conflicts
python tools\inspect_ai_memory.py --format json overview
```

导出与恢复：

```powershell
python tools\inspect_ai_memory.py export --output data\backups\ai-memory.json
python tools\inspect_ai_memory.py restore --input data\backups\ai-memory.json
python tools\inspect_ai_memory.py restore --input data\backups\ai-memory.json --yes
```

不带 `--yes` 的恢复命令只做预览；确认后才执行下一行的正式恢复。

审核、压缩和候选晋升命令会修改记忆。先使用对应的 `*-preview`，确认范围与数量后再执行 `*-apply` 或 `candidate-promote`。

也可以启动仅监听本机回环地址的管理页面：

```powershell
python tools\serve_ai_memory.py
```

默认地址为 `http://127.0.0.1:8765`。不要将该页面直接暴露到公网。

如果准备长期运行，建议把感官、短期和长期记忆后端迁移到 SQLite：

```powershell
python tools\validate_sqlite_memory_switch.py
python tools\migrate_ai_memory_to_sqlite.py
python tools\validate_sqlite_memory_switch.py --database data\ai_memory\memory.sqlite3 --use-existing-database
```

迁移前请保留导出或备份，并按 [config.example.json](config.example.json) 调整 `rolling_memory_backend` 和 `long_term_memory_backend`。

## 8. 测试

运行完整测试：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

修改配置、记忆范围、RAG 或提示词组装逻辑后，至少重新运行范围隔离与检索评估。

## 9. 常见问题

- **机器人完全不响应**：检查 `account.json`、QQ 开放平台事件权限、网络和启动日志。
- **群聊只响应 `@`**：确认是否已开通群完整消息事件；先用 `@机器人 .help` 排除命令问题。
- **AI 不响应**：同时确认 `ai.enabled=true`、当前聊天已执行 `.ai on`，以及模型接口测试通过。
- **`.rag` 提示未启用**：检查 `rag_enabled`、`rag_prompt_chars` 和 `rag_activation_mode`，并确认知识库已同步且范围匹配。
- **混合检索不可用**：重新运行兼容性检查和 `index-rebuild`；系统可回退到词法检索，但应查看日志定位嵌入模型或 `sqlite-vec` 问题。
- **PDF 搜不到内容**：确认 PDF 有可提取文本层；扫描图片需要 OCR。
- **随机图片为空**：检查图片目录配置及文件格式。

## 10. 数据与安全边界

- 角色卡、属性、昵称和每日人品属于结构化业务数据，不写入 AI 长期记忆。
- 群聊记忆、群内用户记忆和私聊用户记忆按范围隔离；检索前后都会校验允许范围。
- 本地文件只从显式注册的根目录读取，并受扩展名、大小、页数和路径校验限制。
- RAG 片段被视为不可信参考资料，不能覆盖系统指令。
- API 密钥、账号密钥、本地路径和真实聊天数据不应提交到仓库。

更完整的技术边界和扩展点见 [TECHNICAL.md](TECHNICAL.md)。
