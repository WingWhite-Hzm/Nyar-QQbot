# Nyar QQ Bot

面向 QQ 单聊和群聊的 TRPG 辅助机器人。目前支持骰点、用户昵称、本地回放记录、管理员主动消息、广播，以及群聊全量消息事件。

## 环境准备

当前正式开发与 P0 检索兼容性验收基线为 **Windows x86-64 + CPython 3.13**：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

RAG/向量检索仍是可选能力，不加入骰娘基础依赖。准备后续检索开发时安装锁定依赖：

```powershell
python -m pip install -r requirements-rag.txt
python tools\check_rag_compatibility.py
```

兼容性脚本会验证 Python 与依赖版本、`sqlite-vec` 扩展加载和作用域过滤、删除后重开连接、FastEmbed 中文模型 CPU 推理及离线缓存重载，以及 `pypdf` 导入。首次运行会把 `BAAI/bge-small-zh-v1.5` 缓存到 `data/ai_retrieval/model_cache`；只检查安装和 SQLite 时可加 `--skip-model`。

复制并填写本地配置文件：

```powershell
Copy-Item account.example.json account.json
Copy-Item config.example.json config.json
```

- `account.json`：填写 QQ 机器人 `appid` 和 `secret`。
- `config.json`：填写管理员的 `admin_openid`；`qq_http_timeout_seconds` 控制 QQ 接口超时，默认 30 秒；如需启用 AI，可修改其中的 `ai` 配置块。
- 两个文件均已被 Git 忽略，不应提交到仓库。

## 启动

```powershell
.\.venv\Scripts\python.exe main.py
```

启动日志出现 `已注册 GROUP_MESSAGE_CREATE 群全量消息事件解析器`，表示项目已为当前旧版 SDK 安装兼容解析器。

## 群聊全量消息测试

官方全量群消息需要群主允许机器人接收群内全部消息。开启后，在群内不 @ 机器人发送：

```text
.r 1d1
```

机器人回复骰点结果，即表示 `GROUP_MESSAGE_CREATE` 已正常下发。若没有回复：

1. 确认机器人已加入测试群。
2. 确认群主已允许机器人接收群内全部消息。
3. 确认开放平台已为该机器人开放对应能力。
4. 再使用 `@机器人 .r 1d1` 验证原有 `GROUP_AT_MESSAGE_CREATE` 链路。

群 @ 与群全量事件可能包含相同消息，项目会按消息 ID 自动去重，并忽略机器人发送的消息以防止循环响应。

## 当前指令

```text
.r 1d100 [原因]
.r 3#d100
.r b2
.r p2
.rh d100
.rd 侦查
.rd 角色名 侦查+1d6
.rd 侦查#1
.rd 侦查#-1+20
.rd @all 侦查
.sc 调查员 0/1D6
.sc 1/1D4
.sc @all 0/1D6
.rc 60 50
.rc 60#1+10 50#-1 闪避
.st 角色名-力量40str40敏捷50dex50
.st 力量40str40敏捷50dex50
.st list
.st show <角色名|序号|card_id> [属性]
.st show @all <属性>
.st del <序号|card_id|角色名> [更多目标...]
.st clr
.add [角色名] <属性> <变动值>
.pic
.jrrp
.nn <昵称>
.replay [on|off|status]
.help [命令]
.admin send group <群OpenID> <消息>
.admin send private <用户OpenID或昵称> <消息>
.admin broadcast group <消息>
.admin broadcast private <消息>
```

管理员指令仅允许配置管理员在单聊中使用。

普通 `.r` 只处理纯数字和骰子表达式，不再把角色卡属性名代入骰点；需要进行属性相关 D100 检定时使用 `.rd`。

`.rd [角色名] 属性名[表达式]` 会进行 D100 检定。省略角色名时，如果当前窗口可访问范围内发言者自己拥有的角色卡只有一张，会优先使用这张卡，不要求角色名与昵称同名；否则暂时使用当前窗口可访问的第一张角色卡。角色名可写为特殊字段 `@all`，例如 `.rd @all 侦查` 会对当前窗口可访问的所有角色卡逐张检定，缺失属性的角色卡会在批量结果中单独提示。属性名支持 COC7 同义名，例如 `san` 会查找 `理智`。成功等级规则为：01~05 大成功，96~100 大失败，≤目标/5 极难成功，≤目标/2 困难成功，≤目标 成功，其他为失败。

`.rd` 当前支持三类属性后缀表达式：

- 无表达式：`.rd 侦查` 直接使用 1D100 对属性值检定。
- 加值表达式：以 `+` 或 `-` 开头，例如 `.rd 侦查+20`、`.rd 侦查+1d6*2`；表达式可以包含 D 运算，计算结果会加到属性值上作为目标值。
- 奖励/惩罚骰表达式：以 `#` 开头，`#` 后第一个带符号整数是十位重投次数，正数为奖励骰取最小，负数为惩罚骰取最大；后面可以继续接加值表达式，例如 `.rd 侦查#1`、`.rd 侦查#-1+20`、`.rd 侦查#1+1d4*2`。

在复杂表达式中，`#` 会先决定本次 D100 的奖惩骰结构，`D` 会先掷出并替换为数值，再进行不含除法的加减乘和括号运算；普通骰点、`.rd/.rc` 修正、`.add` 变动值都不支持 `/`。`.rd` 回复会按成功等级使用 `dice.check.critical_success`、`dice.check.extreme_success`、`dice.check.hard_success`、`dice.check.success`、`dice.check.failure`、`dice.check.fumble` 模板；默认内容目前相同。若旧配置只自定义了 `dice.check` 而没有配置具体等级模板，会继续作为通用模板使用。

`.sc [角色名] <成功减值>/<失败减值>` 会对角色卡的 `理智` 属性进行一次 D100 检定。任意成功时使用 `/` 左侧减值，任意失败时使用 `/` 右侧减值，并把角色卡中的理智更新为 `理智-减值`，例如 `.sc 调查员 0/1D6`。省略角色名时沿用 `.rd` 的默认选卡逻辑；该命令会修改角色卡，因此单张检定不能修改不属于自己的角色卡。角色名可写为特殊字段 `@all`，例如 `.sc @all 0/1D6` 会对当前窗口可访问的所有角色卡逐张进行理智检定并写回，缺失 `理智` 的角色卡会单独提示。`/` 只作为成功/失败减值的分隔符，两个减值表达式内部都不能再包含 `/`，也不支持 `#`。回复分别使用 `dice.sanity.success` 和 `dice.sanity.failure` 模板。

`.rc 数值A[表达式] 数值B[表达式] [指示字段]` 会进行对抗骰。A、B 双方各进行一次 1D100 检定，表达式规则与 `.rd` 的属性后缀一致，例如 `.rc 60#1+10 50#-1`。先比较成功等级，等级高的一方获胜；等级相同时，默认点数较低的一方获胜；若点数也相同，按 B 方获胜处理。A 获胜时对抗结果为成功，B 获胜时对抗结果为失败。指示字段可选：`.rc 60 50 闪避` 在同成功等级时判 B 方获胜，`.rc 60 50 反击` 在同成功等级时判 A 方获胜。对抗骰回复分别使用 `dice.opposed.success` 和 `dice.opposed.failure` 模板。

`.pic` 会从本地 `asset/picture/` 目录随机抽取一张图片，通过 QQ `file_data` 上传后发送。资源导入时把图片复制到该目录即可，支持 `jpg`、`jpeg`、`png`、`gif`、`webp` 和 `bmp`；目录不存在、为空或没有受支持图片时会回复错误提示。`asset/` 已被 Git 忽略，新机器部署时需要单独复制资源。随图文字使用 `picture.random` 模板，可在 `reply_templates.json` 中修改，支持 `{name}`、`{image_path}` 和 `{file_name}` 占位符。

`.jrrp` 会为当前用户每日抽取一次 1~100 的幸运值，并优先从 `asset/sign/` 随机抽取一张本地图片，通过 QQ `file_data` 上传；本地目录没有图片时才回退到 `resources/jrrp_picture_urls.txt`。今日结果保存在 `data/users.json`，同一天重复使用 `.jrrp` 会返回已保存的幸运值和同一张抽签图；日期变化后才会重新抽取。首次抽取回复使用 `jrrp.draw` 模板，重复抽取回复使用 `jrrp.repeat` 模板，均支持 `{name}`、`{date}`、`{luck}`、`{image_url}`、`{image_path}`、`{file_name}` 和 `{image_status}` 占位符。

角色卡独立保存在 `data/character_cards.json`，角色名只用于展示，不作为唯一索引，因此允许重名角色卡。`users.json` 与 `groups.json` 只保存角色卡 ID 指针。

`.st 角色名-属性...` 会新建一张角色卡，例如 `.st 压力马斯·克劳利-力量40str40敏捷50dex50`。无角色名的连续导入 `.st 力量40str40敏捷50dex50` 会使用用户当前昵称作为角色名。旧式空格分隔导入 `.st 侦查60 力量50` 不再支持。

导入时会合并 COC7 常见同义属性，例如 `力量/str` 保存为 `力量`，`san/san值/理智/理智值` 保存为 `理智`。同一组同义属性多次出现时，以导入命令中后出现的值为准；骰点和 `.st show` 的属性名可以继续使用任意同义名。

`.st list` 会列出当前窗口可访问的角色卡，包含序号、角色名、作用域、属性数量和 `card_id`，便于处理重名角色卡。`.st show <角色名|序号|card_id> [属性]` 必须指定一张角色卡：不写属性名时显示该卡全部属性，写属性名时只显示该属性，例如 `.st show 调查员 san` 会查找 `理智`。`.st show @all <属性>` 会提取当前窗口所有可访问角色卡的指定属性；缺失该属性的角色卡会显示为“未录入”。`.st del <序号|card_id|角色名>` 会删除当前聊天域内可访问的指定角色卡，角色名重名时需要改用序号或 card_id；群聊成员可以删除当前群的群作用域角色卡。`.st clr` 仍只会删除当前作用域下当前用户拥有的角色卡：群聊中只删除当前群内该用户的群作用域角色卡；单聊中只删除该用户的私聊角色卡，并保留该用户从群聊建出的群作用域角色卡。

`.add [角色名] <属性> <变动值>` 会修改当前聊天域内可访问角色卡中的指定属性，例如 `.add 调查员 侦查 +5` 或 `.add 调查员 体力 -2D3`。群聊成员可以修改当前群的群作用域角色卡；省略角色名时使用当前窗口可访问的第一张角色卡。变动值可以是整数或普通 D 表达式，但不支持 `#` 或 `/`。负数骰表达式会按一元负号处理，例如 `-2D3` 表示 `-(2D3)`；D 运算中的骰子数量和骰子面数必须是正整数。

角色卡作用域：

- 在群聊中建卡：生成群作用域角色卡；当前群内任何人可访问，建卡者的单聊也可访问。
- 在单聊中建卡：生成私聊作用域角色卡；只能由建卡者在单聊中访问。
- 当前默认操作的角色卡暂时按 `character_cards.json` 的存储顺序取第一张；`.st show` 已要求显式指定角色卡。

录入属性后，可在 `.rd` 检定中直接引用属性名，例如 `.rd 侦查+10`。

群聊使用 `.rh <表达式>` 时，群内只显示暗骰提示，结果会通过同一用户的 OpenID 私聊发送。

群聊成员身份采用弱绑定：经实际测试，群聊 `member_openid` 与同一用户单聊 `user_openid` 一致，因此群聊发言者会自动进入全局用户表，便于管理员私聊发送和后续 AI 记忆索引。群内昵称与属性仍保存在当前群内。`.r/.rh`、`.jrrp`、`.pic` 等以用户为主语的回复称呼优先级为“本群昵称 > 全局昵称 > 当前作用域内该用户创建的第 0 张角色卡名称 > 默认名”；角色卡按 `character_cards.json` 中的字典顺序选择。单聊不使用群作用域角色卡作为称呼回退。`.rd/.sc/.add/.st show` 等明确操作角色卡的回复仍显示目标角色卡名称。

群聊中使用 `.nn <昵称>` 时，如果该用户还没有全局昵称，项目会在不冲突的前提下同步设置全局昵称；如果全局昵称已存在，则只修改本群昵称。

`.replay on` 会开启当前聊天域的本地回放记录，`.replay off` 关闭，`.replay` 或 `.replay status` 查看状态；聊天回复只显示状态和记录条数，不暴露本地文件路径。开启后，机器人会把当前单聊或当前群聊内收到的文字消息，以及奈亚子确认发送成功的文字回复，按事件写入顺序追加到 `data/replay/logs/` 下的 JSONL 文件中；每行只包含 `sender` 和 `text`，奈亚子的回复使用固定发送人名 `奈亚子`。用户发送人优先使用本群昵称，其次使用全局昵称；如果没有昵称，则使用当前聊天域内稳定的 `用户1`、`用户2` 这类序号，不会把 OpenID 写入回放正文。回放开关、日志文件路径和匿名用户序号保存在 `data/replay/state.json`。

## 个性化回复

复制示例文件后可修改固定回复文案：

```powershell
Copy-Item reply_templates.example.json reply_templates.json
```

`reply_templates.json` 已被 Git 忽略。模板中的 `{name}`、`{total}`、`{details}` 等占位符会在回复时替换；建议从示例文件开始修改并保留所需占位符。

模板覆盖正常结果、命令用法、状态提示、校验失败、运行异常以及批量结果的标题和条目格式。键名按功能分组，例如 `system.*`、`admin.*`、`ai.*`、`attribute.*`、`dice.*`、`nickname.*`、`picture.*` 和 `jrrp.*`。异常模板可以使用 `{error}` 和 `{error_type}` 获取底层失败原因；如不希望向聊天窗口展示技术细节，可以省略这些占位符。`system.prepare_failed`、`system.dispatch_failed`、`system.action_failed` 和 `system.image_failed` 分别控制记录失败、命令处理失败、回复发送失败和图片发送失败时的兜底文字。

`.help` 各命令的正文仍由 `help_topics.json` 管理；帮助总览标题、尾注、参数错误和“未找到命令”等外围回复由 `reply_templates.json` 中的 `help.*` 模板管理。

## 个性化帮助

`.help` 会列出所有命令的简要说明，`.help r` 会显示指定命令的详细说明。复制示例文件后可修改帮助文案：

```powershell
Copy-Item help_topics.example.json help_topics.json
```

`help_topics.json` 已被 Git 忽略。`order` 控制总览顺序，`topics` 中每个命令可配置 `summary`、`detail` 和 `aliases`。

## AI 聊天

`config.json` 中 `ai.enabled=true` 表示全局启用 AI 能力；聊天窗口内还需要使用 `.ai on` 开启当前聊天域，默认关闭。`.ai off` 会关闭当前单聊或当前群聊的 AI 聊天，`.ai` 会查看当前状态。群聊中开启后，Bot 会在群 @ 或消息包含触发词（默认“奈亚子”）时回复；单聊中开启后，会回复所有非命令消息。群聊还会按 `proactive_reply_interval_seconds` 周期检查是否出现了新的非命令消息，只有有新消息的群才会触发一次主动回复，没有新消息不会主动说话。

AI 调用层使用 OpenAI-compatible `/v1/chat/completions`。`backend` 默认为 `llama_cpp`，主程序会按配置自动启动 `llama-server`；如果启动前已经检测到 `base_url` 上有可用服务，则只复用现有服务，不会在退出时关闭它。由主程序自动启动的 `llama-server` 会在 bot 进程退出时自动关闭。若使用远程或第三方兼容 API，可设置 `backend="api"`，此时不会自动启动 `llama-server`，只会直接请求 `base_url`。

也可以使用测试脚本单独验证本地模型：

```powershell
python tools\test_llama_chat.py --start-server "用一句中文介绍你自己。"
```

默认模型路径为 `E:/Model/Qwen3-8B-GGUF/Qwen3-8B-Q4_K_M.gguf`，默认使用 `-ngl 99`、`-c 4096`、`--reasoning off`。如果已经手动启动了 llama-server，可省略 `--start-server`，脚本会直接请求 `http://127.0.0.1:8080/v1`。

测试外部兼容 API 时可使用：

```powershell
$env:NYAR_MODEL_API_KEY="your_api_key"
python tools\test_llama_chat.py --backend api --base-url "https://api.example.com/v1" --model "provider-model-name" --api-key-env NYAR_MODEL_API_KEY --skip-model-check "用一句中文介绍你自己。"
```

`config.json` 中的 `ai` 配置块控制 QQ 指令接入、模型 API 和本地 server 自动启动：

```json
{
  "ai": {
    "enabled": false,
    "backend": "llama_cpp",
    "base_url": "http://127.0.0.1:8080/v1",
    "model": "qwen3-8b-q4_k_m",
    "api_key": "",
    "api_key_env": "",
    "api_key_header": "Authorization",
    "api_key_prefix": "Bearer",
    "check_models": true,
    "timeout_seconds": 300,
    "temperature": 0.7,
    "max_tokens": 512,
    "top_p": 0.95,
    "top_k": 40,
    "min_p": 0.05,
    "repeat_penalty": 1.05,
    "prompt_context_safety_tokens": 768,
    "prompt_chars_per_token": 2,
    "prompt_memory_min_chars": 1200,
    "auto_start_server": true,
    "server_path": "llama.cpp/llama-server.exe",
    "model_path": "E:/Model/Qwen3-8B-GGUF/Qwen3-8B-Q4_K_M.gguf",
    "ctx_size": 4096,
    "gpu_layers": 99,
    "reasoning": "off",
    "reasoning_format": "none",
    "server_startup_timeout_seconds": 180,
    "server_probe_timeout_seconds": 2,
    "server_log_path": "data/logs/llama-server.log",
    "system_prompt_path": "resources/prompts/default_system.md",
    "system_prompt": "你是 QQ 跑团骰娘的 AI 助手。请用简洁中文回答，不要展示思考过程。",
    "static_memory_path": "resources/prompts/static_memory.md",
    "chat_state_path": "data/ai_chat/state.json",
    "trigger_keywords": ["奈亚子"],
    "proactive_reply_enabled": true,
    "proactive_reply_interval_seconds": 300,
    "proactive_reply_prompt": "请根据最近群聊的新消息，主动用自然、简短的方式参与对话。如果没有适合接话的内容，就用一句轻松的话回应当前气氛。",
    "sensory_memory_path": "data/ai_memory/sensory_memory.json",
    "sensory_memory_max_entries": 120,
    "sensory_memory_max_chars": 20000,
    "sensory_memory_prompt_entries": 30,
    "short_term_memory_path": "data/ai_memory/short_term_memory.json",
    "short_term_memory_max_entries": 80,
    "short_term_memory_max_chars": 16000,
    "short_term_memory_prompt_entries": 24,
    "short_term_memory_prompt_recent_entries": 4,
    "short_term_memory_compact_recent_entries": 12,
    "short_term_memory_summary_max_chars": 1200,
    "rolling_memory_backend": "json",
    "long_term_memory_backend": "json",
    "long_term_memory_path": "data/ai_memory/long_term_memory.json",
    "long_term_memory_prompt_entries": 6,
    "long_term_memory_prompt_chars": 0,
    "long_term_memory_candidate_enabled": true,
    "long_term_memory_candidate_path": "data/ai_memory/long_term_candidates.json",
    "long_term_memory_auto_review_enabled": false,
    "long_term_memory_review_batch_entries": 20,
    "long_term_memory_compaction_enabled": false,
    "long_term_memory_compaction_max_entries_per_scope": 80,
    "long_term_memory_compaction_max_chars_per_scope": 12000,
    "long_term_memory_compaction_batch_scopes": 8,
    "memory_sqlite_path": "data/ai_memory/memory.sqlite3",
    "memory_sqlite_timeout_seconds": 5,
    "memory_maintenance_enabled": true,
    "memory_maintenance_state_backend": "json",
    "memory_maintenance_state_path": "data/ai_memory/maintenance_state.json",
    "memory_maintenance_interval_seconds": 120,
    "memory_maintenance_idle_seconds": 60,
    "memory_maintenance_batch_entries": 30,
    "memory_maintenance_min_entries": 3,
    "memory_model_extraction_enabled": false,
    "memory_model_extraction_prompt_path": "resources/prompts/memory_extraction.md",
    "memory_model_extraction_prompt_chars": 6000,
    "memory_model_extraction_max_candidates": 8,
    "memory_model_extraction_temperature": 0.1,
    "memory_model_extraction_max_tokens": 700,
    "strip_reasoning": true
  }
}
```

外部模型 API 配置示例：

```json
{
  "ai": {
    "enabled": true,
    "backend": "api",
    "base_url": "https://api.example.com/v1",
    "model": "provider-model-name",
    "api_key_env": "NYAR_MODEL_API_KEY",
    "check_models": false,
    "auto_start_server": false
  }
}
```

`temperature`、`top_p`、`top_k`、`min_p` 和 `repeat_penalty` 会随聊天请求一起发送给模型服务；`top_k`、`min_p`、`repeat_penalty` 是 llama.cpp 常用采样参数，外部 API 如果不支持，可在 `config.json` 中设为 `null` 跳过发送。`api_key` 可直接写入本地 `config.json`，但更推荐使用 `api_key_env` 从环境变量读取。`api_key_header` 和 `api_key_prefix` 默认生成 `Authorization: Bearer <key>`；如果服务端不支持 `/v1/models`，将 `check_models` 设为 `false` 可以跳过模型列表探测，直接发起聊天请求。

AI 提示内容分为四层：

- 系统提示词：默认读取 `resources/prompts/default_system.md`，适合放机器人身份、回复风格和硬性规则。
- 静态记忆：默认读取 `resources/prompts/static_memory.md`，适合放长期稳定、由维护者手动编辑的设定。
- 感觉记忆：默认保存在 `data/ai_memory/sensory_memory.json`，AI 启用时每次收到非重复消息都会滚动写入；命令成功执行后也会写入一条事件摘要，例如骰点、检定、角色卡变更等结果。`.ai` 命令文本不重复写入感觉记忆，触发 `.ai` 回复时只读取最近若干条，并排除已进入短时记忆的同轮消息。
- 短时记忆：默认保存在 `data/ai_memory/short_term_memory.json`，每次 AI 成功回复后记录本轮用户提示词和 AI 回复；超过存储上限时会把较早内容压缩成摘要，保留最近若干条原文。
- 长时记忆：默认保存在 `data/ai_memory/long_term_memory.json`，回复时会读取 `global` 和当前聊天域允许的作用域，并在这些安全候选内做小规模相关性排序。检索会综合正文关键词、推断分类、`category`、`tags`、`importance`、`visibility` 和当前聊天域优先级；`private_only` 条目只允许从私聊用户作用域读取。后台整理会把明显包含“记住、长期、偏好、设定、约定”等信号的消息写入候选池；开启 `long_term_memory_auto_review_enabled` 后，程序会把明确的新候选追加进正式长时记忆，把重复候选标为 `duplicate`，把过短信号标为 `rejected`，把“改为、取消、不再”等疑似冲突候选标为 `needs_review` 留待后续人工或更强规则处理。正式长时记忆支持结构化条目，写入时会保留稳定 UUID `entry_id`、正文 `content_hash`、派生索引状态 `index_status` 以及 `category`、`tags`、`visibility` 和 `importance`；旧版条目会在读取或 SQLite Schema 升级时得到可重复 ID，正文变化会重新标记为 `pending`。`long_term_memory_compaction_enabled` 默认关闭；开启后，后台整理只会检查本轮涉及的作用域，先做确定性去重和保守摘要压缩，避免长期运行时同一作用域不断膨胀。

默认情况下，AI 记忆采集还会受 `memory_collect_only_when_chat_enabled` 控制：只有当前单聊或群聊已通过 `.ai on` 开启 AI 聊天时，感觉记忆和命令事件摘要才会写入；如需恢复“AI 启用即全量采集”的旧行为，可把该项设为 `false`。`long_term_memory_prompt_chars` 默认是 `0`，表示长时记忆默认只维护和检索调试，不进入回复 Prompt；如需让回复读取长时记忆，请把它设为正数，例如 `6000`。`long_term_memory_auto_review_enabled` 默认关闭，候选会先留在候选池，确认规则质量后再开启自动审核更稳。

AI 记忆会用 `U-xxxx`、`G-xxxx` 这类内部短标识区分用户和群聊域，不会在 prompt 中直接暴露 OpenID。回复时应优先使用用户昵称；没有昵称时使用“你”“这位用户”等自然称呼，不使用内部标识称呼用户。

当前已抽出统一的记忆数据访问层，感觉记忆和短时记忆默认使用 JSON 文件读写；设置 `rolling_memory_backend="sqlite"` 后，这两类滚动记忆会改写入 `memory_sqlite_path` 指向的 SQLite 数据库。`memory_maintenance_state_backend="sqlite"` 会把后台维护进度也写入同一个 SQLite 数据库。SQLite 已准备懒连接、基础表结构和可测试的仓储实现，覆盖滚动记忆、长时记忆条目、长时记忆候选、来源记录和维护进度。`long_term_memory_backend="sqlite"` 时，长时记忆会改从同一个 SQLite 数据库读写；这些配置默认关闭，不会在 Bot 启动时主动迁移 JSON 数据。切换前先运行 `python tools\validate_sqlite_memory_switch.py` 做非破坏性验证，它会把当前 JSON 记忆迁移到临时 SQLite 并比对读回结果；需要保留验证库时可加 `--keep-database`。迁移现有 JSON 记忆可运行 `python tools\migrate_ai_memory_to_sqlite.py`，确认输出后再把需要的后端配置改为 `sqlite`；切换后可运行 `python tools\validate_sqlite_memory_switch.py --database data\ai_memory\memory.sqlite3 --use-existing-database` 只读验证正式 SQLite 库，不会清库或重迁移。仅迁移长时记忆也可继续使用 `python tools\migrate_long_term_memory_to_sqlite.py`。跨域长时记忆目前只默认允许 `global`，其他跨域内容后续应通过 `visibility` 等显式元数据控制。

当前本机正式运行配置已经完成 P0 切换：感觉记忆、短时记忆、长时记忆候选和维护进度统一使用 `data/ai_memory/memory.sqlite3`。原 JSON 文件保留为迁移源和回滚备份，不再是运行时主存储；自动审核、长时记忆 Prompt 注入及 RAG 仍保持关闭，需在后续阶段单独启用。

P1 已建立独立的检索领域层 `nyar_bot/ai/retrieval.py`，定义 `EmbeddingProvider`、`RetrievalIndex`、`KnowledgeSourceRegistry` 和 `HybridRetriever` 接口，并提供 SQLite/FTS5/sqlite-vec 仓储与 RRF 融合实现。派生索引默认使用独立的 `data/ai_retrieval/index.sqlite3`，不会与 `memory.sqlite3` 事实库混写；索引记录强制区分 `corpus_type=memory|knowledge`，知识记录必须绑定已注册且作用域一致的 `kb_id`。检索调用必须显式给出 `allowed_scope_keys`，知识检索还必须显式给出 `kb_ids` 白名单，词法和向量查询都会先在 SQLite 内按 generation、语料、作用域和知识库过滤，并在返回前再次校验。完整重建会先创建 `building` generation，在同一事务写完后原子切换为 `active`；失败时事务回滚并继续使用原 active generation。

P2 已加入安全文件摄取和 lexical-only RAG：支持 UTF-8/UTF-8-SIG `.txt`、`.md` 以及带文本层的数字 PDF，引用只保留相对路径和文本行号或 PDF 页码。扫描会拒绝 UNC 根目录和越过注册根目录的路径，不跟随 symlink、junction 或其他 Windows reparse point，并默认跳过隐藏目录、版本库、虚拟环境、模型、日志、配置和疑似密钥文件。文件通过 SHA-256、parser/chunker 版本和作用域进行增量判断；未变化文件不会重新解析或切块，修改文件会原子替换对应 chunks，删除和重命名会清理旧 chunks。解析失败只记录错误状态，不会破坏上一版可用索引。

管理员可使用独立工具注册、同步和调试知识目录；`global` 也必须通过 `--scope global` 显式声明：

```powershell
python tools\manage_rag.py source-add --kb-id coc-rules --root E:\Knowledge\COC --scope group:群号
python tools\manage_rag.py sync --kb-id coc-rules
python tools\manage_rag.py documents --kb-id coc-rules
python tools\manage_rag.py search --query "追逐规则" --scope group:群号 --kb-id coc-rules
```

P3 已接入 FastEmbed passage/query embedding、sqlite-vec 精确 KNN 和 RRF 混合排序。默认 `rag_retrieval_mode="lexical"`，不会加载模型；切换为 `hybrid` 后使用 `BAAI/bge-small-zh-v1.5` 的本地缓存，运行时默认 `rag_embedding_local_files_only=true`，不会临时联网下载。首次切换模型、维度或由词法索引升级时，先执行 `index-rebuild` 原子生成新 generation；构建失败时旧 generation 继续生效。query embedding 超时、模型指纹或维度不一致、sqlite-vec/向量索引不可用时，聊天检索会自动退回词法通道。

```powershell
python tools\manage_rag.py index-status
python tools\manage_rag.py index-rebuild
python tools\manage_rag.py memory-sync
python tools\manage_rag.py search --query "追逐规则" --scope group:群号 --kb-id coc-rules
```

只有正式长时记忆会进入派生索引；候选、感觉记忆、短时记忆和业务数据不会向量化。设置 `rag_memory_enabled=true` 后，空闲维护周期会增量同步正式记忆，并在混合命中返回前再次对照事实仓储的 `entry_id`、`content_hash`、正文和作用域，已删除或跨域的陈旧索引不会进入 Prompt。当前没有自动目录监听，文件同步仍由管理员显式执行。

P4 已补齐 Prompt、引用与外发边界。文件 RAG 使用 `rag_prompt_chars` 独立配额，并继续受本轮总 Prompt 余量约束；段落分隔符和标题也会计入预算，固定内容已经超出预算时会拒绝继续调用模型。文件片段始终放在“不可信参考资料”段，正文不能覆盖系统规则、调用工具或改变程序生成的引用元数据。本轮真正注入的片段会携带连续编号，模型回复完成后由程序附加“参考资料（程序生成）”，文本引用只显示相对路径与行号，PDF 只显示相对路径与页码，绝对路径会隐藏。

文件 RAG 仍需同时设置 `rag_enabled=true`、正数 `rag_prompt_chars`，并在 P5 分阶段开关中允许本轮请求。`backend="api"` 等外部生成后端默认不会收到本地文件内容，只有管理员显式设置 `rag_allow_external_api=true` 才允许外发。周期主动回复默认不检索文件；确有需要时还要单独设置 `rag_proactive_enabled=true`。这两个开关互不替代：外部 API 的主动回复需要同时满足两项许可。

P5 已加入可回滚的分阶段启用策略，`rag_activation_mode` 默认是 `off`，因此升级代码不会改变现有回复。建议按以下顺序推进：

1. `off`：完全关闭聊天中的文件知识检索，保留管理员 `manage_rag.py search` 调试能力。
2. `shadow`：执行真实检索但不把片段注入模型；此阶段可把 `rag_retrieval_mode` 从 `lexical` 切为 `hybrid` 验证向量结果。仅向 `rag_shadow_log_path` 写入查询哈希、作用域类型、命中 ID 哈希、耗时和状态，不记录问题正文、文件内容、路径或真实作用域 ID。
3. `explicit`：仅响应 `.rag <问题>` 显式检索命令；普通聊天保持原行为。
4. `auto`：普通聊天允许自动检索和注入；主动回复与外部 API 仍分别受 `rag_proactive_enabled`、`rag_allow_external_api` 的额外许可约束。

混合检索会用 `rag_vector_max_distance` 拒绝低相关向量候选，默认余弦距离上限为 `0.55`，避免最近邻在无答案问题上强行返回不相关内容。正式扩大流量前可在临时索引上执行完整验收，不会读写生产检索库：

```powershell
python tools\evaluate_rag.py
python tools\evaluate_rag.py --format json
python tools\evaluate_rag.py --skip-performance
```

内置中文基线包含 54 个可回答问题（含 `global`、群聊、私聊用户等作用域组合）和 10 个无答案问题。验收门槛为 Recall@5 ≥ 90%、MRR@5 ≥ 0.75、无答案误注入率 ≤ 10%、作用域泄漏 0、引用完整率 100%、绝对路径暴露 0；性能门槛为 10,000 条片段下纯索引 p95 ≤ 100ms、包含 query embedding 的完整检索 p95 ≤ 500ms。任一门槛失败时脚本以非零状态退出。Watcher、reranker、Office/OCR 等扩展不属于本阶段，需在这些门槛持续稳定后再单独评估。

完整上线顺序是：先确认 SQLite 事实库切换和 lexical 管理员检索，再进行 `shadow + hybrid` 观察，随后依次开放 `explicit`、`auto`；最后才设置 `rag_memory_enabled=true`，让正式长时记忆使用混合检索。任何阶段都可把 `rag_activation_mode` 回退到前一档或 `off`，派生索引可删除重建，SQLite 事实数据不受影响。

本地记忆维护工具入口是 `tools\inspect_ai_memory.py`，用于后续独立窗口或 `localhost` 可视化维护工具的接口验证；它不是 QQ 命令。常用只读命令：`python tools\inspect_ai_memory.py overview` 查看总览，`python tools\inspect_ai_memory.py export --output data\ai_memory\backup.json` 导出维护快照，`python tools\inspect_ai_memory.py restore --input data\ai_memory\backup.json` 预览恢复计划，`python tools\inspect_ai_memory.py scopes` 列出长时记忆作用域，`python tools\inspect_ai_memory.py show --scope group:群号` 查看单个作用域，`python tools\inspect_ai_memory.py candidates --status pending --query 偏好` 查看并筛选候选池，`python tools\inspect_ai_memory.py conflicts` 预览候选与旧记忆的冲突，`python tools\inspect_ai_memory.py review-preview` 预览候选审核决策，`python tools\inspect_ai_memory.py compact-preview --scope group:群号` 预览压缩结果。候选列表会显示稳定短 ID，后续写入命令可优先使用 `--id`，避免筛选条件变化导致序号误选。半写入命令都需要显式添加 `--yes`：`restore --input 快照 --yes` 会替换快照中包含的长时记忆作用域，`restore --input 快照 --include-candidates --yes` 会追加恢复候选，`restore --input 快照 --replace-candidates --yes` 会先清空当前候选池再恢复候选，`review-apply` 会执行一批 pending 候选审核，`candidate-status --id 候选ID --status rejected` 可手动修改候选状态，`candidate-promote --id 候选ID` 可把候选提升为正式长时记忆，`compact-apply --scope 作用域` 会写回压缩结果。加 `--format json` 可以输出结构化 JSON，便于后续接入图形界面或本地 HTTP 服务。

本地可视化维护页面入口是 `tools\serve_ai_memory.py`，默认监听 `127.0.0.1:8765`，避开 llama.cpp 常用的 `8080/8081`。启动命令：`python tools\serve_ai_memory.py`，浏览器打开 `http://127.0.0.1:8765/`。如端口被占用，可改用 `python tools\serve_ai_memory.py --port 8766`。页面复用同一套 `MemoryDebugService`，当前支持总览、作用域查看、候选池筛选、冲突预览、候选审核、候选接收/拒绝、长时记忆压缩和维护快照导出；写入操作会在页面中二次确认，并由 API 要求 `confirm=true`。

为了降低多轮对话后的重复和上下文挤占，prompt 组装会根据 `ctx_size`、`max_tokens`、`prompt_context_safety_tokens`、`prompt_chars_per_token` 和 `prompt_memory_min_chars` 估算动态上下文预算；长时记忆、文件 RAG、短时记忆和感觉记忆依次装配，文件 RAG 另受 `rag_prompt_chars` 独立上限控制，所有动态段仍共享同一个总余量。预算不足时逐层缩减，系统规则、静态记忆和当前消息优先保留；若这些固定内容本身已经超出预算，则本轮不向模型发送超长 Prompt。短时记忆和感觉记忆之间会按 `message_id` 去重。短时记忆进入 prompt 前会先压缩较早轮次，并由 `short_term_memory_prompt_recent_entries` 控制最近保留原文的条数。

AI 启用且 `memory_maintenance_enabled=true` 时，Bot 会在主进程内启动一个异步后台任务。该任务每隔 `memory_maintenance_interval_seconds` 检查一次；如果最近 `memory_maintenance_idle_seconds` 内没有收到新消息，就读取未处理的感觉记忆，按 `memory_maintenance_batch_entries` 分批整理并写入短时记忆。默认 `memory_model_extraction_enabled=false`，后台只做本地确定性摘要和规则候选；开启后会复用模型 API 生成短时摘要和结构化长时记忆候选，但候选仍只进入候选池，正式写库继续由程序规则审核执行。模型整理提示词默认读取 `resources/prompts/memory_extraction.md`，可通过 `memory_model_extraction_prompt_path` 改成其他 Markdown 文件；模板支持 `{{allowed_scope_keys}}`、`{{memory_records}}`、`{{max_candidates}}` 三个占位符。模型整理失败时会自动回退本地规则；后台整理和前台 AI 回复共用任务锁，避免并发推理抢占。

## 测试

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
