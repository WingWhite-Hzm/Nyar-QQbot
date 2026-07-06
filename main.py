import botpy

from nyar_bot.bot import NyarClient
from nyar_bot.config import load_config


def main():
    config = load_config()

    # 当前仅订阅 QQ 单聊、群聊 @ 消息及相关关系事件。
    intents = botpy.Intents(public_messages=True)
    client = NyarClient(intents=intents, admin_openid=config.admin_openid)

    client.run(
        appid=config.appid,
        secret=config.secret,
    )


if __name__ == "__main__":
    main()
