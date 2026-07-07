# Nyar QQ Bot

面向 QQ 单聊和群聊的 TRPG 辅助机器人。目前支持骰点、用户昵称、管理员主动消息、广播，以及群聊全量消息事件。

## 环境准备

建议使用 Python 3.11 或更高版本：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

复制并填写本地配置文件：

```powershell
Copy-Item account.example.json account.json
Copy-Item config.example.json config.json
```

- `account.json`：填写 QQ 机器人 `appid` 和 `secret`。
- `config.json`：填写管理员的 `admin_openid`。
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
.st 侦查60 力量50
.st show [属性]
.st del <属性> [属性...]
.st clr
.nn <昵称>
.admin send group <群OpenID> <消息>
.admin send private <用户OpenID或昵称> <消息>
.admin broadcast group <消息>
.admin broadcast private <消息>
```

管理员指令仅允许配置管理员在单聊中使用。

属性卡按聊天场景隔离：单聊使用单聊人物属性，群聊使用该成员在当前群的人物属性。例如录入 `.st 侦查60` 后，可使用 `.r 侦查+10`。

群聊使用 `.rh <表达式>` 时，群内只显示暗骰提示，结果会通过同一用户的 OpenID 私聊发送。

群聊成员身份采用弱绑定：经实际测试，群聊 `member_openid` 与同一用户单聊 `user_openid` 一致，因此群聊发言者会自动进入全局用户表，便于管理员私聊发送和后续 AI 记忆索引。群内昵称与属性仍保存在当前群内；群内显示名优先级为“本群昵称 > 全局昵称 > 默认名”。

群聊中使用 `.nn <昵称>` 时，如果该用户还没有全局昵称，项目会在不冲突的前提下同步设置全局昵称；如果全局昵称已存在，则只修改本群昵称。

## 个性化回复

复制示例文件后可修改固定回复文案：

```powershell
Copy-Item reply_templates.example.json reply_templates.json
```

`reply_templates.json` 已被 Git 忽略。模板中的 `{name}`、`{total}`、`{details}` 等占位符会在回复时替换；建议从示例文件开始修改并保留所需占位符。

## 测试

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
