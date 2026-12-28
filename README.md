# Nyar-QQbot 使用指南

> **v2.3.0 轻量骰娘**正在准备发布。离线验证已通过，真实 QQ 验收待完成。V3 在独立 Dice-Skill 项目推进。[发布笔记](docs/releases/v2.3.0.md) · [迁移说明](docs/releases/v2-lightweight-migration.md) · [当前进度](docs/releases/current-progress.md)

Nyar-QQbot 是一个基于 QQ 官方机器人接口的 TRPG/骰点机器人，提供骰点、角色卡、检定、昵称、跑团辅助。轻量版保留确定性的业务命令与本地回放，不提供 AI 对话、记忆或 RAG。

> [!WARNING]
> **项目尚未成熟，请先在测试群和私聊中试用。**
>
> Nyar-QQbot 由个人开发和维护，仍在持续调整。离线测试无法覆盖所有真实 QQ 使用场景，运行中仍可能出现消息收发异常、规则计算错误或数据丢失。对稳定性或数据完整性要求较高的场景，暂不建议直接部署。
>
> 后续版本可能调整命令、配置或数据格式，不保证完全向后兼容。升级前请先停机，备份配置文件、整个 `data/` 目录和自备图片，详见[迁移与回滚说明](docs/releases/v2-lightweight-migration.md)。

本文件面向使用者。模块结构、数据边界和骰点规则见 [TECHNICAL.md](TECHNICAL.md)。完整配置项以 [config.example.json](config.example.json) 为准。

> 无需模型服务、GPU 或 AI 配置。项目基础运行依赖仍为 `qq-botpy`。

## 1. 环境要求

- Windows x86-64
- CPython 3.13
- 一个可用的 QQ 官方机器人账号及凭据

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
| `.replay [on\|off\|status]` | 开启或关闭当前聊天的本地回放记录，查看记录状态 | `.replay status` |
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

## 5. 从含 AI 的旧版本迁移

旧 `config.json` 可以继续读取：顶层 `ai` 字段被忽略并给出迁移提示，即使该字段仍启用或内部值已失效，也不会启动模型、Gateway 或读取记忆。配置文件不会自动改写。

`.ai`、`.rag` 已移除，普通聊天不生成 AI 回复。旧帮助文件中的这两个条目也会被忽略。角色卡、属性、昵称、人品和回放数据结构保持原样，原有权限语义沿用；停机备份和迁移步骤见[迁移说明](docs/releases/v2-lightweight-migration.md)。

`--bot-only` 保留为兼容参数。DSH 专用参数（如 `--local-model`、`--allow-enabled-domains`）不再由 `main.py` 接受。

## 6. 独立启动本地模型（可选维护工具）

需要单独启动本地模型服务时，可使用可选维护工具：

```powershell
python tools/run_local_model.py --server "E:/tools/llama-server/llama-server.exe" --model "E:/Model/你的模型.gguf" -- --host 127.0.0.1 --port 8080
```

按实际路径替换参数；`--` 后参数交给 llama-server。该工具只在前台运行指定程序，不读取 QQ 账号/AI 配置，不连接 QQ，也不接管已经运行的模型服务。它使用完整运行目录加载 DLL。

## 7. 测试

运行完整测试：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

测试覆盖业务命令、角色卡权限、群/私聊隔离、消息去重、发送与回放、旧配置兼容、DSH/AI 导入隔离及轻量发布包检查。发布工具会拒绝仍含旧 AI/DSH 组件的提交，须先提交完成解耦的源码后再打包。

## 8. 常见问题

- **机器人完全不响应**：检查 `account.json`、QQ 开放平台事件权限、网络和启动日志。
- **群聊只响应 `@`**：确认是否已开通群完整消息事件；先用 `@机器人 .help` 排除命令问题。
- **随机图片为空**：检查图片目录配置及文件格式。

## 9. 数据与安全边界

- 角色卡、属性、昵称和每日人品属于结构化业务数据，不写入 AI 长期记忆。
- 本地回放默认关闭。开启后，机器人会将当前聊天中收到的消息文本、发送者称呼及成功发送的回复文本保存在部署机器的 `data/replay/logs/` 目录中。`.replay off` 只停止后续记录，不会删除已有文件。
- 部署者应妥善保管账号凭据和用户数据。开启回放前，请向参与者说明记录内容、用途、保存期限及如何申请删除，并遵守适用的隐私保护要求。
- API 密钥、账号密钥、本地路径和真实聊天数据不应提交到仓库。

更完整的技术边界和扩展点见 [TECHNICAL.md](TECHNICAL.md)。

## 10. 免责声明

- **项目性质**　Nyar-QQbot 是个人维护的非官方项目。使用 QQ 官方机器人接口不代表腾讯或 QQ 官方对本项目的认可或担保。
- **使用范围**　本项目用于 TRPG 跑团辅助、娱乐及技术交流。请遵守适用法律法规和 QQ 开放平台规则，勿用于赌博、非法交易等活动。
- **规则与裁定**　骰点和检定的实现可能存在偏差。如结果有争议，请按本团约定的规则裁定。
- **平台与维护**　QQ 接口、权限或平台政策的变化可能影响功能。本项目按现状提供，不保证持续可用，也不承诺长期维护、固定更新周期、问题修复时限或技术支持。
- **责任限制**　在适用法律允许的范围内，开发者不对因部署、修改或使用本项目而产生的损失承担责任。
