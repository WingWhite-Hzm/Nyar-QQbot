import json
import os

HISTORY_FILE = "./chat/conversation_history.json"

def load_history():
    """加载历史对话"""
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []   # 如果没有历史文件，返回空列表

def save_history(messages):
    """保存历史对话到文件"""
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(messages, f, ensure_ascii=False, indent=2)