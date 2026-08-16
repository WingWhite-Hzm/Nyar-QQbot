请整理以下聊天记录。

你的任务只有两项：

1. 生成本次聊天的简短摘要。
2. 提取可能值得长期保存的候选记忆。

候选只是建议，不代表已经写入数据库。

只输出 JSON，不要输出解释或 Markdown。

JSON 格式：

{
  "summary": "...",
  "candidates": [
    {
      "scope_key": "...",
      "content": "...",
      "category": "group_preference|user_preference|group_setting|private_note|long_term_note",
      "tags": [],
      "visibility": "local|private_only",
      "importance": 0.5
    }
  ]
}

规则：

- summary 不超过 80 字，只概括本次聊天。
- 仅保存长期有效的信息，如长期偏好、长期设定、明确约定、长期项目背景或用户明确要求记住的内容。
- 不保存骰点、角色卡、昵称、今日人品、命令输出、临时兴趣、一次性聊天、玩笑、AI 回复或奈亚子的人格内容。
- 不要编造、推测或补全隐含信息，只记录聊天中明确表达的事实。
- 如果用户修改或否定旧信息，只生成新的候选，不自行覆盖旧记忆。
- 最多输出 {{max_candidates}} 条，没有候选时返回空数组。

importance 建议：

- 0.2：普通事实
- 0.5：长期偏好
- 0.8：长期约定
- 1.0：必须长期保留

可用作用域：

{{allowed_scope_keys}}

聊天记录：

{{memory_records}}