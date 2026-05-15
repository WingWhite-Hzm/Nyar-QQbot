import botpy

from nyar_bot.bot import NyarClient
from nyar_bot.config import load_config


def main():
    config = load_config()

    intents = botpy.Intents.all()
    client = NyarClient(intents=intents)

    client.run(
        appid=config["appid"],
        secret=config["secret"],
    )


if __name__ == "__main__":
    main()