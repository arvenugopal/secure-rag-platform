"""ASGI entry point: `uvicorn ragplatform.api.main:app`."""

from ragplatform.api.app import create_app
from ragplatform.config import get_settings
from ragplatform.observability import configure_logging

configure_logging(get_settings().log_level)
app = create_app()
