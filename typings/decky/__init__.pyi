"""Decky Loader injects this module on the Deck. It is absent on the desktop."""

import logging
from typing import Any

logger: logging.Logger

def __getattr__(name: str) -> Any: ...
