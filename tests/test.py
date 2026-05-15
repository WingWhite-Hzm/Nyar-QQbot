from nyar_bot.core.dispatcher import dispatch_message


test_messages = [
    ".r",
    ".r 1d100",
    ".r d10",
    ".r 2d6+3",
    ".r 3#1d20",
    "你好",
]

for message in test_messages:
    print("=" * 30)
    print("输入：", message)
    print("输出：", dispatch_message(message))