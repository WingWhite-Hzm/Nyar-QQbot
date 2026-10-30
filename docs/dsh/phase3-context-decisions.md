# DSH 三期：上下文回复决策（历史实验）

> 轻量版提示：本页描述旧 `v2.1.0`/历史实验，所述 AI/DSH 工具已从本分支移除；不要在轻量版执行旧启动步骤。需要维护旧系统时使用稳定标签。

> 历史实验标记（2026-10-29）：本页保留旧三期协议、原分节方案及测试证据；未完成章节不再作为本仓库待办，也不代表实验代码已通过验收。V2 转向轻量骰娘，V3 在 Dice-Skill 独立发展。当前任务见[项目进度](../releases/current-progress.md)与[路线](../releases/v2-stable-plan.md)。

更新时间：2026-10-22

## 历史进度：三期 A 第一、二节完成（2026-10-22）

按用户“继续完成”的要求恢复推进。已关闭第一节暂停断点，完成第二节 Gateway 决策执行、持久化和 P1 提示词的真实模型协议冒烟。三期整体尚未完成，下一节接入 Bot 窗口已读结算与完整上下文。

- 第一节 18 项定向测试复测通过，随后全量 736 项通过（27.679 秒）。先前 UTC `Z` / `+00:00` 断言问题已关闭。
- 第二节新增持久化/接口/故障/迁移/冒烟测试及 SDK 结构化路径测试，含非法 Unicode 输出拒绝；最新全量 **753 项通过**（32.644 秒），`git diff --check` 通过。
- 使用当前 Qwen3-14B-Q4_K_M-GGUF 完成三组合成消息真实调用，以及 Gateway 重启查询和幂等重提；未连接 QQ、未使用真实聊天历史。临时 home/数据库已由探针清理。
- 新 Gateway 代码声明 `context_decision_v1` 并支持显式请求；Bot 定时调度仍沿用二期。未修改实际运行配置或迁移实际业务数据库。本次提交范围为此前二期收尾修正与三期 A 第一、二节，包含 P0/P1 提示词及验证工具。

## 规划来源与范围

依据规划会话 `01a06cbb-31a7-7a40-9537-29efada238b8` 中 2026-10-22 的三期目标及后续五节划分落实。本次用户要求获取规划并逐步构建代码。

三期 A 必做目标：每轮冻结当前域的全部待处理消息，结合上下文决定回复或沉默；有效决策持久化后，两种结果均结算本轮已读。私聊积极、群聊克制，按上下文判断，不使用随机回复比例。关键词即时触发和命令处理沿用既有机制，普通周期才应用自主沉默。

三期 B 是可独立关闭的附加项：受限语言风格观察与适配。学习结果不能覆盖系统规则、人格或管理员配置，按域隔离；先记录候选，再讨论是否生效。Skill 开放及全面提示词重构仍属四期。

## 分节实施与提示词交接

| 节次 | 代码交付 | 当前状态 | 提示词交接 |
|---|---|---|---|
| 1 | 输出协议、阅读/决策/投递状态、周期与请求关联、兼容测试 | 完成，定向及完整回归通过 | P0 输出约定已验证 |
| 2 | Gateway 决策执行、持久化、版本固定与查询；数据库兼容迁移 | 完成，含真实模型协议冒烟 | P1 `decision_prompt_v1`；私聊/群聊策略 v1 |
| 3 | 冻结完整周期、已读结算、同域上下文、超量分段后统一决策 | 待实施 | 使用实际上下文开始 P2 策略优化 |
| 4 | 断线/落盘恢复、开关与名单、状态查询、日志和二期回滚 | 待实施 | 继续 P2；本节结束为代码功能闭环 |
| 5 | 固定案例评测、故障验证、私聊及群聊灰度 | 待实施 | 开始前冻结 P2 候选；修改版本后重新评测 |

提示词交接确认：目前已经进入并完成 P1 最小可运行基线。接下来 P2 与第三、四节代码同步推进，依据明确的同域上下文和完整周期输入优化发言策略；第五节开始前冻结候选版本。当前不以仅调整提示词替代尚未完成的窗口已读结算、超量分段和恢复逻辑。全面人格/提示词重构及 Skill 开放仍按四期规划推进。

Gateway 同时声明 `window_batch_v1` 和 `context_decision_v1`。旧 `SubmitRequest` / `RequestView` 保持必回复语义；HTTP 显式扩展通过独立的 `DecisionSubmitRequest` / `DecisionRequestView` 接收和返回。未携带扩展的请求不会进入自主沉默路径。

## 第一节交付

- [共用决策与状态类型](https://github.com/WingWhite-Hzm/Nyar-QQbot/blob/e313223de1bc8547ca242f4b7cad77c16e5bc974/nyar_bot/ai/reply_decision.py)：纯标准库实现，Bot 不导入 Gateway/DSH SDK/Pydantic。
- [Gateway 决策契约](https://github.com/WingWhite-Hzm/Nyar-QQbot/blob/e313223de1bc8547ca242f4b7cad77c16e5bc974/services/dsh_gateway/decision_contracts.py)：独立于旧 `SubmitRequest` / `RequestView`，成功结果可为回复或沉默。
- [客户端结果解析](https://github.com/WingWhite-Hzm/Nyar-QQbot/blob/e313223de1bc8547ca242f4b7cad77c16e5bc974/nyar_bot/ai/dsh_gateway_client.py)：校验请求、快照、域、开关版本、策略/提示词版本、原回复锚点和期限；尚未加入三期提交/轮询方法。
- [P0 输出约定](https://github.com/WingWhite-Hzm/Nyar-QQbot/blob/e313223de1bc8547ca242f4b7cad77c16e5bc974/resources/prompts/dsh_reply_decision_contract.md)：严格的 `reply/silence` JSON、原因枚举、输入信任边界及人格优先级；不是已部署的 P1 提示词。
- [固定夹具和测试](https://github.com/WingWhite-Hzm/Nyar-QQbot/blob/e313223de1bc8547ca242f4b7cad77c16e5bc974/tests/test_reply_decisions.py)：回复、沉默、格式错误、超时、关联信息伪造、过期恢复与旧契约兼容。

`invalid_decision` 是结构化决策错误的独立错误码；空输出为 `empty_response`，超时为 `timeout`，均不能计入正常沉默。

## 第二节交付

- 首次接收请求时，在同一个 SQLite 事务中固定周期、策略/提示词版本、实际系统提示词（包含人格与协议）、策略文本、完整消息提示词和内容摘要。重复提交先查询既有记录，不重新渲染或延长原期限；同域同周期换幂等键也不能重复生成。
- schema v3 增加 `execution_json`、`decision_json`、`cycle_key` 及唯一索引；v1/v2 自动迁移，原会话 generation、请求、回复和投递回执保留。读回时验证执行快照摘要和决策状态，损坏状态不能当作正常沉默。
- Worker 严格解析模型 JSON，再将决策与动作原子落盘。`reply` 生成一个锚定原消息的动作，`silence` 的动作为空，不能创建投递回执。查询和重启恢复不再次调用模型；重启时仍处于 running 的请求标为 `gateway_restarted`，不冒充已读。
- 结构化调用直接保留 JSON，不使用普通回复的思考标签正则清洗。SDK 运行时按冻结的系统提示词切换；决策采用独立、一次性的 session，不恢复隐藏历史，也不写入二期聊天会话。第三节提供明确的同域上下文。
- 模型完成时超过发送期限的有效决策仍可落盘，动作保留原期限，供 Bot 后续结算已读及阻止迟到发送；排队时已过期、取消或 reset 的请求不会发布有效决策。同域 reset 取消尚未完成的决策，旧接口行为保持兼容。
- [提示词渲染器](https://github.com/WingWhite-Hzm/Nyar-QQbot/blob/e313223de1bc8547ca242f4b7cad77c16e5bc974/services/dsh_gateway/decision_prompt.py) 与 [P1 模板](https://github.com/WingWhite-Hzm/Nyar-QQbot/blob/e313223de1bc8547ca242f4b7cad77c16e5bc974/resources/prompts/dsh_reply_decision_v1.md) 独立于调度。支持 `private_active_v1` / `group_restrained_v1`，拒绝未知或域不匹配的版本。后续修改提示词/策略应使用新版本；现有请求继续使用已冻结内容。

第二节仅接收能够完整装入现有 50 条/12000 字符边界的周期，严格核对消息总数和摘要，拒绝伪装为完整周期的部分批次。第三节必须增加超量分段协议和完整周期协调，不能逐段回复或把未展示消息标为已读。

## 周期、快照、批次与请求

- `cycle_id`：Bot 创建的一个完整阅读周期，最多产生一个最终决策及一条回复。
- `snapshot_id`：冻结消息范围及内容的 SHA-256 摘要（64 位小写十六进制），由程序生成，不由模型指定。共用 `decision_snapshot_id` 对 bot、scope、revision 和有序消息列表进行规范 JSON 摘要；时间统一 UTC。Bot 完整周期持久化在第三节接入。
- `cycle` 同时绑定 `bot_id`、`scope`、`state_revision` 和 `message_count`，新来信不能进入已冻结快照。
- `batch_id` 继续表示二期/传输批次，不能被当成所有待处理消息已经读取的证据。超量周期必须分段消费完整快照，最终只结算一次，不能仅扩容或忽略 50 条/12000 字符边界。
- `request_id`：Gateway 接收后生成，最终决策固定关联一个周期和快照；查询/恢复沿用原请求，不重新生成。
- `policy_version` / `prompt_version`：由可信程序选择并随首次请求固定；第二节须保存实际策略和提示词内容或不可变版本引用，不能只在重试时读取当前配置。

决策请求显式携带 `decision_options`（`capability + cycle + policy`），只允许普通 `window_batch`；即时关键词/点名路径保持二期语义。请求自身的 bot/scope、消息数量与摘要必须匹配该扩展。

模型输出仅有 `decision / reason_code / reply_text`。Gateway 将其绑定到原请求并生成动作；Bot 再核对完整关联信息。沉默没有动作 ID、QQ API 调用或伪造投递回执。

## 阅读与投递状态

| 处理结果 | read_state | decision | delivery_state |
|---|---|---|---|
| 尚未完成处理 | unread | 无 | not_required |
| 决策失败或结果未知 | failed / uncertain | 无 | not_required |
| 合法沉默已持久化 | read | silence | not_required |
| 合法回复已持久化 | read | reply | pending |
| 回复发送结束 | read | reply | sent / failed / expired / uncertain |

`DecisionCycleState` 只约束上述逻辑状态，本节尚未迁移窗口数据库。调用 `from_persisted_decision` 前须有 Gateway 的持久化成功证据且已经处理完整快照；解析模型 JSON 成功本身不代表已读。

过期恢复仍可读取有效决策并结算已读，但不能重新发送过期回复。客户端三期解析不会因当前时间已超过动作期限而丢掉有效决策；后续发送层继续复核原期限。旧二期结果解析保持原行为。

发送失败不能恢复未读；沉默后无新消息不调用模型；未送达正文不能进入“Bot 已发送历史”。`.ai off/reset`、版本变化和迟到结果抑制需要在第三、四节接入，不由本节的纯状态类型替代。

## 历史验证与原接续方案（不再执行）

自动化和合成冒烟不代表三期已上线，仍需完成 Bot 侧第三、四节和第五节灰度。当前未变更现有二期运行配置、消息库和聊天会话。

2026-10-22 22:01（Asia/Shanghai）真实模型冒烟结果：

| 合成案例 | 结果 | 原因码 | 耗时 |
|---|---|---|---|
| 私聊直接提问 | reply | direct_question | 25.997 秒 |
| 群成员之间结束的话题 | silence | conversation_between_members | 24.639 秒 |
| 群中直接向助手求助 | reply | direct_question | 29.913 秒 |

模型：`qwen / Qwen3-14B-Q4_K_M-GGUF`；SDK/runtime：`0.2.1rc2`；提示词：`decision_prompt_v1`；安全 Profile 校验通过。三条结果在 Gateway 重启后保持一致，重提复用原 request_id。报告含每个执行快照的 SHA-256，位于被 Git 忽略的 `.codex-tmp/phase3-decision-probe.json`。这些案例只证明协议与基本策略可运行，不能代替第五节质量评测或真实群聊验收。

复现（仅合成消息，不连接 QQ）：

```powershell
.\.venv-dsh\Scripts\python.exe tools/probe_dsh_reply_decision.py --report .codex-tmp/phase3-decision-probe.json
```

原接续方案曾计划从第三节开始：冻结完整周期、超量分段、同域上下文与已读结算，再接入恢复及灰度。该安排已经停止，当前按[轻量化路线](../releases/v2-stable-plan.md)推进；保留实验代码与证据供追溯。
