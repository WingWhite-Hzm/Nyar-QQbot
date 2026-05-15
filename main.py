from botpy import Client
from botpy import Intents

from nyar_bot.config import load_config


def main():
    config = load_config()

    intents = Intents.all()

    client = Client(intents=intents)
    client.run(
        appid=config["appid"],
        secret=config["secret"]
    )


if __name__ == "__main__":
    main()