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
.r 1d100
.nn <昵称>
.admin send group <群OpenID> <消息>
.admin send private <用户OpenID或昵称> <消息>
.admin broadcast group <消息>
.admin broadcast private <消息>
```

管理员指令仅允许配置管理员在单聊中使用。

## 测试

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
