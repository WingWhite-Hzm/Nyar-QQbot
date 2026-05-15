from ollama import chat

from memory_manager import save_history, load_history

messages = load_history()   # 启动时加载历史

# 用户输入
user_input = input("你: ")
messages.append({"role": "user", "content": user_input})

# 调用模型（流式）
stream = chat(model='deepseek-r1:14b', messages=messages, stream=True)

# 收集完整的助手回复
assistant_reply = ""
for chunk in stream:
    content = chunk['message']['content']
    print(content, end='', flush=True)
    assistant_reply += content
print()  # 换行

# 将助手回复加入历史
messages.append({"role": "assistant", "content": assistant_reply})

# 保存更新后的历史
save_history(messages)