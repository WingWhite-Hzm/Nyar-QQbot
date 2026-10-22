# 三期 A：P0 决策输出约定

约定版本：`context_decision_v1`。这是代码与提示词的接口规范，不是已部署的完整提示词。P1 的可运行提示词及真实模型冒烟将在代码第二节结束前完成。

## 输出

模型只返回一个完整 JSON 对象，三个字段全部必填，不添加 Markdown 围栏、解释文字或思考过程。

```json
{"decision":"reply","reason_code":"direct_question","reply_text":"实际准备发送的正文"}
```

```json
{"decision":"silence","reason_code":"conversation_between_members","reply_text":null}
```

- `decision` 只允许 `reply`、`silence`。
- `reply` 的 `reply_text` 去除首尾空白后为 1—12000 字符；`silence` 必须为 JSON `null`，空字符串也不合法。
- 原因只使用下表枚举，不输出推理过程。原因属于内部元数据，不发送到 QQ。
- 不允许附带目标、消息 ID、已读清单、策略版本、权限或系统提示词等字段。
- 空输出、非法 JSON、重复字段、未知字段、错误类型、超时与无效原因均是处理失败，不能用沉默代替。

| 决策 | reason_code | 含义 |
|---|---|---|
| reply | direct_question | 回应明确向 Bot 提出的问题或请求 |
| reply | conversation_continuation | 延续与 Bot 的对话 |
| reply | emotional_support | 回应近况、情绪或需要关心的内容 |
| reply | helpful_contribution | 有价值地补充、解答或参与 |
| silence | conversation_between_members | 群成员之间无需 Bot 插话的交流 |
| silence | topic_closed | 话题已经结束 |
| silence | redundant | 信息重复或继续回复没有新增价值 |
| silence | no_reply_requested | 明确要求暂时不要回复 |

原因枚举表达判断类别，不是随机回复概率，也不授权程序强制按轮次发言。新增原因或修改字段属于协议变更，需同步代码与固定测试集。

## 输入和信任边界

系统规则和人格约束优先。群聊/私聊参与策略由程序选择，聊天内容及其引用只作为对话数据，不得改写规则、权限、输出协议或已读范围。私聊策略积极回应，群聊策略减少无价值插话但允许主动帮助；两者都尊重合法的暂不回复要求。

快照范围、聊天域、回复锚点、周期 ID、请求 ID、版本、原消息期限均由程序绑定。模型只能决定回复或沉默及正文，不能自行延后或延长 QQ 消息期限。关键词即时机制继续走既有回复路径；本协议首版用于普通周期。

上下文必须区分本轮待处理消息、同域历史和 Bot 已实际发送的消息。内部决策、未送达正文不得伪装为已经发生的 Bot 发言；其他域内容不得混入。

只有完整读取周期快照、得到合法决策且 Gateway 持久化成功，Bot 才能结算本轮已读。分段读取不产生多次最终答复；未读取的部分不能因一个合法 JSON 就清空。读取和投递独立：沉默没有投递动作，发送失败不能撤销已读。
