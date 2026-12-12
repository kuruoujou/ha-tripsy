"""Constants for the Tripsy integration."""

from __future__ import annotations

import logging
from typing import Final

DOMAIN: Final = "tripsy"
LOGGER = logging.getLogger(__package__)

OAUTH_CLIENT_NAME: Final = "Home Assistant"
OAUTH_SCOPE: Final = "read"
