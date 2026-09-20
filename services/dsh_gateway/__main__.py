import uvicorn

from services.dsh_gateway.api import create_app
from services.dsh_gateway.settings import GatewaySettings


def main() -> None:
    settings = GatewaySettings.from_env()
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        access_log=False,
        workers=1,
    )


if __name__ == "__main__":
    main()
