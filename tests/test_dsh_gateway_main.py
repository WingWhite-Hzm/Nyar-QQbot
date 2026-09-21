import logging
import unittest

from services.dsh_gateway.__main__ import configure_gateway_logging


class DshGatewayMainTest(unittest.TestCase):
    def test_debug_only_changes_gateway_logger_and_configuration_is_idempotent(self):
        logger = logging.getLogger("services.dsh_gateway")
        previous_handlers = list(logger.handlers)
        previous_level = logger.level
        previous_propagate = logger.propagate
        uvicorn_logger = logging.getLogger("uvicorn")
        previous_uvicorn_level = uvicorn_logger.level
        try:
            logger.handlers = []
            logger.propagate = True

            configure_gateway_logging(debug=False)
            first_handler = logger.handlers[0]
            self.assertEqual(logger.level, logging.INFO)
            self.assertFalse(logger.propagate)
            self.assertIn("%(message)s", first_handler.formatter._fmt)

            configure_gateway_logging(debug=True)
            self.assertEqual(logger.level, logging.DEBUG)
            self.assertEqual(logger.handlers, [first_handler])
            self.assertEqual(uvicorn_logger.level, previous_uvicorn_level)
        finally:
            logger.handlers = previous_handlers
            logger.setLevel(previous_level)
            logger.propagate = previous_propagate


if __name__ == "__main__":
    unittest.main()
