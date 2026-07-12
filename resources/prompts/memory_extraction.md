请整理以下 QQ 聊天感觉记忆。只输出 JSON，不要输出 Markdown、解释或额外文本。

你只负责两件事：
1. 生成当前会话的简短摘要，供短时记忆使用。
2. 提取可能值得长期保存的候选记忆。候选只是建议，不代表已经写入数据库。

JSON 格式必须如下：
{
  "summary": "对当前会话的简短摘要",
  "candidates": [
    {
      "scope_key": "只能从可用作用域中选择",
      "content": "可长期保存的事实、偏好、设定或约定",
      "category": "group_preference|user_preference|group_setting|private_note|long_term_note",
      "tags": ["短标签"],
      "visibility": "local|private_only",
      "importance": 1.0
    }
  ]
}

整理规则：
- 不要保存骰点结果、临时检定、一次性命令输出、寒暄、玩笑和没有后续价值的闲聊。
- 不要保存角色卡、属性、昵称、每日人品等业务数据；这些由业务模块管理。
- 不要把群聊内容写成私聊记忆，不要把私聊内容写成群聊记忆。
- 不要编造没有出现在感觉记忆里的事实。
- 只有明确表达“以后、记住、偏好、设定、约定、决定、长期需要”的内容才适合作为候选。
- 如果旧内容像是在被修改、取消或纠正，也只提候选，不要自行合并。
- 最多输出 {{max_candidates}} 条候选；没有合适候选时 candidates 返回空数组。

可用作用域：
{{allowed_scope_keys}}

感觉记忆：
{{memory_records}}
