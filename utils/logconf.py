"""Shared logging bootstrap — import side effect installs the root handler.

Any entry point (Flask app, loader, smoke tests, benchmark) can import this
module and get uniform, level-controlled records instead of print().
"""
import logging
import os

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
