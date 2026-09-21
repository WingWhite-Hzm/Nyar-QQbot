import logging

import uvicorn

from services.dsh_gateway.api import create_app
from services.dsh_gateway.settings import GatewaySettings


def configure_gateway_logging(*, debug: bool) -> None:
    logger = logging.getLogger("services.dsh_gateway")
    logger.setLevel(logging.DEBUG if debug else logging.INFO)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)s %(name)s %(message)s",
            )
        )
        logger.addHandler(handler)
    logger.propagate = False


def main() -> None:
    settings = GatewaySettings.from_env()
    configure_gateway_logging(debug=settings.debug)
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        access_log=False,
        log_level="info",
        workers=1,
    )


if __name__ == "__main__":
    main()
